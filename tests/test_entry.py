import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from test_history import h


class EntryTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root=Path(temp.name)
        self.data=self.root/'.local/share/agent-memory'
        py=self.data/'.venv/bin/python'
        py.parent.mkdir(parents=True)
        py.symlink_to(sys.executable)
        self.entry=self.root/'alias'
        self.entry.symlink_to(Path(__file__).resolve().parents[1]/'bin/agent-memory')
        self.db=self.data/'history.sqlite'

    def call(self,*args):
        return subprocess.run([self.entry,*args],env={'HOME':str(self.root),'PATH':'/usr/bin:/bin'},
                              capture_output=True,text=True,cwd=self.root)

    def test_missing_then_create(self):
        self.assertNotEqual(self.call('stats').returncode,0)
        self.assertFalse(self.db.exists())
        self.assertEqual(self.call('sync','--init').returncode,0)
        self.assertNotEqual(self.call('sync','--init').returncode,0)
        self.assertEqual(json.loads(self.call('stats').stdout)['totals']['sessions'],0)

    def test_bad_schema(self):
        with sqlite3.connect(self.db) as c:
            c.executescript('CREATE TABLE records(id);PRAGMA user_version=2;')
        c.close()
        self.assertNotEqual(self.call('sync').returncode,0)
        self.assertFalse((self.data/'history-report.json').exists())

    def test_busy(self):
        h.initialize(self.db)
        with h.pipeline_lock(self.data/'.pipeline.lock'):
            result=self.call('sync')
        self.assertIn('BlockingIOError',result.stderr)

    def test_last_success(self):
        h.initialize(self.db)
        (self.data/'runs.jsonl').write_text('{"at":"a","complete":true}\n{"at":"b","complete":false}\n')
        stats=json.loads(self.call('stats').stdout)
        self.assertEqual(stats['last_complete'],'a')
        self.assertEqual(stats['latest']['at'],'b')

    def test_reject_mcp_custom_args(self):
        self.assertEqual(self.call('mcp','--db','other').returncode,2)

    def test_observation_contains_counts_only(self):
        from unittest.mock import patch
        h.initialize(self.db)
        example={('pi','fixture'):dict(agent='pi',id='fixture',last='2026-12-01T00:00:00Z')}
        with patch.object(h,'DATABASE',self.db), patch.object(Path,'home',return_value=self.root), \
             patch.object(h.mag,'list_sessions',return_value=example), \
             patch.object(h.mag,'read_complete',return_value=[('user','never_log_this')]):
            self.assertTrue(h.sync(self.db)['complete'])
        raw=(self.data/'runs.jsonl').read_text()
        self.assertNotIn('never_log_this',raw)
        self.assertEqual(json.loads(raw)['by_agent']['pi'],[1,1,1])
