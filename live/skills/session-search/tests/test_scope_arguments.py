"""Keep the shared storage/project options equivalent across all CLI modes."""
import os
from pathlib import Path
import unittest
from unittest.mock import patch

from support import session_common, session_recall, session_search


class ScopeArgumentTests(unittest.TestCase):
    def parse(self, mode, *options):
        if mode == "aggregate":
            return session_search.build_parser().parse_args(list(options))
        return session_recall.build_parser().parse_args([
            mode, "--term", "needle", *options,
            *(["--include-evidence"] if mode == "recall" else []),
        ])

    def test_defaults_match_across_modes(self):
        with patch.dict(os.environ, {"PI_CODING_AGENT_SESSION_DIR": "", "PI_CODING_AGENT_DIR": ""}), \
                patch.object(session_common.os, "getcwd", return_value="/synthetic-project"):
            for mode in ["aggregate", "find", "recall"]:
                with self.subTest(mode=mode):
                    args = self.parse(mode)
                    self.assertEqual(args.cwd, "/synthetic-project")
                    self.assertFalse(args.all_projects)
                    self.assertFalse(args.include_current)
                    self.assertEqual(args.sessions_root, Path.home() / ".pi" / "agent" / "sessions")

    def test_explicit_options_match_across_modes(self):
        for mode in ["aggregate", "find", "recall"]:
            with self.subTest(mode=mode):
                args = self.parse(mode, "--cwd", "project", "--include-current",
                                  "--sessions-root", "primary")
                self.assertEqual(args.cwd, "project")
                self.assertFalse(args.all_projects)
                self.assertTrue(args.include_current)
                self.assertEqual(args.sessions_root, Path("primary"))
                self.assertTrue(self.parse(mode, "--all-projects").all_projects)

    def test_dash_prefixed_strings_use_equals_across_modes(self):
        for mode in ("aggregate", "find", "recall"):
            options = ["--cwd", "--sessions-root"]
            options += (["--query", "--role", "--tool", "--skill"] if mode == "aggregate"
                        else ["--term"])
            for value in ("-inf", "-infinity", "-nan"):
                for option in options:
                    with self.subTest(mode=mode, option=option, value=value):
                        args = self.parse(mode, f"{option}={value}")
                        actual = getattr(args, option[2:].replace("-", "_"))
                        if isinstance(actual, list):
                            actual = actual[-1]
                        self.assertEqual(str(actual), value)
                        with self.assertRaises(session_common.InvalidArgumentError):
                            self.parse(mode, option, value)

    def test_option_abbreviations_are_rejected_across_modes(self):
        for mode, option in (("aggregate", "--all-proj"), ("find", "--all-proj"), ("recall", "--all-proj"),
                             ("aggregate", "--include-ev"), ("recall", "--continu=token")):
            with self.subTest(mode=mode, option=option), self.assertRaises(session_common.InvalidArgumentError):
                self.parse(mode, option)

    def test_project_options_remain_mutually_exclusive(self):
        for mode in ["aggregate", "find", "recall"]:
            with self.subTest(mode=mode), self.assertRaises(session_common.InvalidArgumentError):
                self.parse(mode, "--all-projects", "--cwd", "project")

    def test_storage_default_is_resolved_when_each_parser_is_built(self):
        for root in ["first-store", "second-store"]:
            with patch.dict(os.environ, {"PI_CODING_AGENT_SESSION_DIR": root}):
                for mode in ["aggregate", "find", "recall"]:
                    with self.subTest(root=root, mode=mode):
                        self.assertEqual(self.parse(mode).sessions_root, Path(root).absolute())
