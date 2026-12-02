"""Each CLI failure is classified by its cause and reported without paths."""
from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from support import (
    RECALL_SCRIPT, SEARCH_SCRIPT, cli_argv, header, message, session_common, session_recall, session_search,
    write_session,
)

MODES = {
    "aggregate": (session_search, "aggregate"),
    "find": (session_recall, "find_output"),
    "recall": (session_recall, "recall_output"),
}


class ErrorCodeTests(unittest.TestCase):
    def run_cli(self, mode: str, argv: list[str]) -> tuple[int, dict, str]:
        module = MODES[mode][0]
        stdout = io.StringIO()
        with redirect_stdout(stdout):
            code = module.main(argv)
        return code, json.loads(stdout.getvalue()), stdout.getvalue()

    def test_malformed_path_option_is_an_argument_error(self):
        with tempfile.TemporaryDirectory() as temp:
            for mode in MODES:
                with self.subTest(mode=mode):
                    code, result, _ = self.run_cli(mode, cli_argv(mode, temp, "project\0name"))
                    self.assertEqual(code, 2)
                    self.assertEqual(result["error"]["code"], "INVALID_ARGUMENT")

    def test_unexpected_failure_is_not_reported_as_arguments_or_storage(self):
        private = "/home/private-user/sessions/private.jsonl"
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            write_session(root / "session.jsonl", header("session", root), [
                message("m1", None, "2026-08-10T00:00:00Z", "user", "needle"),
            ])
            for mode, (module, function) in MODES.items():
                for error in (ValueError(private), RuntimeError(private), KeyError(private)):
                    with self.subTest(mode=mode, error=type(error).__name__), \
                            patch.object(module, function, side_effect=error):
                        code, result, stdout = self.run_cli(mode, cli_argv(mode, root, root))
                        self.assertEqual(code, 2)
                        self.assertEqual(result["error"]["code"], "INTERNAL_ERROR")
                        self.assertNotIn("/home/private-user", stdout)

    def test_parser_setup_failure_is_path_free(self):
        with tempfile.TemporaryDirectory() as temp:
            for mode in MODES:
                with self.subTest(mode=mode), patch.object(
                    session_common.os, "getcwd", side_effect=FileNotFoundError("/home/private-user/deleted"),
                ):
                    code, result, stdout = self.run_cli(mode, cli_argv(mode, temp, None))
                    self.assertEqual(code, 2)
                    self.assertEqual(result["error"]["code"], "SESSION_STORAGE_UNAVAILABLE")
                    self.assertNotIn("/home/private-user", stdout)

    def test_non_utf8_output_receives_the_same_json_escaped(self):
        with tempfile.TemporaryDirectory() as temp:
            project = Path(temp) / "프로젝트"
            project.mkdir()
            root = Path(temp) / "sessions"
            write_session(root / "session.jsonl", header("session", project), [
                message("m1", None, "2026-08-10T00:00:00Z", "user", "needle 한글"),
            ])
            for mode in ("aggregate", "recall"):
                with self.subTest(mode=mode):
                    command = SEARCH_SCRIPT if mode == "aggregate" else RECALL_SCRIPT
                    argv = cli_argv(mode, root, project, *(["--include-evidence"] if mode == "aggregate" else []))
                    completed = subprocess.run(
                        [sys.executable, "-B", str(command), *argv], capture_output=True, check=False,
                        env={**os.environ, "PI_SESSION_FILE": "", "PYTHONIOENCODING": "ascii:strict"},
                    )
                    self.assertEqual(completed.returncode, 0, completed.stderr)
                    self.assertEqual(completed.stderr, b"")
                    result = json.loads(completed.stdout.decode("ascii"))
                    self.assertIn("한글", json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    unittest.main()
