"""Magpie Sessions CLI adapter. Never persist raw pages or subprocess output."""
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import re
from datetime import datetime

EXE = shutil.which('magpie', path='/Applications/magpie.app/Contents/MacOS:/opt/homebrew/bin:/usr/local/bin') or 'magpie'
LIMIT = 20000
PAGE_CAP = 200


def run_json(exe, *args):
    p = subprocess.run([exe, *args], stdout=subprocess.PIPE,
                       stderr=subprocess.DEVNULL, timeout=120)
    if p.returncode:
        raise ValueError('cli_error')
    return json.loads(p.stdout)


class NoSessionAccess(ValueError):
    pass


def list_sessions(exe=EXE):
    rows = run_json(exe, 'sessions', '--limit', str(LIMIT), '--json')
    if rows == []:
        check = subprocess.run([exe, 'sessions', 'read'], stdout=subprocess.PIPE,
                               stderr=subprocess.DEVNULL, timeout=15)
        if not check.returncode and (check.stdout.startswith(b'Not asked yet:') or
                (re.search(rb'(?m)^ +off +', check.stdout) and not re.search(rb'(?m)^ +on +', check.stdout))):
            raise NoSessionAccess('read_disabled')
    if not isinstance(rows, list) or not rows or len(rows) >= LIMIT:
        raise ValueError('invalid_list_or_limit')
    index = {}
    for row in rows:
        key = row['agent'], row['id']
        if not all(isinstance(k, str) and k for k in key):
            raise ValueError('invalid_identity')
        if key in index and fingerprint(row) != fingerprint(index[key]):
            raise ValueError('conflicting_rows')
        datetime.fromisoformat(row['last'])
        index[key] = row
    return index


def identity(row):
    a, n = row['agent'], row['id']
    if a == 'pi' and '/' in n:
        n = Path(n).stem.rsplit('_', 1)[-1]
    return ('antigravity' if a == 'agy' else a), n


def fingerprint(row):
    keys = ('agent', 'id', 'input', 'output', 'cache_read', 'cache_write', 'cost',
            'title', 'cwd', 'path', 'role', 'parent_session', 'transcript')
    content = [1, datetime.fromisoformat(row['last']).timestamp(), *[row.get(k) for k in keys]]
    if row.get('origin') or row.get('delegationDepth'):
        content.extend((row.get('origin'), row.get('delegationDepth')))
    return hashlib.sha256(json.dumps(content, sort_keys=True).encode()).hexdigest()


def read_complete(exe, row):
    ref = row['agent'] + ':' + row['id']
    cursor, result, seen = 0, [], set()
    for _ in range(PAGE_CAP):
        args = ['--from', str(cursor)] if cursor else []
        page = run_json(exe, 'sessions', 'show', ref, '--full', '--json', *args)
        if any(page['session'].get(k) != row[k] for k in ('agent', 'id')):
            raise ValueError('identity_changed')
        tr = page['transcript']
        pieces = tr.get('parts') or []
        if not isinstance(pieces, list):
            raise ValueError('parts_invalid')
        digest = hashlib.sha256(json.dumps(pieces, ensure_ascii=False).encode()).digest()
        if digest in seen:
            raise ValueError('repeated_page')
        seen.add(digest)
        for item in pieces:
            role, text = item.get('role'), item.get('text')
            if (role in ('user', 'assistant') and item.get('kind') == 'text'
                    and isinstance(text, str) and text.strip()):
                result.append((role, text.strip()))
        nxt = page.get('next')
        if nxt is None or nxt == 0:
            if tr.get('cut'):
                raise ValueError('incomplete')
            return result
        if type(nxt) is not int or nxt <= cursor or not pieces:
            raise ValueError('cursor_invalid')
        cursor = nxt
    raise ValueError('page_limit')
