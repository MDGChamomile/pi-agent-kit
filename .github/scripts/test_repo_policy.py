from __future__ import annotations

import subprocess
import tempfile
import unittest
from pathlib import Path, PurePosixPath

from repo_policy import generated_failures, layout_failures, machine_path_failures, policy_failures

COMPLETE = [
    "live/skills/demo/LICENSE", "live/skills/demo/README.md", "live/skills/demo/SKILL.md",
    "live/extensions/tool/LICENSE", "live/extensions/tool/README.md", "live/extensions/tool/package.json",
]


def paths(*names: str) -> list[PurePosixPath]:
    return [PurePosixPath(name) for name in names]


class LayoutTests(unittest.TestCase):
    def test_complete_resources_pass(self):
        self.assertEqual(layout_failures(paths(*COMPLETE, "README.md")), [])

    def test_retired_and_unknown_locations_fail(self):
        failures = layout_failures(paths(*COMPLETE, "retired/skills/old/SKILL.md", "live/prompts/x/a.md", "live/x.md"))
        self.assertEqual(len(failures), 3)
        self.assertIn("Git history", failures[0])

    def test_missing_required_files_fail(self):
        failures = layout_failures(paths("live/skills/demo/SKILL.md", "live/extensions/tool/index.ts"))
        self.assertEqual(sorted(f.rsplit(" ", 1)[1] for f in failures),
                         ["LICENSE", "LICENSE", "README.md", "README.md", "package.json"])

    def test_moved_resources_point_to_their_repositories(self):
        failures = layout_failures(paths(*(f"live/extensions/pi-subagent/{n}" for n in ("LICENSE", "README.md", "package.json"))))
        self.assertEqual(failures, ["live/extensions/pi-subagent: maintained in https://github.com/MDGChamomile/pi-subagent; change it there"])

    def test_discontinued_resources_are_not_restored(self):
        failures = layout_failures(paths(*(f"live/skills/pi-jev/{n}" for n in ("LICENSE", "README.md", "SKILL.md"))))
        self.assertEqual(failures, ["live/skills/pi-jev: discontinued; kept only for reference at https://github.com/MDGChamomile/pi-jev"])


class GeneratedFileTests(unittest.TestCase):
    def test_generated_and_secret_files_fail(self):
        names = ("a/node_modules/x.js", "s/__pycache__/m.pyc", "x.log", ".env", ".env.local",
                 "live/skills/deep-plan/records/p/PLAN.md")
        self.assertEqual(len(generated_failures(paths(*names))), len(names))

    def test_example_env_and_sources_pass(self):
        self.assertEqual(generated_failures(paths(".env.example", "src/env.ts", "README.md")), [])


class MachinePathTests(unittest.TestCase):
    def check(self, text: str) -> list[str]:
        with tempfile.TemporaryDirectory() as temp:
            (Path(temp) / "doc.md").write_text(text, encoding="utf-8")
            return machine_path_failures(Path(temp), paths("doc.md"))

    def test_real_user_paths_fail(self):
        user = "alice"
        for text in (f"/home/{user}/src", f"/Users/{user}/x", f"C:\\Users\\{user}\\x", f'"C:\\\\Users\\\\{user}"'):
            with self.subTest(text=text):
                self.assertEqual(len(self.check(text)), 1)

    def test_placeholders_and_home_shorthand_pass(self):
        for text in ("~/.pi/agent", "/path/to/project", "/home/private-user/x", "/home/runner/work"):
            with self.subTest(text=text):
                self.assertEqual(self.check(text), [])


class RepositoryTests(unittest.TestCase):
    def test_current_repository_passes(self):
        root = Path(subprocess.run(["git", "rev-parse", "--show-toplevel"], capture_output=True, text=True,
                                   check=True, cwd=Path(__file__).parent).stdout.strip())
        self.assertEqual(policy_failures(root), [])


if __name__ == "__main__":
    unittest.main()
