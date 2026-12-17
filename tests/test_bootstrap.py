import argparse
import sqlite3
import stat
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from test_history import h


class TestBootstrap(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        home = patch("pathlib.Path.home", return_value=Path(self.tmp.name))
        home.start()
        self.addCleanup(home.stop)
        self.db = Path(self.tmp.name) / "history.db"
        sessions = {("pi", "demo"): dict(agent="pi", id="demo", input=10, last="2026-12-10T12:30:00Z")}
        self.sessions = sessions
        for name, value in (("list_sessions", sessions), ("read_complete", [("user", "hello")])):
            p = patch.object(h.mag, name, return_value=value)
            mock = p.start()
            self.addCleanup(p.stop)
            if name == "read_complete":
                self.read_complete = mock

    def test_initialize_0600_and_refuses_existing(self):
        h.initialize(self.db)
        self.assertEqual(stat.S_IMODE(self.db.stat().st_mode), 0o600)
        with self.assertRaises(FileExistsError):
            h.initialize(self.db)

    def test_sync_missing_db_raises_and_does_not_create(self):
        with self.assertRaises(sqlite3.OperationalError):
            h.sync(self.db)
        self.assertFalse(self.db.exists())

    def test_sync_once_then_noop_and_subagent_hidden(self):
        h.initialize(self.db)
        self.assertEqual(h.sync(self.db)["added"], 1)
        calls = self.read_complete.call_count
        self.assertEqual(h.sync(self.db)["requested"], 0)
        self.assertEqual(self.read_complete.call_count, calls)
        con = sqlite3.connect(self.db)
        rowid, rid = con.execute("SELECT rowid, id FROM records ORDER BY rowid LIMIT 1").fetchone()
        con.close()
        ns = argparse.Namespace(command="read", value=rid, agent="", bot=None, include_scoped=False, variant=rowid, source=None, offset=0, chars=200)
        with h.reader(self.db) as conn:
            h.lookup(conn, ns)
        session = self.sessions[("pi", "demo")]
        session["origin"] = "subagent"
        session["input"] += 1
        self.assertEqual(h.sync(self.db)["requested"], 1)
        with h.reader(self.db) as conn, self.assertRaises(SystemExit):
            h.lookup(conn, ns)


if __name__ == "__main__":
    unittest.main()
