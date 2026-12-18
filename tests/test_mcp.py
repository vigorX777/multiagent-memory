import asyncio
import json
import sqlite3
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import history as h
import history_mcp as m


class McpTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db_path = Path(tmp.name) / 'history.sqlite'
        h.initialize(self.db_path)
        now = time.time()
        with sqlite3.connect(self.db_path) as db:
            db.row_factory = sqlite3.Row
            h.put(db, ('codex', 'open1'), 'magpie', 'codex:open1', 'fp1',
                  {'agent': 'codex', 'title': '多端检索设计', 'cwd': '/tmp/ws/agent-memory'},
                  [('user', '讨论 召回 排序 与 项目目录 过滤'), ('assistant', '采用 SQLite 多词打分方案。' * 120)],
                  now - 3600)
            h.put(db, ('pi', 'bot1'), 'magpie', 'pi:bot1', 'fp2',
                  {'agent': 'pi', 'title': 'Bot 私有任务', 'cwd': '/tmp/.orca/bots/helper'},
                  [('user', '召回 排序 内部指令')], now - 60)
            self.open_id = h.record_id(('codex', 'open1'))
            self.bot_id = h.record_id(('pi', 'bot1'))
            self.bot_var = db.execute("SELECT rowid FROM records WHERE id=?", (self.bot_id,)).fetchone()[0]

    def test_server_and_tool_names(self):
        self.assertEqual(m.server.name, 'agent-memory')
        tools = {t.name for t in asyncio.run(m.server.list_tools())}
        self.assertEqual(tools, {'memory_search', 'memory_read'})

    def test_validation_and_scope_isolation(self):
        with patch.object(m, 'DATABASE', self.db_path):
            with self.assertRaises(ValueError):
                m.memory_search(keyword='x', match='xor')
            with self.assertRaises(ValueError):
                m.memory_search(keyword='x', limit=21)
            with self.assertRaises(ValueError):
                m.memory_search(keyword='x', days=0)
            with self.assertRaises(ValueError):
                m.memory_search(keyword='', since='not-a-date')
            with self.assertRaises(ValueError):
                m.memory_read(id='bad-id')
            with self.assertRaises(ValueError):
                m.memory_read(id=self.open_id, chars=5000)

            # Empty keyword + project/days browse returns open session only.
            hits = json.loads(m.memory_search(project='agent-memory', days=7))
            self.assertEqual(len(hits), 1)
            self.assertEqual(hits[0]['id'], self.open_id)
            self.assertEqual(hits[0]['project'], 'ws/agent-memory')

            # Multi-term search & paginated memory_read.
            hits2 = json.loads(m.memory_search(keyword='SQLite 过滤', match='all'))
            self.assertEqual(hits2[0]['matched'], 2)
            page = json.loads(m.memory_read(id=hits2[0]['id'], variant=hits2[0]['variant'], offset=0, chars=60))
            self.assertEqual(page['offset'], 0)
            self.assertEqual(page['next_offset'], 60)

            # Restricted bot record & exact variant must always be denied.
            self.assertEqual(json.loads(m.memory_search(keyword='内部指令', match='any')), [])
            with self.assertRaises(ValueError):
                m.memory_read(id=self.bot_id)
            with self.assertRaises(ValueError):
                m.memory_read(id=self.bot_id, variant=self.bot_var)


if __name__ == '__main__':
    unittest.main()
