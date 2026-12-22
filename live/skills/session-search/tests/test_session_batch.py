"""Bounded batch aggregation uses the same event semantics as single search."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from support import (
    SEARCH_SCRIPT as SCRIPT, cli_args, fixture_tree, header, message, session_common, session_events, session_search,
    skill_envelope, write_session,
)


class SessionBatchTests(unittest.TestCase):
    NOW = datetime(2026, 8, 15, tzinfo=timezone.utc)

    def args(self, root, project, *flags):
        return cli_args('aggregate', root, None if '--all-projects' in flags else project, *flags)

    def batch(self, root, project, filters, *flags):
        options = [option for item in filters for option in ('--batch-filter', json.dumps(item))]
        return session_search.aggregate(self.args(root, project, *flags, *options), now=self.NOW)

    def test_batch_matches_individual_summaries_and_shared_warnings(self):
        filters = [
            {}, {'query': ['failure']}, {'query': ['failure', 'repeated'], 'role': ['TOOLRESULT']},
            {'tool': ['bash', 'read'], 'error': True}, {'skill': ['ALPHA']},
            {'role': ['assistant'], 'query': ['not present']}, {'query': ['failure']},
            {'skill': ['alpha'], 'role': ['toolresult'], 'error': False},
        ]
        with fixture_tree() as (root, project, _, _, _, current):
            with patch.dict(os.environ, {'PI_SESSION_FILE': str(current)}):
                result = self.batch(root, project, filters, '--days', '7')
                for index, spec in enumerate(filters, 1):
                    flags = ['--days', '7']
                    for key, value in spec.items():
                        if key == 'error':
                            if value:
                                flags.append('--error')
                        else:
                            for item in value:
                                flags.extend(['--' + key, item])
                    single = session_search.aggregate(self.args(root, project, *flags), now=self.NOW)
                    self.assertEqual(result['batches'][index - 1], {
                        'filter_index': index, 'summary': single['summary'],
                    })
                    self.assertEqual(result['warnings'], single['warnings'])
            self.assertEqual(result['mode'], 'batch')
            self.assertEqual(result['summary']['filters_returned'], 8)
            self.assertEqual(result['summary']['current_session_files_excluded'], 1)
            self.assertFalse(result['evidence_included'])
            self.assertEqual(result['results'], [])
            serialized = json.dumps(result)
            for private in (str(root), str(project), 'session-a', 'TOPSECRET', 'hunter2', 'not present'):
                self.assertNotIn(private, serialized)

    def test_opens_each_file_and_builds_events_only_once(self):
        with fixture_tree() as (root, project, _, primary, other, current):
            opens = Counter()
            original_open = session_common.open_session_file

            def counted_open(path, *args, **kwargs):
                opens[path] += 1
                return original_open(path, *args, **kwargs)

            with patch.dict(os.environ, {'PI_SESSION_FILE': str(current)}), \
                    patch.object(session_common, 'open_session_file', counted_open), \
                    patch.object(session_events, 'events_for_entry', wraps=session_events.events_for_entry) as events:
                result = self.batch(root, project, [{}, {'query': ['failure']}, {'skill': ['alpha']}])
            self.assertEqual(opens, {primary: 1, other: 1})
            self.assertEqual(events.call_count, result['summary']['entries_eligible'])
            self.assertEqual(result['summary']['entries_scanned'], 5)

    def test_partial_read_and_error_session_counts_remain_independent(self):
        with fixture_tree() as (root, project, _, _, _, current):
            damaged = root / 'a' / 'damaged.jsonl'
            errors = [message(str(i), str(i - 1) if i else None, '2026-08-14T00:00:00Z',
                              'toolResult', 'failure', toolName='bash', isError=True) for i in range(2)]
            write_session(damaged, header('damaged', project), errors)
            with damaged.open('ab') as stream:
                stream.write(b'x' * 10000 + b'\xff\n')
            with patch.dict(os.environ, {'PI_SESSION_FILE': str(current)}):
                result = self.batch(root, project, [
                    {'tool': ['bash'], 'error': True}, {'role': ['user']}, {'query': ['absent']},
                ])
            errors_summary, user_summary, absent_summary = [item['summary'] for item in result['batches']]
            self.assertEqual(errors_summary['tool_errors'], {'bash': 3})
            self.assertEqual(errors_summary['tool_error_sessions'], {'bash': 2})
            self.assertEqual(errors_summary['matched_sessions'], 2)
            self.assertEqual(user_summary['matched_sessions'], 1)
            self.assertEqual(absent_summary['matched_sessions'], 0)
            self.assertEqual(result['warnings']['by_kind'], {'invalid_json_line': 1, 'unreadable_file': 1})
            self.assertEqual(result['results'], [])

    def test_batch_never_opens_out_of_root_symlink(self):
        with fixture_tree() as (root, project, _, _, _, _):
            outside = root.parent / 'private.jsonl'
            write_session(outside, header('outside', project), [])
            link = root / 'escape.jsonl'
            link.symlink_to(outside)
            original_open = session_common.open_session_file

            def guarded_open(path, *args, **kwargs):
                self.assertNotEqual(path.resolve(), outside)
                return original_open(path, *args, **kwargs)

            with patch.object(session_common, 'open_session_file', guarded_open):
                self.batch(root, project, [{}, {'error': True}])

    def test_invalid_batch_is_rejected_before_storage(self):
        invalid = [
            ['--batch-filter', '{}'] * 9,
            ['--batch-filter', '[]'], ['--batch-filter', 'null'], ['--batch-filter', '{'],
            ['--batch-filter', '{"query": [], "query": ["private"]}'],
            ['--batch-filter', '{"cwd": "/private"}'],
            ['--batch-filter', '{"error": 1}'], ['--batch-filter', '{"query": "private"}'],
            ['--batch-filter', '{"tool": [1]}'], ['--batch-filter', '{"role": null}'],
            ['--batch-filter', json.dumps({'query': ['x' * 257]})],
            ['--batch-filter', json.dumps({'query': ['x'] * 33})],
            ['--batch-filter', ' ' * 4097],
            ['--batch-filter', '[' * 1500 + ']' * 1500],
        ]
        invalid += [['--batch-filter', '{}', *flags] for flags in [
            ['--include-evidence'], ['--query', 'private'], ['--role', 'user'],
            ['--tool', 'bash'], ['--skill', 'alpha'], ['--error'],
        ]]
        with patch.object(session_common, 'discover_session_files', side_effect=AssertionError('storage accessed')):
            for flags in invalid:
                with self.subTest(flags=flags), self.assertRaises(ValueError):
                    session_search.aggregate(self.args('/unused', '/unused', *flags))

    def test_cli_batch_summary_and_private_input_error(self):
        with fixture_tree() as (root, project, _, _, _, _):
            base = [sys.executable, '-B', str(SCRIPT), '--sessions-root', str(root), '--cwd', str(project)]
            result = subprocess.run(base + ['--batch-filter', '{"query":["failure"]}'],
                                    text=True, capture_output=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(result.stdout)['mode'], 'batch')
            invalid = subprocess.run(base + ['--batch-filter', '{"private-key":"DO_NOT_ECHO"}'],
                                     text=True, capture_output=True)
            self.assertEqual(invalid.returncode, 2)
            self.assertEqual(json.loads(invalid.stdout)['error']['code'], 'INVALID_ARGUMENT')
            self.assertNotIn('DO_NOT_ECHO', invalid.stdout + invalid.stderr)
            self.assertEqual(invalid.stderr, '')

    def test_summary_keys_hide_recorded_text_that_is_not_an_identifier(self):
        private = "PRIVATE/path"
        stamp = "2026-08-14T00:00:00Z"

        def failure(entry_id, tool):
            return message(entry_id, None, stamp, "toolResult", [], toolCallId=entry_id, toolName=tool, isError=True)

        entries = [
            message("role", None, stamp, private, "x"),
            message("object-role", None, stamp, {"path": private}, "x"),
            message("call", None, stamp, "assistant", [
                {"type": "toolCall", "id": "1", "name": {"path": private}, "arguments": {}},
                {"type": "toolCall", "id": "2", "name": "MCP__Server.Tool", "arguments": {}},
                {"type": "toolCall", "id": "3", "name": "read", "arguments": {"path": "/s/My Skill/SKILL.md"}},
            ]),
            message("skill", None, stamp, "user", skill_envelope(private, "/s/a/SKILL.md")),
            failure("e1", private + "-one"), failure("e2", private + "-two"),
            message("nested", None, stamp, "toolResult", [], toolCallId="n", toolName="codemode", isError=False,
                    nestedCalls={"complete": True, "calls": [
                        {"id": "c", "name": private, "arguments": {}, "status": "ok"}]}),
        ]
        with tempfile.TemporaryDirectory() as temp:
            root, project = Path(temp) / "sessions", Path(temp) / "project"
            project.mkdir()
            write_session(root / "a.jsonl", header("a", project), entries)
            single = session_search.aggregate(self.args(root, project), now=self.NOW)
            batch = self.batch(root, project, [{}, {"tool": [private + "-one"]}])
        for output in (single, batch):
            self.assertNotIn("private", json.dumps(output).casefold())
        summary = single["summary"]
        self.assertEqual(batch["batches"][0]["summary"], summary)
        self.assertEqual(summary["roles"], {"assistant": 1, "toolresult": 3, "unknown": 2, "user": 1})
        self.assertEqual(summary["tool_calls"], {"mcp__server.tool": 1, "read": 1, "unknown": 2})
        self.assertEqual(summary["tool_errors"], {"unknown": 2})
        self.assertEqual(summary["tool_error_sessions"], {"unknown": 1})
        self.assertEqual(summary["direct_skill_calls"], {"unknown": 1})
        self.assertEqual(summary["skill_file_read_attempts"], {"my skill": 1})
        # Filters still compare the recorded name.
        self.assertEqual(batch["batches"][1]["summary"]["tool_errors"], {"unknown": 1})

    def test_summary_key_accepts_identifiers_only(self):
        for name in ("read", "web_search", "mcp__a-b.c", "도구", "cafe\u0301", "हिन्दी", "x" * 64):
            with self.subTest(name=name):
                self.assertEqual(session_search.summary_key(name, 64), name)
        for name in ("", "a/b", "a\\b", "c:", "k=v", "a@b", '"q"', "a b", ".hidden", "end.", "a\nb", "a\u202eb",
                     "a\u200bb", "\u0301a", "\ud800", "x" * 65, "ß" * 33):
            with self.subTest(name=name):
                self.assertEqual(session_search.summary_key(name, 64), "unknown")
        self.assertEqual(session_search.summary_key("My Skill", 64, spaces=True), "my skill")
        # Key shapes that evidence masking knows are never identifiers.
        for name in ("sk-FAKEFAKEFAKEFAKE", "PK-fakefakefakefake", "ghp_" + "FAKE" * 9, "use sk-FAKEFAKEFAKEFAKE"):
            with self.subTest(name=name):
                self.assertEqual(session_search.summary_key(name, 64, spaces=True), "unknown")
        self.assertEqual(session_search.summary_key("sk-learn", 64), "sk-learn")

    def test_tool_events_with_an_empty_name_are_counted_as_unknown(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            write_session(root / "session.jsonl", header("s", root), [
                message("call", None, "2026-08-14T00:00:00Z", "assistant", [
                    {"type": "text", "text": "plain"}, {"type": "toolCall", "id": "c", "name": "", "arguments": {}},
                ]),
                message("result", "call", "2026-08-14T00:00:00Z", "toolResult", "boom", toolCallId="c", toolName="", isError=True),
            ])
            single = session_search.aggregate(self.args(root, root), now=self.NOW)["summary"]
            batch = self.batch(root, root, [{}])["batches"][0]["summary"]
        for summary in (single, batch):
            self.assertEqual(summary["tool_calls"], {"unknown": 1})
            self.assertEqual(summary["tool_errors"], {"unknown": 1})
            self.assertEqual(summary["tool_error_sessions"], {"unknown": 1})

    def test_result_names_are_masked_like_evidence(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            write_session(root / "session.jsonl", header("s", root), [
                message("skill", None, "2026-08-14T00:00:00Z", "user", skill_envelope("token=FAKE_SKILL", "/s/SKILL.md")),
                message("named", "skill", "2026-08-14T00:00:00Z", "user", skill_envelope("My Skill", "/m/SKILL.md")),
                message("call", "named", "2026-08-14T00:00:00Z", "assistant", [
                    {"type": "toolCall", "id": "a", "name": "Authorization: Token FAKE_TOOL", "arguments": {}},
                    {"type": "toolCall", "id": "b", "name": "sk-FAKEFAKEFAKEFAKE", "arguments": {}},
                    {"type": "toolCall", "id": "c", "name": "Read", "arguments": {"path": "/s/SKILL.md"}},
                    {"type": "toolCall", "id": "d", "name": "mcp__Server.tool", "arguments": {}},
                ]),
            ])
            output = session_search.aggregate(self.args(root, root, "--include-evidence"), now=self.NOW)
            flags = ["--tool", "Authorization: Token FAKE_TOOL"]
            by_name = session_search.aggregate(self.args(root, root, *flags), now=self.NOW)
        self.assertNotIn("fake", json.dumps(output).casefold())
        self.assertEqual({item["tool_name"] for item in output["results"]},
                         {None, "Authorization: [REDACTED]", "[REDACTED_KEY]", "Read", "mcp__Server.tool"})
        self.assertIn(["My Skill"], [item.get("direct_skills") for item in output["results"]])
        # Filters still compare the recorded name.
        self.assertEqual(by_name["summary"]["matched_events"], 1)


if __name__ == '__main__':
    unittest.main()
