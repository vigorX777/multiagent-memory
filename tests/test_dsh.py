"""Tests for scripts/dsh_export.py: extract(path) and build_text(messages).

Stdlib only. dsh_export.subprocess.run is patched to return a fake completed
process (stdout bytes + returncode); no real zstd is spawned.

Bad-line policy (target behaviour after planned fix): malformed JSON lines
and invalid UTF-8 raise ValueError (json.JSONDecodeError /
UnicodeDecodeError subclass it) instead of silent skip/replace.
"""

import json
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

_SCRIPTS_DIR = Path(__file__).resolve().parent.parent / "scripts"
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

import dsh_export  # noqa: E402

PATH = "fake/session.zst"
MISSING = object()
NL = chr(10)
NL2 = chr(10) + chr(10)


def encode(records):
    lines = [json.dumps(r, ensure_ascii=False) for r in records]
    return (NL.join(lines) + NL).encode("utf-8") if lines else b""


def session(**kw):
    rec = {"type": "session", "id": "s1", "title": "orig-title",
           "delegationDepth": 2}
    rec.update(kw)
    return rec


def title(t):
    return {"type": "session/title", "data": {"title": t}}


def user(content, source="user"):
    data = {"content": content}
    if source is not MISSING:
        data["source"] = {"kind": source}
    return {"type": "user/message", "data": data}


def user_text(text, source="user"):
    return user([{"type": "text", "text": text}], source)


def assistant(content):
    return {"type": "assistant/message",
            "data": {"message": {"content": content}}}


def assistant_text(text):
    return assistant([{"type": "text", "text": text}])


class Case(unittest.TestCase):
    def extract(self, records=None, stdout=None, returncode=0):
        if stdout is None:
            stdout = encode(records or [])
        fake = SimpleNamespace(returncode=returncode, stdout=stdout)
        with patch("dsh_export.subprocess.run", return_value=fake) as run:
            result = dsh_export.extract(PATH)
        return result, run

    def extract_error(self, exc, stdout, returncode=0):
        fake = SimpleNamespace(returncode=returncode, stdout=stdout)
        with patch("dsh_export.subprocess.run", return_value=fake):
            with self.assertRaises(exc):
                dsh_export.extract(PATH)

class TestVisibleText(Case):
    def test_extract_calls_zstd_dc_on_given_path(self):
        _, run = self.extract([user_text('hello')])
        run.assert_called_once_with([dsh_export.ZSTD, '-dc', PATH], capture_output=True)

    def test_user_and_assistant_text_kept_stripped_in_order(self):
        records = [session(), user_text('  first question' + NL), assistant_text('  first answer  '), user_text('second question')]
        (meta, merged), _ = self.extract(records)
        self.assertEqual(meta['id'], 's1')
        self.assertEqual(merged, [('user', 'first question'), ('assistant', 'first answer'), ('user', 'second question')])

    def test_multiple_text_blocks_in_one_message(self):
        records = [user([{'type': 'text', 'text': 'q1'}, {'type': 'text', 'text': 'q2'}]), assistant([{'type': 'text', 'text': 'a1'}, {'type': 'text', 'text': 'a2'}])]
        _, merged = self.extract(records)[0]
        self.assertEqual(merged, [('user', 'q1' + NL2 + 'q2'), ('assistant', 'a1' + NL2 + 'a2')])

    def test_empty_or_whitespace_text_dropped_and_blank_lines_ok(self):
        records = [user_text('   ' + NL + chr(9) + ' '), assistant_text(''), user_text('real question'), assistant_text('   '), assistant_text('real answer')]
        stdout = NL.encode() + encode(records) + (NL2).encode()
        _, merged = self.extract(stdout=stdout)[0]
        self.assertEqual(merged, [('user', 'real question'), ('assistant', 'real answer')])

    def test_unknown_record_types_ignored(self):
        records = [{'type': 'session/meta', 'data': {'x': 1}}, user_text('q'), {'type': 'other'}, assistant_text('a')]
        _, merged = self.extract(records)[0]
        self.assertEqual(merged, [('user', 'q'), ('assistant', 'a')])

class TestInjectedAndNonUser(Case):
    def test_user_runtime_injections_excluded(self):
        injected = ['<system-reminder>do not save</system-reminder>', '   <system-reminder>leading space</system-reminder>', 'Current runtime context follows', 'Current runtime context' + NL + 'more', 'Time sampled while the user typed', 'The following workspace instructions may be relevant: x', 'prefix <available_skills>hidden</available_skills>']
        records = [user_text(t) for t in injected] + [user_text('real question'), assistant_text('real answer')]
        _, merged = self.extract(records)[0]
        self.assertEqual(merged, [('user', 'real question'), ('assistant', 'real answer')])

    def test_injection_like_text_inside_assistant_is_kept(self):
        text = '<system-reminder>quoted in an intentional answer</system-reminder>'
        _, merged = self.extract([assistant_text(text)])[0]
        self.assertEqual(merged, [('assistant', text)])

    def test_non_user_sources_excluded(self):
        for source in ['runtime', 'system', 'tool', 'assistant', '']:
            with self.subTest(source=source):
                _, merged = self.extract([user_text('must not appear', source)])[0]
                self.assertEqual(merged, [])

    def test_missing_source_and_missing_kind_excluded(self):
        records = [user_text('no source', MISSING), {'type': 'user/message', 'data': {'source': {}, 'content': [{'type': 'text', 'text': 'no kind'}]}}, {'type': 'user/message', 'data': {'source': None, 'content': [{'type': 'text', 'text': 'none source'}]}}, user_text('real question')]
        _, merged = self.extract(records)[0]
        self.assertEqual(merged, [('user', 'real question')])

    def test_only_user_source_kind_kept_among_mixed(self):
        records = [user_text('from runtime', 'runtime'), user_text('from user', 'user'), user_text('from system', 'system')]
        _, merged = self.extract(records)[0]
        self.assertEqual(merged, [('user', 'from user')])

class TestNonTextContentExcluded(Case):
    def test_user_non_text_blocks_ignored(self):
        records = [user([{'type': 'text', 'text': 'visible'}, {'type': 'image', 'source': {'data': 'xxx'}}, {'type': 'tool_result', 'content': 'tool output'}, {'type': 'thinking', 'thinking': 'private reasoning'}, {'type': 'text', 'text': 'also visible'}])]
        _, merged = self.extract(records)[0]
        self.assertEqual(merged, [('user', 'visible' + NL2 + 'also visible')])

    def test_assistant_tool_and_thinking_never_saved(self):
        records = [assistant([{'type': 'thinking', 'thinking': 'secret reasoning'}, {'type': 'text', 'text': 'public answer'}, {'type': 'tool_use', 'name': 'Read', 'input': {'path': '/tmp/x'}}, {'type': 'tool_result', 'content': 'file contents'}])]
        _, merged = self.extract(records)[0]
        self.assertEqual(merged, [('assistant', 'public answer')])

    def test_only_tool_or_thinking_blocks_yield_no_message(self):
        records = [assistant([{'type': 'thinking', 'thinking': 'r'}, {'type': 'tool_use', 'name': 'Bash'}]), user([{'type': 'tool_result', 'content': 't'}]), user_text('real')]
        _, merged = self.extract(records)[0]
        self.assertEqual(merged, [('user', 'real')])

    def test_missing_or_empty_content_blocks_yield_no_message(self):
        records = [{'type': 'user/message', 'data': {'source': {'kind': 'user'}}}, {'type': 'user/message', 'data': {'source': {'kind': 'user'}, 'content': None}}, {'type': 'assistant/message', 'data': {}}, {'type': 'assistant/message', 'data': {'message': {}}}, {'type': 'assistant/message', 'data': {'message': {'content': None}}}, user_text('real')]
        _, merged = self.extract(records)[0]
        self.assertEqual(merged, [('user', 'real')])

def marker(role):
    return chr(12304) + role + chr(12305)


class TestMerging(Case):
    def test_adjacent_same_role_merged_with_blank_line(self):
        records = [user_text('q1'), user_text('q2'), user_text('q3'), assistant_text('a1'), assistant_text('a2'), user_text('q4')]
        _, merged = self.extract(records)[0]
        self.assertEqual(merged, [('user', 'q1' + NL2 + 'q2' + NL2 + 'q3'), ('assistant', 'a1' + NL2 + 'a2'), ('user', 'q4')])

    def test_alternating_roles_not_merged(self):
        records = [user_text('q1'), assistant_text('a1'), user_text('q2'), assistant_text('a2')]
        _, merged = self.extract(records)[0]
        self.assertEqual(merged, [('user', 'q1'), ('assistant', 'a1'), ('user', 'q2'), ('assistant', 'a2')])

    def test_excluded_messages_do_not_break_merges(self):
        records = [user_text('q1'), user_text('injected', 'runtime'), user_text('q2'), assistant([{'type': 'thinking', 'thinking': 'r'}]), assistant_text('a1')]
        _, merged = self.extract(records)[0]
        self.assertEqual(merged, [('user', 'q1' + NL2 + 'q2'), ('assistant', 'a1')])


class TestBuildText(Case):
    def test_english_role_markers_and_blank_line_join(self):
        merged = [('user', 'question'), ('assistant', 'answer'), ('user', 'follow-up')]
        expected = marker('user') + 'question' + NL2 + marker('assistant') + 'answer' + NL2 + marker('user') + 'follow-up'
        self.assertEqual(dsh_export.build_text(merged), expected)

    def test_no_chinese_role_labels(self):
        text = dsh_export.build_text([('user', 'q'), ('assistant', 'a')])
        self.assertNotIn(chr(29992) + chr(25143), text)
        self.assertNotIn(chr(21161) + chr(25163), text)
        self.assertIn(marker('user'), text)
        self.assertIn(marker('assistant'), text)

    def test_build_text_empty_and_single(self):
        self.assertEqual(dsh_export.build_text([]), '')
        self.assertEqual(dsh_export.build_text([('user', 'q')]), marker('user') + 'q')
        self.assertEqual(dsh_export.build_text([('assistant', 'a')]), marker('assistant') + 'a')

    def test_build_text_preserves_multiline_body_verbatim(self):
        merged = [('assistant', 'line1' + NL + 'line2' + NL2 + 'para2')]
        self.assertEqual(dsh_export.build_text(merged), marker('assistant') + 'line1' + NL + 'line2' + NL2 + 'para2')

    def test_extract_then_build_text_round_trip(self):
        records = [session(), user_text('q1'), user_text('q2'), assistant_text('a1')]
        _, merged = self.extract(records)[0]
        expected = marker('user') + 'q1' + NL2 + 'q2' + NL2 + marker('assistant') + 'a1'
        self.assertEqual(dsh_export.build_text(merged), expected)

class TestMetadata(Case):
    def test_session_record_becomes_meta_including_delegation_depth(self):
        (meta, _), _ = self.extract([session(delegationDepth=3, extra='x')])
        self.assertEqual(meta['id'], 's1')
        self.assertEqual(meta['title'], 'orig-title')
        self.assertEqual(meta['delegationDepth'], 3)
        self.assertEqual(meta['extra'], 'x')

    def test_delegation_depth_zero_preserved(self):
        (meta, _), _ = self.extract([session(delegationDepth=0)])
        self.assertIn('delegationDepth', meta)
        self.assertEqual(meta['delegationDepth'], 0)

    def test_title_record_updates_session_title(self):
        (meta, _), _ = self.extract([session(), title('new title'), user_text('q')])
        self.assertEqual(meta['title'], 'new title')
        self.assertEqual(meta['delegationDepth'], 2)

    def test_later_title_record_wins(self):
        (meta, _), _ = self.extract([title('t1'), title('t2')])
        self.assertEqual(meta['title'], 't2')

    def test_empty_or_missing_title_does_not_overwrite(self):
        records = [session(), title(''), {'type': 'session/title', 'data': {}}, {'type': 'session/title', 'data': None}, {'type': 'session/title'}]
        (meta, _), _ = self.extract(records)
        self.assertEqual(meta['title'], 'orig-title')

    def test_title_before_session_is_overwritten_by_session(self):
        (meta, _), _ = self.extract([title('early'), session(title='from session')])
        self.assertEqual(meta['title'], 'from session')

    def test_no_session_record_gives_empty_meta(self):
        (meta, merged), _ = self.extract([user_text('q')])
        self.assertEqual(meta, {})
        self.assertEqual(merged, [('user', 'q')])

    def test_empty_stdout_gives_empty_meta_and_messages(self):
        (meta, merged), _ = self.extract(stdout=b'')
        self.assertEqual(meta, {})
        self.assertEqual(merged, [])

class TestFailures(Case):
    def test_decompress_nonzero_raises_runtime_error(self):
        for rc in [1, 2, 127, -1]:
            with self.subTest(returncode=rc):
                self.extract_error(RuntimeError, b'', returncode=rc)

    def test_decompress_failure_message_nonempty(self):
        fake = SimpleNamespace(returncode=1, stdout=b'partial')
        with patch('dsh_export.subprocess.run', return_value=fake):
            with self.assertRaises(RuntimeError) as ctx:
                dsh_export.extract(PATH)
        self.assertTrue(str(ctx.exception))

    def test_malformed_json_line_raises_value_error(self):
        stdout = encode([user_text('q')]) + b'{not json}' + NL.encode()
        self.extract_error(ValueError, stdout)

    def test_malformed_json_first_line_raises_value_error(self):
        self.extract_error(ValueError, b'not json at all' + NL.encode())

    def test_truncated_json_line_raises_value_error(self):
        stdout = encode([user_text('q')]) + b'{"type": "user/message"' + NL.encode()
        self.extract_error(ValueError, stdout)

    def test_invalid_utf8_raises_value_error(self):
        bad = bytes([255, 254]) + b' invalid' + NL.encode()
        self.extract_error(ValueError, encode([user_text('q')]) + bad)

    def test_invalid_utf8_anywhere_raises_value_error(self):
        bad = bytes([255, 254]) + NL.encode()
        self.extract_error(ValueError, bad + encode([user_text('q')]))

    def test_value_error_covers_json_and_unicode_errors(self):
        self.assertTrue(issubclass(json.JSONDecodeError, ValueError))
        self.assertTrue(issubclass(UnicodeDecodeError, ValueError))


if __name__ == '__main__':
    unittest.main()
