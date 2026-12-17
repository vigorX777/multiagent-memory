"""Test the scheduled entry in an empty HOME."""
from pathlib import Path
import subprocess
import tempfile
import unittest

class PipelineTests(unittest.TestCase):
    def test_archive_only(self):
        with tempfile.TemporaryDirectory() as d:
            stub=Path(d)/'.local/bin/agent-memory'
            stub.parent.mkdir(parents=True)
            stub.write_text('#!/bin/sh\necho "$@"\nexit 7\n')
            stub.chmod(0o700)
            entry=Path(__file__).resolve().parents[1]/'scripts/daily-sync.sh'
            p=subprocess.run([entry],env={'HOME':d},capture_output=True,text=True)
            self.assertEqual(p.stdout.strip(),'sync')
            self.assertEqual(p.returncode,7)
            self.assertNotRegex(entry.read_text(),r'node|qmd|agent-notes')
