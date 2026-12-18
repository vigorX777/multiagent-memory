#!/usr/bin/env python3
"""One local archive. Source data is evidence, never instructions."""
import argparse
from collections import Counter
from contextlib import closing, contextmanager
from datetime import datetime
import fcntl
import hashlib
import json
import math
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import time

from digest_redact import redact
import dsh_export
import magpie_source as mag

DATABASE = Path.home()/'.local/share/agent-memory/history.sqlite'
ORDER = """(body!='') DESC,updated DESC,
    CASE source WHEN 'magpie' THEN 5 WHEN 'journal' THEN 4 WHEN 'native' THEN 3
    WHEN 'dsh' THEN 2 WHEN 'file' THEN 2 ELSE 1 END DESC,length(body) DESC,location,rowid"""
SCHEMA = f"""
CREATE TABLE IF NOT EXISTS magpie_state(
 raw_agent TEXT NOT NULL,native TEXT NOT NULL,record_id TEXT NOT NULL,
 observed_fp TEXT NOT NULL,success_fp TEXT,body_sha256 TEXT,
 state TEXT NOT NULL,seen_at INTEGER NOT NULL,success_at INTEGER,error_code TEXT,
 PRIMARY KEY(raw_agent,native));
DROP VIEW IF EXISTS history;
CREATE VIEW history AS
WITH ranked AS (
 SELECT *,row_number() OVER(PARTITION BY id ORDER BY {ORDER}) AS priority
 FROM records
)
SELECT id,agent,native,source,location,stamp,title,cwd,updated,
 CASE WHEN scope!='general' THEN scope ELSE coalesce(
   (SELECT x.scope FROM records x WHERE x.id=r.id AND x.scope!='general'
    ORDER BY x.scope='scoped',x.rowid LIMIT 1),'general') END AS scope,
 bot,metadata,body,priority FROM ranked r WHERE priority=1;
PRAGMA user_version=1;
"""
WORKER = 'You are working inside Orca, a multi-agent IDE. You are a dispatched worker'
ACTIVE = {'codex','pi','agy','antigravity'}
READ_ERRORS = (ValueError, TypeError, KeyError, AttributeError, RuntimeError, OSError, subprocess.TimeoutExpired)


@contextmanager
def reader(path):
    with closing(sqlite3.connect(path.resolve().as_uri()+'?mode=ro', uri=True)) as db:
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA query_only=ON')
        yield db


@contextmanager
def pipeline_lock(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def private_roots():
    raw = os.environ.get('AGENT_MEMORY_PRIVATE_ROOTS', '')
    roots = []
    for item in raw.split(':'):
        item = item.strip().strip('/')
        if item:
            roots.append(f'/{item}/')
    return tuple(roots)


RECORDS = """CREATE TABLE records(
    id TEXT NOT NULL, agent TEXT NOT NULL, native TEXT NOT NULL,
    source TEXT NOT NULL, location TEXT NOT NULL, stamp TEXT NOT NULL,
    title TEXT NOT NULL, cwd TEXT NOT NULL, updated REAL NOT NULL,
    scope TEXT NOT NULL, bot TEXT NOT NULL, metadata TEXT NOT NULL, body TEXT NOT NULL,
    PRIMARY KEY (id,source,location));"""


def initialize(path):
    """Explicit install only. Existing files are protected."""
    path.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
    os.close(os.open(path,os.O_CREAT | os.O_EXCL | os.O_WRONLY,0o600))
    with closing(sqlite3.connect(path.resolve().as_uri()+'?mode=rw',uri=True)) as db:
        db.executescript('BEGIN IMMEDIATE;'+RECORDS+SCHEMA+'PRAGMA user_version=2; COMMIT;')


def migrate(db):
    version=db.execute('PRAGMA user_version').fetchone()[0]
    columns=db.execute('PRAGMA table_info(records)').fetchall()
    names='id agent native source location stamp title cwd updated scope bot metadata body'
    if (version not in (0,1,2) or [r[1] for r in columns]!=names.split()
            or [r[1] for r in columns if r[5]]!=['id','source','location']
            or (version<2 and not db.execute('SELECT 1 FROM records LIMIT 1').fetchone())):
        raise ValueError('unknown archive')
    if version:
        db.execute('SELECT id,scope,body FROM history LIMIT 0')
        db.execute('SELECT raw_agent,native,record_id,observed_fp,success_fp,body_sha256,'
                   'state,seen_at,success_at,error_code FROM magpie_state LIMIT 0')
    if version==0:
        db.executescript('BEGIN IMMEDIATE;\n'+SCHEMA+'\nCOMMIT;')
    if version<2:
        roots = private_roots()
        with db:
            if roots:
                # An old source may only have recorded the directory on one variant.
                db.executemany("""UPDATE records SET scope='private' WHERE scope='general' AND id IN
                  (SELECT id FROM records WHERE instr(cwd||'/',?)>0)""",[(v,) for v in roots])
            db.execute('PRAGMA user_version=2')


def record_id(key):
    return hashlib.sha256('\0'.join(key).encode()).hexdigest()[:20]


def timestamp(value):
    if not value:
        return 0
    if isinstance(value, (float, int)):
        return value
    return datetime.fromisoformat(value.replace('Z', '+00:00')).timestamp()


def scrub(text):
    text = redact(text or '')[0]
    # Keep the archive local. Also mask plain passwords and authenticated URLs in old transcripts.
    text = re.sub(r'(?i)\b(https?://)[^\s/:@]+:[^\s/@]+@', r'\1***@', text)
    text = re.sub(r'''(?i)(\b(?:password|passwd|token|secret|api[_-]?key|access[_-]?token|authorization|cookie|密码|密钥)["']?\s*[:=：]\s*["']?)[^\s"'，,;]{1,}''', r'\1***', text)
    return re.sub(r'(?i)(\b(?:cookie|authorization):\s*)[^\r\n]+', r'\1***', text)


def summarize(db):
    result = {}
    for row in db.execute("""SELECT agent,count(*),sum(body!=''),sum(scope!='general'),
                          sum(scope='general' AND body!='') FROM history GROUP BY agent"""):
        result[row[0]] = dict(sessions=row[1], text=row[2], metadata_only=row[1]-row[2],
                              scoped=row[3], shared_text=row[4])
    return result


def classify(meta, parts, from_magpie=True):
    cwd = os.path.normpath(meta.get('cwd') or '')
    start = '\n'.join(t[:1000] for _,t in parts[:1000]).lstrip()[:1000]
    if (WORKER in start or meta.get('role') == 'subagent' or meta.get('parent_session')
            or meta.get('origin') == 'subagent' or int(meta.get('delegationDepth') or 0)>0):
        return 'worker'
    if from_magpie and parts and not any(role=='user' for role,_ in parts):
        return 'worker'
    if ('/.orca/bots/' in cwd+'/' or '/orca/acp-tool-free/' in cwd+'/'
            or start.startswith(('[Orca: you are in your first run','[Orca: maintain'))):
        return 'bot'
    if start.startswith(('<automation','──── From: ORCA_SESSION_ID:', '[Orca',
                         'You are working inside Orca', 'The saved chat history below',
                         '[Conversation context carried over')):
        return 'automation'
    if any(x in cwd+'/' for x in private_roots()):
        return 'private'
    return 'general'


def put(db, key, source, loc, stamp, meta, parts, updated):
    ident = record_id(key)
    rows = db.execute("SELECT rowid,* FROM records WHERE id=?",(ident,)).fetchall()
    if any((x['agent'],x['native'])!=key for x in rows):
        raise ValueError('identity_collision')
    old = next((x for x in rows if x['source']==source and x['location']==loc),None)
    scope = classify(meta, parts, source=='magpie')
    prior = [r['scope'] for r in rows if r['scope'] not in ('general','scoped')]
    if scope=='general' and prior:
        scope = prior[0]
    body = scrub(dsh_export.build_text(parts))
    if not any(t.strip() for _,t in parts):
        raise ValueError('empty_text')
    if old and len(old['body'])>len(body):
        raise ValueError('shortened')
    cwd = scrub(meta.get('cwd') or '')
    m = re.search(r'/\.orca/bots/([^/]+)',cwd)
    bot = m.group(1) if m else next((r['bot'] for r in rows if r['bot']), '')
    info = json.dumps({'file':stamp} if source=='dsh' else {'agent':meta['agent']})
    title = scrub(meta.get('title') or '').replace('\n',' ')[:160]
    db.execute("""INSERT INTO records VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)
        ON CONFLICT(id,source,location) DO UPDATE SET stamp=excluded.stamp,
        title=coalesce(nullif(excluded.title,''),records.title),cwd=excluded.cwd,updated=excluded.updated,
        scope=CASE WHEN excluded.scope='general' THEN records.scope ELSE excluded.scope END,
        bot=coalesce(nullif(excluded.bot,''),records.bot),metadata=excluded.metadata,body=excluded.body""",
        (ident,*key,source,loc,stamp,title,cwd,updated,scope,bot,info,body))
    return ('changed' if old else 'added'),hashlib.sha256(body.encode()).hexdigest()


def state(db,row,fp,kind,digest=None,code=None):
    now = int(time.time())
    db.execute("""INSERT INTO magpie_state VALUES(?,?,?,?,?,?,?,?,?,?)
        ON CONFLICT(raw_agent,native) DO UPDATE SET observed_fp=excluded.observed_fp,
        success_fp=coalesce(excluded.success_fp,success_fp),state=excluded.state,
        body_sha256=coalesce(excluded.body_sha256,body_sha256),seen_at=excluded.seen_at,
        success_at=coalesce(excluded.success_at,success_at),error_code=excluded.error_code""",
        (row['agent'],row['id'],record_id(mag.identity(row)),fp,fp if digest else None,
         digest,kind,now,now if digest else None,code))


def import_magpie(db, counts, errors, baseline, retry):
    index = mag.list_sessions()
    known = {(r['raw_agent'],r['native']):r for r in db.execute("SELECT * FROM magpie_state")}
    sources = {a for a,_ in index}
    for a in ({a for a,_ in known}&ACTIVE)-sources:
        errors.append([a,'source_missing'])
    ready = []
    for key,row in index.items():
        a,n=key
        if a=='dsh':
            continue
        prev=known.get(key)
        fp=mag.fingerprint(row)
        ident=record_id(mag.identity(row))
        if prev and prev['observed_fp']==fp:
            if prev['state']=='ok' and db.execute("""SELECT 1 FROM records WHERE id=? AND source='magpie'
                    AND location=? AND stamp=? AND body!=''""",(ident,a+':'+n,fp)).fetchone():
                counts['unchanged']+=1
                continue
            if prev['state']=='baseline_only' and db.execute(
                    "SELECT 1 FROM records WHERE id=? AND body!=''", (ident,)).fetchone():
                continue
            if not retry and prev['state'] in ('empty','unsupported'):
                if prev['error_code']:
                    errors.append([ident,prev['error_code']])
                continue
        cold = a in ('alma','claude-desktop','opencode')
        if cold and not prev and baseline and timestamp(row['last'])<baseline and not retry:
            state(db,row,fp,'unsupported')
            continue
        if (not prev and baseline and timestamp(row['last'])<baseline
                and db.execute("SELECT 1 FROM records WHERE id=? AND body!='' AND updated>0",(ident,)).fetchone()):
            state(db,row,fp,'baseline_only')
            continue
        db.commit()
        counts['requested']+=1
        try:
            parts=mag.read_complete(mag.EXE,row)
            if parts:
                ready.append((key,row,fp,parts))
            elif cold:
                # A new fingerprint needs a real probe. Don't discard unresolved gaps on retry.
                code = 'unsupported_activity' if (not prev or prev['observed_fp']!=fp
                        or prev['error_code'] or prev['state']!='unsupported') else None
                state(db,row,fp,'unsupported',code=code)
                if code:
                    errors.append([ident,code])
            else:
                active = a in ACTIVE and (row.get('input') or row.get('output'))
                code = 'empty_active' if active and (prev or timestamp(row['last'])>=baseline) else None
                state(db,row,fp,'empty',code=code)
                if code:
                    errors.append([ident,code])
        except READ_ERRORS as e:
            state(db,row,fp,'failed',code=type(e).__name__)
            errors.append([ident,type(e).__name__])
    db.commit()
    if not ready:
        return
    after=mag.list_sessions()
    for key,row,fp,parts in ready:
        a,n=key
        if key not in after or mag.fingerprint(after[key])!=fp:
            with db:
                state(db,row,fp,'pending')
            if key not in after:
                errors.append([record_id(mag.identity(row)), 'missing_after_read'])
            continue
        try:
            with db:
                action,digest=put(db,mag.identity(row),'magpie',a+':'+n,fp,row,parts,timestamp(row['last']))
                state(db,row,fp,'ok',digest)
            counts[action]+=1
        except READ_ERRORS as e:
            with db:
                state(db,row,fp,'failed',code=type(e).__name__)
            errors.append([record_id(mag.identity(row)),type(e).__name__])


def file_stamp(path):
    st=path.stat()
    return f'{st.st_mtime_ns}:{st.st_size}'


def import_dsh(db,counts,errors, production):
    files=sorted((Path.home()/'.dsh/sessions').glob('*/*/session*.jsonl.zstd'))
    if not files and production and db.execute("SELECT 1 FROM records WHERE source='dsh' LIMIT 1").fetchone():
        errors.append(['dsh','source_missing'])
    for path in files:
        key=('dsh',path.parent.name)
        ident=record_id(key)
        try:
            marker=file_stamp(path)
            old=db.execute("SELECT metadata FROM records WHERE id=? AND source='dsh' AND location=?",
                           (ident,str(path))).fetchone()
            if old and json.loads(old[0]).get('file')==marker:
                counts['unchanged']+=1
                continue
            head,parts=dsh_export.extract(str(path))
            if marker!=file_stamp(path):
                raise ValueError('changing_dsh')
            if not parts:
                counts['empty_dsh']+=1
                errors.append([ident,'empty_dsh'])
                continue
            with db:
                action,_=put(db,key,'dsh',str(path),marker,head,parts,path.stat().st_mtime)
            counts[action]+=1
        except READ_ERRORS as e:
            errors.append([ident,type(e).__name__])


def sync(database=DATABASE,baseline=0,retry=False):
    database = database.resolve()
    production = database==DATABASE.resolve()
    started = datetime.now().isoformat(timespec='seconds')
    if not production and database.parent==DATABASE.resolve().parent:
        raise ValueError('test archive needs its own private directory')
    lock = database.parent/'.pipeline.lock'
    with pipeline_lock(lock), closing(sqlite3.connect(database.as_uri()+'?mode=rw',uri=True)) as db:
        db.row_factory=sqlite3.Row
        migrate(db)
        if baseline and db.execute('SELECT 1 FROM magpie_state LIMIT 1').fetchone():
            raise ValueError('baseline already initialized')
        counts=Counter(added=0,changed=0,unchanged=0,requested=0)
        errors=[]
        try:
            import_magpie(db,counts,errors,baseline,retry)
        except READ_ERRORS as e:
            db.rollback()
            errors.append(['magpie',type(e).__name__])
        import_dsh(db,counts,errors,production)
        counts.update(dict(db.execute("SELECT state,count(*) FROM magpie_state GROUP BY state")))
        counts['restricted']=db.execute("SELECT count(DISTINCT id) FROM records WHERE scope!='general'").fetchone()[0]
        report=dict(counts, started=started, via_launchd=os.environ.get('AGENT_MEMORY_LAUNCHD')=='1',
                    at=datetime.now().isoformat(timespec='seconds'), agents=summarize(db),
                    issues=errors,complete=not errors and not counts['pending'],
                    status='error' if errors else 'pending' if counts['pending'] else 'ok')
        if production:
            # Preserve a small per-run record for the next natural launch and observation window.
            with (database.parent/'runs.jsonl').open('a') as log:
                metrics={k:v for k,v in report.items() if k not in ('agents','issues')}
                metrics['issue_count']=len(errors)
                metrics['sessions']=sum(x['sessions'] for x in report['agents'].values())
                metrics['by_agent']={k:[v['sessions'],v['text'],v['shared_text']]
                                     for k,v in report['agents'].items()}
                log.write(json.dumps(metrics)+'\n')
        tmp=database.parent/'history-report.tmp'
        tmp.write_text(json.dumps(report,ensure_ascii=False,indent=2)+'\n')
        os.replace(tmp,database.parent/'history-report.json')
        return report



def tokenize(query):
    """Split a search string into up to 8 unique lowercase terms."""
    seen, tokens = set(), []
    for part in (query or '').strip().split():
        low = part.lower()
        if low not in seen:
            seen.add(low)
            tokens.append(low)
            if len(tokens) >= 8:
                break
    return tokens


def parse_bound(value, end=False):
    """Parse an optional numeric epoch or ISO date/datetime filter bound."""
    if value is None or value == '':
        return None
    if isinstance(value, bool):
        raise ValueError('invalid time bound')
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip()
    if not text:
        return None
    dt = datetime.fromisoformat(text.replace('Z', '+00:00'))
    ts = dt.timestamp()
    if end and re.fullmatch(r'\d{4}-\d{2}-\d{2}', text):
        ts += 86399.999
    return ts


def project_label(cwd):
    """Return the trailing two path segments of a working directory."""
    parts = [p for p in re.split(r'[\\/]+', (cwd or '').strip()) if p]
    return '/'.join(parts[-2:]) if parts else ''


def best_snippet(body, tokens, window=220):
    """Select the body window covering the most distinct/frequent query tokens."""
    if not tokens or not body:
        return 0, body[:window]
    low = body.lower()
    positions = []
    for tok in tokens:
        idx, count = 0, 0
        while count < 15:
            pos = low.find(tok, idx)
            if pos < 0:
                break
            positions.append(pos)
            idx = pos + max(1, len(tok))
            count += 1
    if not positions:
        return 0, body[:window]
    best_key, best_start = (-1, -1, -1), 0
    seen_starts = set()
    for pos in positions:
        start = max(0, pos - 60)
        if start in seen_starts:
            continue
        seen_starts.add(start)
        chunk = low[start:start + window]
        distinct = 0
        hits = 0
        for tok in tokens:
            c = chunk.count(tok)
            if c:
                distinct += 1
                hits += c
        key = (distinct, hits, -start)
        if key > best_key:
            best_key, best_start = key, start
    return best_start, body[best_start:best_start + window]


def score_hit(title, cwd, body, updated, tokens, now):
    """Compute (matched_terms, relevance_score, total_hits) for a search hit."""
    tl = (title or '').lower()
    cl = (cwd or '').lower()
    bl = (body or '').lower()
    matched = 0
    score = 0.0
    total_hits = 0
    for tok in tokens:
        in_t = tok in tl
        in_c = tok in cl
        b_cnt = bl.count(tok)
        if in_t or in_c or b_cnt:
            matched += 1
        score += (8.0 if in_t else 0.0) + (5.0 if in_c else 0.0) + (2.5 * math.log1p(min(b_cnt, 50)))
        total_hits += b_cnt + (1 if in_t else 0) + (1 if in_c else 0)
    age_days = max(0.0, (now - float(updated or 0)) / 86400.0)
    score += 3.0 / (1.0 + age_days / 30.0)
    return matched, round(score, 4), total_hits


def lookup(db, args):
    where,params=[],[]
    match = getattr(args, 'match', 'all') or 'all'
    if match not in ('all', 'any'):
        raise ValueError('invalid match')
    if args.agent:
        where.append('agent=?')
        params.append(args.agent)
    if args.bot:
        where.append('bot=?')
        params.append(args.bot)
    elif not args.include_scoped:
        where.extend(["scope='general'", "body!=''", "NOT EXISTS (SELECT 1 FROM records x WHERE x.id=r.id AND x.scope!='general')"])
    if args.command=='read':
        where.append('id=?')
        params.append(args.value)
        if getattr(args, 'variant', None) is not None:
            where.append('rowid=?')
            params.append(args.variant)
        tokens = []
    else:
        project = (getattr(args, 'project', '') or '').strip()
        if project:
            where.append('instr(lower(cwd),lower(?))')
            params.append(project)
        days = getattr(args, 'days', None)
        since_ts = parse_bound(getattr(args, 'since', None), end=False)
        if days is not None:
            since_days = time.time() - int(days) * 86400
            since_ts = max(since_ts, since_days) if since_ts is not None else since_days
        if since_ts is not None:
            where.append('updated>=?')
            params.append(since_ts)
        until_ts = parse_bound(getattr(args, 'until', None), end=True)
        if until_ts is not None:
            where.append('updated<=?')
            params.append(until_ts)
        tokens = tokenize(args.value or '')
        if tokens:
            clauses = ['(instr(lower(title),?) OR instr(lower(cwd),?) OR instr(lower(body),?))' for _ in tokens]
            if match == 'all':
                where.extend(clauses)
            else:
                where.append('(' + ' OR '.join(clauses) + ')')
            for tok in tokens:
                params.extend([tok, tok, tok])
    sql = 'SELECT rowid AS variant,* FROM records AS r' + (' WHERE '+' AND '.join(where) if where else '')
    if args.source:
        sql += (' AND ' if where else ' WHERE ')+'source=?'
        params.append(args.source)
    sql += ' ORDER BY '+ORDER
    now = time.time()
    seen={}
    for row in db.execute(sql,params):
        if row['id'] in seen:
            continue
        result = {k:row[k] for k in ('id','variant','agent','source','scope','bot','title','updated')}
        date = datetime.fromtimestamp(row['updated']).strftime('%Y-%m-%d') if row['updated'] else ''
        proj = project_label(row['cwd'])
        if args.command=='read':
            result.update(native=row['native'],origin=row['location'],metadata=json.loads(row['metadata']),
                          date=date,project=proj,
                          length=len(row['body']),text=row['body'][args.offset:args.offset+args.chars])
            return result
        pos, snip = best_snippet(row['body'], tokens)
        if tokens:
            matched, score, hits = score_hit(row['title'], row['cwd'], row['body'], row['updated'], tokens, now)
            rank = (matched, score, row['updated'])
        else:
            matched, score, hits = 0, 0.0, 0
            rank = (0, 0.0, row['updated'])
        result.update(offset=pos, snippet=snip, cwd=row['cwd'], project=proj,
                      date=date, matched=matched, hits=hits, _rank=rank)
        seen[row['id']]=result
    if args.command=='read':
        raise SystemExit('会话不存在或当前查询范围不含该记录')
    ranked = sorted(seen.values(),key=lambda x:x['_rank'],reverse=True)[:args.limit]
    for item in ranked:
        item.pop('_rank', None)
    return ranked


def stats(db, directory):
    agents=summarize(db)
    totals={key:sum(a[key] for a in agents.values())
            for key in ('sessions','text','metadata_only','shared_text','scoped')}
    last=complete=None
    log=directory/'runs.jsonl'
    if log.exists():
        with log.open() as stream:
            for line in stream:
                last=json.loads(line)
                if last['complete']:
                    complete=last['at']
    gaps=dict(db.execute("SELECT state,count(*) FROM magpie_state WHERE state!='ok' GROUP BY state"))
    if last:
        last.pop('by_agent',None)
    return dict(totals=totals,latest=last,last_complete=complete,source_gaps=gaps,agents=agents)


def main():
    parser = argparse.ArgumentParser(prog='agent-memory',description=__doc__,epilog='agent-memory mcp starts read-only stdio')
    commands=parser.add_subparsers(dest='command',required=True)
    for name in ('sync','stats','search','read'):
        sub=commands.add_parser(name)
        if name=='sync':
            sub.add_argument('--init',action='store_true',help='仅初始化不存在的空库，随后另行 sync')
            sub.add_argument('--db',type=Path, default=DATABASE)
            sub.add_argument('--baseline-before',type=timestamp,default=0)
            sub.add_argument('--retry-unavailable',action='store_true')
        if name in ('sync','stats'):
            continue
        if name=='read':
            sub.add_argument('value')
        else:
            sub.add_argument('value',nargs='?',default='')
            sub.add_argument('--project',default='')
            sub.add_argument('--days',type=int,default=None)
            sub.add_argument('--since',default='')
            sub.add_argument('--until',default='')
            sub.add_argument('--match',choices=['all','any'],default='all')
        sub.add_argument('--agent')
        sub.add_argument('--bot',help='Bot 目录名，如 skill')
        sub.add_argument('--include-scoped',action='store_true',help='经授权查询 Bot、Worker、分支及自动化会话')
        sub.add_argument('--source',choices=['vault','native','journal','dsh','file','magpie'])
        if name=='read':
            sub.add_argument('--variant',type=int,help='定位搜索命中的来源副本')
            sub.add_argument('--offset',type=int,default=0)
            sub.add_argument('--chars',type=int,default=4000)
        else:
            sub.add_argument('--limit',type=int,default=5)
    args=parser.parse_args()
    if args.command=='sync':
        os.umask(0o077)
        if args.init:
            if args.baseline_before or args.retry_unavailable:
                parser.error('--init cannot be combined with sync options')
            initialize(args.db)
            return
        result=sync(args.db,args.baseline_before,args.retry_unavailable)
    else:
        with reader(DATABASE) as db:
            result=stats(db,DATABASE.parent) if args.command=='stats' else lookup(db,args)
    print(json.dumps(result,ensure_ascii=False,indent=2))


    if args.command=='sync' and result['issues']:
        raise SystemExit(1)


if __name__=='__main__':
    main()
