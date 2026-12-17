import os
import sqlite3
import sys
import tempfile
import unittest
from argparse import Namespace
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
import history as h

TABLE = """CREATE TABLE records(id,agent,native,source,location,stamp,title,cwd,updated,
    scope,bot,metadata,body,PRIMARY KEY(id,source,location));"""


class ArchiveTests(unittest.TestCase):
    def setUp(self):
        self.db=sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        self.db.row_factory=sqlite3.Row
        self.db.executescript(TABLE+h.SCHEMA)
        self.key=('pi','native')
        self.id=h.record_id(self.key)

    def add(self, text='visible',source='magpie',age=200,**meta):
        return h.put(self.db,self.key,source,'same','fp',{'agent':'pi',**meta},[('user',text)],age)

    def query(self, cmd='search',value='visible',**kw):
        data=dict(agent='',bot='',source=None,include_scoped=False,offset=0,chars=200,variant=None,limit=10)
        return h.lookup(self.db,Namespace(command=cmd,value=value,**(data|kw)))

    def test_fresh_text_and_exact_variant(self):
        self.add('old journal only',source='journal',age=1)
        self.add()
        self.assertEqual(self.db.execute('SELECT source FROM history').fetchone()[0],'magpie')
        self.assertEqual(self.query('read',self.id)['source'],'magpie')
        ref=self.query(value='journal')[0]
        self.assertEqual(self.query('read',self.id,variant=ref['variant'])['source'],'journal')
        self.assertNotEqual(h.record_id(('codex','native')),self.id)
        self.assertEqual(len(self.query(value='')),1)

    def test_rowid_and_stale_overwrite(self):
        self.add()
        row=self.query()[0]
        self.add('visible again')
        self.assertEqual(self.query()[0]['variant'],row['variant'])
        for bad in ('','small'):
            with self.assertRaises(ValueError):self.add(bad)
        self.assertIn('again',self.query('read',self.id)['text'])

    def test_mixed_visibility_no_escape(self):
        self.add()
        var=self.query()[0]['variant']
        self.add(source='journal',cwd='/Users/test/.orca/bots/skill')
        self.assertFalse(self.query())
        self.assertEqual(self.query(bot='skill')[0]['scope'],'bot')
        self.assertEqual(self.db.execute('SELECT scope FROM history').fetchone()[0],'bot')
        with self.assertRaises(SystemExit):self.query('read',self.id,variant=var)
        self.add('visible once more')
        self.assertFalse(self.query())
        self.assertTrue(self.query(include_scoped=True))

    def test_legacy_scopes(self):
        for kind in ('unverified','scoped','automation','worker','fork','bot'):
            self.db.execute('DELETE FROM records')
            self.add(source='file',age=1)
            self.db.execute('UPDATE records SET scope=?,body=""',(kind,))
            self.add()
            self.assertFalse(self.query())
            self.assertEqual(h.summarize(self.db)['pi']['shared_text'],0)

    def test_classify_and_redact(self):
        user=[('user','hello')]
        self.assertEqual(h.classify({},user),'general')
        self.assertEqual(h.classify({},[('assistant','example')]),'worker')
        self.assertEqual(h.classify({},[('assistant','example')],False),'general')
        self.assertEqual(h.classify({'cwd':'/tmp/orca/acp-tool-free/x'},user),'bot')
        self.assertEqual(h.classify({'cwd':'/tmp/.orca/bots/x'},[('user',h.WORKER)]),'worker')
        for meta in [{'parent_session':'1'},{'origin':'subagent'},{'delegationDepth':1},{'role':'subagent'}]:
            self.assertEqual(h.classify(meta,user),'worker')
        self.assertEqual(h.classify({},[('user','<automation request>')]),'automation')
        with patch.dict(os.environ, {'AGENT_MEMORY_PRIVATE_ROOTS': 'PrivateVault:Finance'}):
            self.assertEqual(h.classify({'cwd': '/tmp/PrivateVault/notes'}, user), 'private')
        with patch.dict(os.environ, {'AGENT_MEMORY_PRIVATE_ROOTS': ''}):
            self.assertEqual(h.classify({'cwd': '/tmp/PrivateVault/notes'}, user), 'general')
        self.add('visible '+'api_key='+'12'+'\nAuthorization: Bearer '+'sample'*6)
        body=self.query('read',self.id)['text']
        self.assertNotIn('sample',body)
        self.assertNotIn('12',body)
        self.assertFalse(self.query(value='%'))
        self.assertFalse(self.query(value="' OR 1=1 --"))

    def test_cannot_create_wrong_file(self):
        with tempfile.TemporaryDirectory() as t:
            missing=Path(t)/'missing.sqlite'
            with self.assertRaises(sqlite3.OperationalError):h.sync(missing)
            with self.assertRaises(sqlite3.OperationalError):
                with h.reader(missing):pass
            self.assertFalse(missing.exists())
            with h.pipeline_lock(Path(t)/'.pipeline.lock'):
                with self.assertRaises(BlockingIOError):h.sync(missing)

    def test_old_private_location_restricts_all_variants(self):
        self.add(source='native')
        self.add(source='journal')
        self.db.execute("UPDATE records SET cwd='/Users/demo/Documents/Finance' WHERE source='journal'")
        self.db.commit()
        with patch.dict(os.environ, {'AGENT_MEMORY_PRIVATE_ROOTS': 'Finance'}):
            h.migrate(self.db)
        self.assertFalse(self.query())
        self.assertEqual(self.query(include_scoped=True)[0]['scope'],'private')
        with patch.dict(os.environ, {'AGENT_MEMORY_PRIVATE_ROOTS': 'Finance'}):
            h.migrate(self.db)
        self.assertFalse(self.query())
