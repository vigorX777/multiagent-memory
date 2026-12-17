import sqlite3
import tempfile
from pathlib import Path
from unittest.mock import patch
from test_history import TABLE
import unittest
import history as h


class IncrementalTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.db=self.root/'demo.sqlite'
        con=sqlite3.connect(self.db)
        con.executescript(TABLE)
        con.execute("INSERT INTO records VALUES ('1','pi','old','file','a','0','','',1,'worker','','{}','legacy')")
        con.commit()
        con.close()
        self.index={('pi','demo'):dict(agent='pi',id='demo',input=10,last='2026-12-10T12:30:00Z')}
        fake=patch.object(h.mag,'list_sessions',return_value=self.index)
        self.listing=fake.start()
        self.addCleanup(fake.stop)
        hd=patch.object(Path,'home',return_value=self.root)
        hd.start()
        self.addCleanup(hd.stop)

    def test_no_duplicates_or_lost_on_failure(self):
        with patch.object(h.mag,'read_complete',return_value=[('user','question')]) as read:
            self.assertEqual(h.sync(self.db)['added'],1)
            self.assertEqual(h.sync(self.db)['requested'],0)
            read.assert_called_once()
            self.index[('pi','demo')]['output']=5
            read.side_effect=ValueError('failure')
            self.assertFalse(h.sync(self.db)['complete'])
            read.side_effect=None
            read.return_value=[('user','question changed')]
            self.assertEqual(h.sync(self.db)['changed'],1)
            self.listing.return_value={}
            self.assertFalse(h.sync(self.db)['complete'])
        with h.reader(self.db) as d:
            self.assertEqual(d.execute('SELECT count(*) FROM history').fetchone()[0],2)

    def test_changing_and_empty(self):
        with patch.object(h.mag,'read_complete',return_value=[('user','fragment')]) as read:
            self.listing.side_effect=[self.index,{}]
            report=h.sync(self.db)
            self.assertEqual(report['pending'],1)
            self.assertFalse(report['complete'])
            self.assertTrue(report['issues'])
            self.listing.side_effect=None
            read.return_value=[]
            report=h.sync(self.db)
            self.assertEqual(report['empty'],1)
            self.assertFalse(report['complete'])
            self.assertFalse(h.sync(self.db)['complete'])
        with h.reader(self.db) as d:
            self.assertEqual(d.execute('SELECT count(*) FROM history').fetchone()[0],1)
            self.assertIsNone(d.execute('SELECT success_fp FROM magpie_state').fetchone()[0])

    def test_dsh_versions_survive_magpie_failure(self):
        self.listing.side_effect=ValueError()
        folder=self.root/'.dsh/sessions/device/one'
        folder.mkdir(parents=True)
        for v in (3,4):
            (folder/f'session.v{v}.jsonl.zstd').write_bytes(b'fake')
        with patch.object(h.dsh_export,'extract',return_value=({'delegationDepth':1},[('user','msg')])) as read:
            self.assertEqual(h.sync(self.db)['added'],2)
            self.assertFalse(h.sync(self.db)['complete'])
            self.assertEqual(read.call_count,2)
        with h.reader(self.db) as d:
            self.assertEqual(d.execute("SELECT count(*) FROM history WHERE agent='dsh' AND scope='worker'").fetchone()[0],1)

    def test_new_delegation_evidence_restricts_existing(self):
        with patch.object(h.mag,'read_complete',return_value=[('user','ordinary')]):
            self.assertEqual(h.sync(self.db)['added'],1)
            self.index[('pi','demo')]['origin']='subagent'
            self.assertEqual(h.sync(self.db)['changed'],1)
            with h.reader(self.db) as d:
                self.assertEqual(d.execute("SELECT scope FROM history WHERE native='demo'").fetchone()[0],'worker')

    def test_baseline_losing_source_is_reread(self):
        with patch.object(h.mag,'read_complete',return_value=[('user','question')]):
            h.sync(self.db)
            with sqlite3.connect(self.db) as c:
                c.execute("UPDATE magpie_state SET state='baseline_only'")
                c.execute("DELETE FROM records WHERE source='magpie'")
            c.close()
            self.assertEqual(h.sync(self.db)['added'],1)

    def test_cold_activity_probed_then_retained_until_readable(self):
        row=dict(agent='opencode',id='demo',last='2026-12-10T12:30:00Z')
        self.listing.return_value={('opencode','demo'):row}
        with patch.object(h.mag,'read_complete',return_value=[]) as read:
            failed=h.sync(self.db)
            self.assertEqual(read.call_count,1)
            self.assertEqual(failed['issues'][0][1],'unsupported_activity')
            self.assertFalse(h.sync(self.db)['complete'])
            self.assertEqual(read.call_count,1)
            self.assertFalse(h.sync(self.db,retry=True)['complete'])
            row['last']='2026-12-10T12:31:00Z'
            read.return_value=[('user','visible')]
            recovered=h.sync(self.db)
            self.assertTrue(recovered['complete'])
            self.assertEqual(recovered['added'],1)
            self.assertEqual(h.sync(self.db)['requested'],0)
            self.assertEqual(read.call_count,3)
