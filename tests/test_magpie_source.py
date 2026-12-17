"""Unit tests for magpie_source using a fake ``run_json`` pager."""

import os
import sys
import unittest
from unittest import mock

sys.path.insert(
    0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts")
)

import magpie_source

EXE = "/fake/magpie"
UUID = "123e4567-e89b-42d3-a456-426614174000"
_MISSING = object()


def make_row(**overrides):
    row = {"agent": "agy", "id": "abc"}
    row.update(overrides)
    return row


def part(role="user", text="a", **extra):
    result = {"role": role, "kind": "text", "text": text}
    result.update(extra)
    return result


def page(parts, *, cut=_MISSING, next_value=_MISSING):
    result = {
        "session": {"agent": "agy", "id": "abc"},
        "transcript": {"parts": parts},
    }
    if cut is not _MISSING:
        result["transcript"]["cut"] = cut
    if next_value is not _MISSING:
        result["next"] = next_value
    return result


def call(label="agy:abc", cursor=None):
    args = [EXE, "sessions", "show", label, "--full", "--json"]
    if cursor is not None:
        args += ["--from", cursor]
    return mock.call(*args)


def read_with(pages, row=None):
    with mock.patch("magpie_source.run_json", side_effect=pages) as run_json:
        result = magpie_source.read_complete(EXE, row or make_row())
    return result, run_json


class IdentityTests(unittest.TestCase):
    def test_agy_is_normalized_to_antigravity(self):
        self.assertEqual(
            ("antigravity", "abc"),
            magpie_source.identity({"agent": "agy", "id": "abc"}),
        )

    def test_antigravity_is_unchanged(self):
        self.assertEqual(
            ("antigravity", "abc"),
            magpie_source.identity({"agent": "antigravity", "id": "abc"}),
        )

    def test_pi_path_takes_trailing_uuid(self):
        row = {"agent": "pi", "id": "/home/u/.pi/sessions/" + UUID}
        self.assertEqual(("pi", UUID), magpie_source.identity(row))

    def test_pi_bare_uuid_is_unchanged(self):
        self.assertEqual(
            ("pi", UUID),
            magpie_source.identity({"agent": "pi", "id": UUID}),
        )

    def test_other_agent_and_id_are_unchanged(self):
        self.assertEqual(
            ("codex", "sess-123"),
            magpie_source.identity({"agent": "codex", "id": "sess-123"}),
        )


def fingerprint_row(**overrides):
    row = {
        "agent": "agy",
        "id": "abc",
        "title": "Original title",
        "cwd": "/workspace/project",
        "role": "user",
        "last": "2026-12-13T10:20:30.123Z",
        "input": 100,
        "output": 200,
        "cache_read": 300,
        "cache_write": 400,
        "cost": 12.34,
    }
    row.update(overrides)
    return row


class FingerprintTests(unittest.TestCase):
    def test_stable_nonempty_string(self):
        first = magpie_source.fingerprint(fingerprint_row())
        self.assertIsInstance(first, str)
        self.assertTrue(first)
        self.assertEqual(first, magpie_source.fingerprint(fingerprint_row()))
        self.assertEqual(first, magpie_source.fingerprint(dict(fingerprint_row())))

    def test_sensitive_to_each_listed_field(self):
        base = magpie_source.fingerprint(fingerprint_row())
        changes = [
            ("last millisecond only", {"last": "2026-12-13T10:20:30.124Z"}),
            ("last", {"last": "2026-12-13T10:20:31.123Z"}),
            ("input", {"input": 101}),
            ("output", {"output": 201}),
            ("cache_read", {"cache_read": 301}),
            ("cache_write", {"cache_write": 401}),
            ("cost", {"cost": 12.35}),
            ("title", {"title": "Changed title"}),
            ("cwd", {"cwd": "/workspace/other"}),
            ("role", {"role": "assistant"}),
        ]
        for name, change in changes:
            with self.subTest(field=name):
                changed = magpie_source.fingerprint(fingerprint_row(**change))
                self.assertNotEqual(base, changed)


class ReadCompleteTests(unittest.TestCase):
    def test_single_tail_page_exact_first_call_and_label(self):
        result, run_json = read_with([page([part("user", "a")])])
        self.assertEqual([("user", "a")], result)
        # Original label agy:abc is kept; never normalized to antigravity:abc.
        self.assertEqual([call()], run_json.call_args_list)

    def test_multiple_pages_order_string_cursors_and_label(self):
        pages = [
            page([part("user", "a"), part("assistant", "b")], cut=True, next_value=1),
            page([part("user", "c")], cut=True, next_value=2),
            page([part("assistant", "d")]),
        ]
        result, run_json = read_with(pages)
        self.assertEqual(
            [("user", "a"), ("assistant", "b"), ("user", "c"), ("assistant", "d")],
            result,
        )
        self.assertEqual(
            [call(), call(cursor="1"), call(cursor="2")],
            run_json.call_args_list,
        )

    def test_53_pages_accepted(self):
        pages = []
        expected = []
        for n in range(1, 54):
            text = "page-%d" % n
            expected.append(("user", text))
            if n < 53:
                pages.append(page([part("user", text)], cut=True, next_value=n))
            else:
                pages.append(page([part("user", text)]))
        result, run_json = read_with(pages)
        self.assertEqual(expected, result)
        self.assertEqual(53, run_json.call_count)
        self.assertEqual(call(), run_json.call_args_list[0])
        self.assertEqual(call(cursor="1"), run_json.call_args_list[1])
        self.assertEqual(call(cursor="52"), run_json.call_args_list[-1])

    def test_filters_to_nonempty_user_assistant_text_in_order(self):
        parts = [
            part("user", "keep-1", extra="ignored"),
            part("system", "drop-system"),
            part("user", "drop-kind", kind="image"),
            part("assistant", "drop-no-kind"),
            part("assistant", ""),
            part("user", "   \n\t "),
            part("tool", "drop-tool"),
            part("assistant", "keep-2"),
            {"role": "user", "kind": "text"},
            {"role": "user", "text": "drop-missing-kind"},
            {"kind": "text", "text": "drop-missing-role"},
            part(None, "drop-none-role"),
            part("USER", "drop-case"),
            part("Assistant", "drop-case-2"),
            part("assistant", "keep-3", ts=123, meta={"x": 1}),
        ]
        del parts[3]["kind"]
        result, run_json = read_with([page(parts)])
        self.assertEqual(
            [("user", "keep-1"), ("assistant", "keep-2"), ("assistant", "keep-3")],
            result,
        )
        self.assertEqual(1, run_json.call_count)

    def test_empty_parts_returns_empty_list(self):
        result, _ = read_with([page([])])
        self.assertEqual([], result)

    def test_all_filtered_out_returns_empty_list(self):
        parts = [part("system", "x"), part("user", "")]
        result, _ = read_with([page(parts)])
        self.assertEqual([], result)

    def test_repeated_cursor_raises_value_error(self):
        pages = [
            page([part("user", "a")], cut=True, next_value=1),
            page([part("user", "b")], cut=True, next_value=1),
        ]
        with mock.patch("magpie_source.run_json", side_effect=pages) as run_json:
            with self.assertRaises(ValueError):
                magpie_source.read_complete(EXE, make_row())
        self.assertGreaterEqual(run_json.call_count, 2)

    def test_repeated_cursor_after_progress_raises_value_error(self):
        pages = [
            page([part("user", "a")], cut=True, next_value=1),
            page([part("user", "b")], cut=True, next_value=2),
            page([part("user", "c")], cut=True, next_value=2),
        ]
        with mock.patch("magpie_source.run_json", side_effect=pages) as run_json:
            with self.assertRaises(ValueError):
                magpie_source.read_complete(EXE, make_row())
        self.assertGreaterEqual(run_json.call_count, 3)

    def test_truncated_page_without_next_raises_value_error(self):
        pages = [page([part("user", "a")], cut=True)]
        with mock.patch("magpie_source.run_json", side_effect=pages) as run_json:
            with self.assertRaises(ValueError):
                magpie_source.read_complete(EXE, make_row())
        self.assertEqual(1, run_json.call_count)

    def test_truncated_second_page_without_next_raises_value_error(self):
        pages = [
            page([part("user", "a")], cut=True, next_value=7),
            page([part("user", "b")], cut=True),
        ]
        with mock.patch("magpie_source.run_json", side_effect=pages) as run_json:
            with self.assertRaises(ValueError):
                magpie_source.read_complete(EXE, make_row())
        self.assertEqual([call(), call(cursor="7")], run_json.call_args_list)

    def test_nonconsecutive_repeated_cursor_raises_value_error(self):
        pages = [
            page([part("user", "a")], cut=True, next_value=1),
            page([part("user", "b")], cut=True, next_value=2),
            page([part("user", "c")], cut=True, next_value=1),
        ]
        with mock.patch("magpie_source.run_json", side_effect=pages) as run_json:
            with self.assertRaises(ValueError):
                magpie_source.read_complete(EXE, make_row())
        self.assertGreaterEqual(run_json.call_count, 3)

    def test_200_pages_still_with_next_raises_value_error(self):
        pages = [
            page([part("user", "p%d" % n)], cut=True, next_value=n)
            for n in range(1, 201)
        ]
        with mock.patch("magpie_source.run_json", side_effect=pages) as run_json:
            with self.assertRaises(ValueError):
                magpie_source.read_complete(EXE, make_row())
        # A safety cap must trip no later than the 200th page; allow the
        # implementation to stop at (or before) that page once it has
        # 200 pages' worth of cursor evidence, but never fetch an
        # unbounded number of pages.
        self.assertLessEqual(run_json.call_count, 200)
        self.assertGreaterEqual(run_json.call_count, 2)


class AccessTests(unittest.TestCase):
    def test_distinguishes_revocation_from_empty_list(self):
        with mock.patch.object(magpie_source,'run_json',return_value=[]), \
             mock.patch.object(magpie_source.subprocess,'run') as check:
            check.return_value.returncode=0
            check.return_value.stdout=b'Agents found later: not read\n  off  Pi (pi)\n'
            with self.assertRaises(magpie_source.NoSessionAccess):
                magpie_source.list_sessions(EXE)
            check.return_value.stdout=b'  on   Pi (pi)\n'
            with self.assertRaisesRegex(ValueError,'invalid_list_or_limit'):
                magpie_source.list_sessions(EXE)


if __name__ == "__main__":
    unittest.main()
