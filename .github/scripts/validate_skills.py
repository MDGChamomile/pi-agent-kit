#!/usr/bin/env python3
"""Check skill frontmatter and maintained Markdown relative links.

This is a lightweight repository check, not a general YAML schema validator.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

REQUIRED_DOCUMENTS = ("README.md", "AGENTS.md", "CONTRIBUTING.md", ".github/PULLFROG.md")


def has_required_frontmatter(text: str) -> bool:
    lines = text.splitlines()
    if not lines or lines[0] != "---":
        return False
    try:
        end = lines.index("---", 1)
    except ValueError:
        return False
    header = lines[1:end]
    for field in ("name", "description"):
        declarations = [
            (index, line.partition(":")[2].strip())
            for index, line in enumerate(header)
            if line.startswith(field + ":")
        ]
        if len(declarations) != 1:
            return False
        index, value = declarations[0]
        if value.startswith(('"', "'")):
            quoted = re.fullmatch(r'''(?:"((?:\\.|[^"\\])*)"|'((?:''|[^'])*)')(?:[ \t]+#.*)?''', value)
            if not quoted or not (quoted.group(1) or quoted.group(2) or "").strip():
                return False
        elif re.fullmatch(r"[>|](?:[1-9][+-]?|[+-][1-9]?)?(?:[ \t]+#.*)?", value):
            # A block marker alone is not a value. Only its indented content counts.
            content = []
            for line in header[index + 1:]:
                if line and not line.startswith((" ", "\t")):
                    break
                content.append(line)
            if not "".join(content).strip():
                return False
        else:
            value = re.split(r"[ \t]+#", value, maxsplit=1)[0].strip()
            if not value or value.startswith("#") or value.casefold() in {"null", "~"}:
                return False
    return True


def validate_relative_links(documents: list[Path]) -> list[str]:
    failures = []
    for document in documents:
        text = document.read_text(encoding="utf-8")
        for target in re.findall(r"\[[^]]*\]\(([^)]+)\)", text):
            destination = target.strip()
            if destination.startswith("<") and destination.endswith(">"):
                destination = destination[1:-1]
            if re.match(r"(?:[a-z][a-z\d+.-]*:|//|#)", destination, re.IGNORECASE):
                continue
            path = (document.parent / destination.split("#", 1)[0]).resolve()
            if not path.exists():
                failures.append(f"broken link: {document} -> {target}")
    return failures


def validate_skills(skills: list[Path]) -> list[str]:
    failures = []
    for skill in skills:
        text = skill.read_text(encoding="utf-8")
        if not has_required_frontmatter(text):
            failures.append(f"invalid frontmatter: {skill}")
    return failures + validate_relative_links(skills)


def markdown_documents(root: Path) -> list[Path]:
    """Tracked and new Markdown files, without ignored files such as local records and dependencies."""
    output = subprocess.run(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard", "-z", "--", "*.md"],
        cwd=root, check=True, capture_output=True, text=True,
    ).stdout
    paths = (root / name for name in output.split("\0") if name)
    return sorted({path for path in paths if path.is_file() and not path.is_symlink()})


def main(root: Path) -> list[str]:
    documents = markdown_documents(root)
    skills = [path for path in documents if path.name == "SKILL.md" and path.is_relative_to(root / "live/skills")]
    failures = [f"missing document: {name}" for name in REQUIRED_DOCUMENTS if root / name not in documents]
    failures += validate_skills(skills)
    return failures + validate_relative_links([path for path in documents if path not in skills])


if __name__ == "__main__":
    problems = main(Path("."))
    if problems:
        raise SystemExit("\n".join(problems))
