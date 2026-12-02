"""Each CLI failure is classified by its cause and reported without paths."""
from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from support import cli_argv, header, message, session_recall, session_search, write_session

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


if __name__ == "__main__":
    unittest.main()
