from __future__ import annotations

import re
import unittest
from pathlib import Path
from unittest.mock import patch

import check
from check import GROUPS, main, select_groups

WORKFLOW = Path(__file__).resolve().parents[1] / "workflows" / "live-validation.yml"


class SelectionTests(unittest.TestCase):
    def test_repository_checks_always_run(self):
        self.assertEqual(select_groups([]), ["repo"])
        self.assertEqual(select_groups(["README.md"]), ["repo"])

    def test_changed_resources_select_their_suites(self):
        self.assertEqual(
            select_groups(["live/extensions/pi-compaction-model/src/config.ts",
                           "live/skills/session-search/scripts/session_common.py"]),
            ["repo", "session-search", "pi-compaction-model"],
        )

    def test_missing_updates_base_runs_every_group(self):
        ran = []
        with patch.object(check, "changed_files", return_value=None), \
                patch.object(check, "run", side_effect=lambda group: ran.append(group) or True):
            self.assertEqual(main([]), 0)
        self.assertEqual(ran, list(GROUPS))

    def test_unknown_group_is_rejected(self):
        self.assertEqual(main(["nope"]), 2)

    def test_ci_runs_every_group_through_this_script(self):
        workflow = WORKFLOW.read_text(encoding="utf-8")
        invoked = set(re.findall(r"check\.py ([\w -]+)", workflow))
        self.assertEqual({group for line in invoked for group in line.split()}, set(GROUPS))

    def test_retargeting_a_pr_reruns_the_base_check(self):
        workflow = WORKFLOW.read_text(encoding="utf-8")
        events = re.search(r"^  pull_request:\n(?:    #.*\n)*    types: \[([^\]]+)\]", workflow, re.M)
        self.assertIsNotNone(events)
        self.assertLessEqual({"opened", "synchronize", "reopened", "edited"}, set(events[1].split(", ")))
        self.assertIn("github.base_ref == 'main'", workflow.split("  pr-base:\n", 1)[1])


if __name__ == "__main__":
    unittest.main()
