#!/usr/bin/env python3
"""Enforce repository layout and content rules on tracked files."""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path, PurePosixPath

RESOURCE_KINDS = {"skills": ("LICENSE", "README.md", "SKILL.md"), "extensions": ("LICENSE", "README.md", "package.json")}
SUBAGENT = "maintained in https://github.com/MDGChamomile/pi-subagent; change it there"
JEV = "discontinued; kept only for reference at https://github.com/MDGChamomile/pi-jev"
MOVED_RESOURCES = {"pi-subagent": SUBAGENT, "subagent": SUBAGENT, "pi-jev": JEV, "jev": JEV}
GENERATED_PARTS = {"node_modules", "__pycache__", ".DS_Store"}
GENERATED_SUFFIXES = {".pyc", ".pyo", ".log"}
PLACEHOLDER_USERS = {"user", "username", "you", "me", "runner", "example", "private-user"}
MACHINE_PATH = re.compile(r"(?:/home/|/Users/|[A-Za-z]:\\\\?Users\\\\?)([A-Za-z0-9._-]+)")


def tracked_files(root: Path) -> list[PurePosixPath]:
    output = subprocess.run(
        ["git", "ls-files", "-z"], cwd=root, check=True, capture_output=True, text=True,
    ).stdout
    return [PurePosixPath(name) for name in output.split("\0") if name]


def layout_failures(files: list[PurePosixPath]) -> list[str]:
    failures = []
    resources: dict[tuple[str, str], set[str]] = {}
    for path in files:
        parts = path.parts
        if parts[0] == "retired":
            failures.append(f"{path}: retired resources live only in Git history; do not restore them")
        if parts[0] != "live":
            continue
        if len(parts) < 4 or parts[1] not in RESOURCE_KINDS:
            failures.append(f"{path}: maintained resources belong in live/skills/<name>/ or live/extensions/<name>/")
            continue
        resources.setdefault((parts[1], parts[2]), set()).add("/".join(parts[3:]))
    for (kind, name), contents in sorted(resources.items()):
        if name in MOVED_RESOURCES:
            failures.append(f"live/{kind}/{name}: {MOVED_RESOURCES[name]}")
        for required in RESOURCE_KINDS[kind]:
            if required not in contents:
                failures.append(f"live/{kind}/{name}: missing {required}")
    return failures


def generated_failures(files: list[PurePosixPath]) -> list[str]:
    failures = []
    for path in files:
        name = path.name
        is_env = name == ".env" or (name.startswith(".env.") and name != ".env.example")
        if (GENERATED_PARTS & set(path.parts) or path.suffix in GENERATED_SUFFIXES or is_env
                or str(path).startswith("live/skills/deep-plan/records/")):
            failures.append(f"{path}: generated, local, or secret-bearing files must not be tracked")
    return failures


def machine_path_failures(root: Path, files: list[PurePosixPath]) -> list[str]:
    failures = []
    for path in files:
        if path.name == "bun.lock":
            continue
        try:
            text = (root / path).read_text(encoding="utf-8")
        except (UnicodeDecodeError, FileNotFoundError):
            continue
        for number, line in enumerate(text.splitlines(), 1):
            for match in MACHINE_PATH.finditer(line):
                if match.group(1).casefold() not in PLACEHOLDER_USERS:
                    failures.append(f"{path}:{number}: absolute machine path {match.group(0)!r}; use ~ or a placeholder")
    return failures


def policy_failures(root: Path) -> list[str]:
    files = tracked_files(root)
    return layout_failures(files) + generated_failures(files) + machine_path_failures(root, files)


if __name__ == "__main__":
    problems = policy_failures(Path(sys.argv[1] if len(sys.argv) > 1 else "."))
    if problems:
        raise SystemExit("\n".join(problems))
