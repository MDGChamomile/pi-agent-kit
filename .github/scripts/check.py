#!/usr/bin/env python3
"""Run the offline checks for changed resources, or for the named groups.

Usage: check.py [--all | GROUP ...]   (no arguments: checks for files changed from updates, or all
                                       groups when no updates ref is available)
"""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PY = sys.executable
SESSION_SEARCH = "live/skills/session-search"
COMPACTION = "live/extensions/pi-compaction-model"

GROUPS: dict[str, tuple[str, list[list[str]]]] = {
    "repo": (".", [
        [PY, "-B", "-m", "unittest", "discover", "-s", ".github/scripts", "-p", "test_*.py"],
        [PY, "-B", ".github/scripts/repo_policy.py"],
        [PY, "-B", ".github/scripts/validate_skills.py"],
    ]),
    "session-search": (SESSION_SEARCH, [[PY, "-B", "-m", "unittest", "discover", "-s", "tests"]]),
    "pi-compaction-model": (COMPACTION, [["bun", "run", "check"]]),
}
PREFIXES = {SESSION_SEARCH + "/": "session-search", COMPACTION + "/": "pi-compaction-model"}


BASE_REFS = ("origin/updates", "upstream/updates", "updates")


def changed_files() -> list[str] | None:
    """Return paths changed since the merge base with updates, or None when no updates ref exists."""
    def git(*args: str) -> str:
        return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True).stdout

    base = next((ref for ref in BASE_REFS if git("rev-parse", "--verify", "-q", ref)), None)
    merge_base = git("merge-base", "HEAD", base).strip() if base else ""
    if not merge_base:
        return None
    names = git("diff", "--name-only", merge_base).splitlines()
    names += git("ls-files", "--others", "--exclude-standard").splitlines()
    return names


def select_groups(files: list[str]) -> list[str]:
    selected = {"repo"}
    for name in files:
        selected.update(group for prefix, group in PREFIXES.items() if name.startswith(prefix))
    return [group for group in GROUPS if group in selected]


def run(group: str) -> bool:
    directory, commands = GROUPS[group]
    cwd = ROOT / directory
    if group == "pi-compaction-model" and (shutil.which("bun") is None or not (cwd / "node_modules").is_dir()):
        print(f"[{group}] SKIPPED: needs bun (see packageManager in package.json) and "
              f"`bun install --frozen-lockfile` in {directory}", file=sys.stderr)
        return False
    for command in commands:
        print(f"[{group}] {' '.join(command)}", file=sys.stderr, flush=True)
        if subprocess.run(command, cwd=cwd).returncode != 0:
            return False
    return True


def main(argv: list[str]) -> int:
    unknown = [name for name in argv if name != "--all" and name not in GROUPS]
    if unknown:
        print(f"unknown group(s): {', '.join(unknown)}; choose from {', '.join(GROUPS)} or --all", file=sys.stderr)
        return 2
    if "--all" in argv:
        groups = list(GROUPS)
    elif argv:
        groups = argv
    else:
        files = changed_files()
        if files is None:
            print(f"no merge base with {' or '.join(BASE_REFS)}; running every group", file=sys.stderr)
            groups = list(GROUPS)
        else:
            groups = select_groups(files)
    failed = [group for group in groups if not run(group)]
    print(f"checks run: {', '.join(groups)}; failed or skipped: {', '.join(failed) or 'none'}", file=sys.stderr)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
