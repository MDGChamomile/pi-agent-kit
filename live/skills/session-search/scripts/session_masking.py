"""Best-effort secret masking and bounded evidence excerpts for the session CLIs."""

from __future__ import annotations

import json
import re
from typing import Any, Iterable

MAX_EVIDENCE_CHARS = 300
SECRET_NAME = r"(?:api[_-]?key|access[_-]?token|auth(?:orization)?|(?:set-)?cookie|password|passwd|secret|token)"
SECRET_FIELD_RE = re.compile(SECRET_NAME + r"\Z", re.I)
SECRET_LABEL = SECRET_NAME + r"""\\*["']?\s*[:=]"""
AUTH_NAME = r"(?:(?:proxy|x(?:-[a-z0-9]+)*)-)?authorization"
AUTH_HEADER = AUTH_NAME + r"[ \t]*:[ \t]*"
# One quoted value, ending at the same delimiter or at the end of the input. In malformed text
# it stops before a secret name whose value opens with that delimiter.
QUOTED = rf"""(?P<quote>\\*["'])(?:(?!(?<!\\)(?P=quote)|{SECRET_LABEL}\s*(?P=quote))[\s\S])*(?P=quote)?"""
API_KEY_RE = re.compile(r"\b(?:sk|pk)-[A-Za-z0-9_-]{12,}\b")

MASK_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"-----BEGIN [^-\n]*PRIVATE KEY-----.*?-----END [^-\n]*PRIVATE KEY-----", re.I | re.S), "[REDACTED_PRIVATE_KEY]"),
    # Authorization headers are masked by their boundary, never by scheme syntax: up to the
    # delimiter that opened a quoted argument, or else to the end of the logical line. A quoted
    # argument also continues after a shell line continuation.
    (re.compile(rf"""(?<!\\)(\\*["'`])({AUTH_HEADER})(?=[ \t]*\S|\r?\n[ \t]+\S)(?:(?!(?<!\\)\1)[^\r\n]|\r?\n[ \t]+|(?<=\\)\r?\n)+""", re.I), r"\1\2[REDACTED]"),
    # Only lines indented deeper than the header continue it, so YAML siblings stay visible.
    # A value that starts below its label is "<scheme> <credential>" on one line or on two.
    (re.compile(
        rf"""^([ \t]*)({AUTH_HEADER})(?![ \t"'])(?:[^\r\n]+|\r?\n\1[ \t]+[\w-]+(?:[ \t]+[^\r\n]+|[ \t]*(?=\r?\n\1[ \t]+\S)))"""
        r"""(?:\r?\n\1[ \t]+[^\r\n]*)*""",
        re.I | re.M,
    ), r"\1\2[REDACTED]"),
    (re.compile(rf"""(?:(?<![\w"'`-])|(?<=\\[nrt]))({AUTH_HEADER})(?![ \t"'])[^\r\n]+""", re.I), r"\1[REDACTED]"),
    # The name and "<scheme> <credential>" as two quoted arguments or a pair.
    (re.compile(
        rf"""(?<!\\)((?P<name>\\*["']){AUTH_NAME}(?P=name)\s*,\s*)(?=\\*["'][a-z][\w-]*[ \t]+[^\s"'\\]){QUOTED}""", re.I,
    ), r"\1[REDACTED]"),
    (re.compile(r"\b(Bearer|Basic)\s+[A-Za-z0-9._~+/=-]+", re.I), r"\1 [REDACTED]"),
    (re.compile(r"(?i)(https?://)([^\s/@:]+):([^\s/@]+)@"), r"\1[REDACTED]@"),
    # Header values can contain several cookies and folded continuation lines.
    (re.compile(r"(?im)(?<![\w-])((?:set-cookie|cookie)[ \t]*:[ \t]*)[^\r\n]*(?:\r?\n[ \t]+[^\r\n]*)*"), r"\1[REDACTED]"),
    # Other unquoted "<scheme> <credential>" values: auth: token ..., an .env assignment, or a
    # value below its label. A comma-separated parameter list, as in Digest, is masked with the
    # rest of its last line. Outside that list, every form stops before a secret name, so that
    # the rules below still mask its value.
    (re.compile(
        r"""((?:auth["']?\s*[:=]|(?<![a-z])authorization["']?\s*:|authorization["']?\s*=)\s*)[a-z][\w-]*[ \t]+"""
        rf"""(?![:=]\s)(?:(?![\w-]*{SECRET_LABEL})(?=[\w-]+[ \t]*=)"""
        rf"""(?:[\w-]+[ \t]*=[ \t]*(?:{QUOTED}|(?:(?!{SECRET_LABEL})[^\s,"'\\])+)(?:[ \t]*,\s*(?=[\w-]+[ \t]*=))?)*(?:(?!{SECRET_LABEL})[^\r\n])*"""
        rf"""|(?P<value>\\*["'])(?:(?!(?<!\\)(?P=value)|{SECRET_LABEL})[\s\S])+(?:(?P=value)|\Z)"""
        rf"""|(?:(?!{SECRET_LABEL})[^\s"'`])+)""", re.I,
    ), r"\1[REDACTED]"),
    # JSON or shell text inside another JSON string: \"password\": \"...\" and password=\"...\".
    # The value ends at the same escaped delimiter; deeper escapes belong to the value.
    (re.compile(
        rf"""({SECRET_NAME}(?:\\*["'])?\s*[:=]\s*)(\\+["'])(?:(?!(?<!\\)\2).)*(?:\2|\Z)""", re.I | re.S,
    ), r"\1[REDACTED]"),
    (re.compile(rf"""({SECRET_NAME}\\+["']\s*[:=]\s*)(?!\[REDACTED\])[^\s"'\\,;}}\]]+""", re.I), r"\1[REDACTED]"),
    # Quoted values may contain whitespace, separators, and escaped quotes.
    # An unterminated quoted value is masked through the end of the input.
    (re.compile(
        rf'''(["']?{SECRET_NAME}["']?\s*[:=]\s*)'''
        # Keep the closing delimiter or secret name that follows a value masked above.
        rf'''(?:\[REDACTED\](?=[`\\]|{SECRET_LABEL})'''
        r'''|"(?:\\.|[^"\\])*(?:"|\\?$)|'(?:\\.|[^'\\])*(?:'|\\?$)|[^"'\s,;}]+)''',
        re.I | re.S,
    ), r"\1[REDACTED]"),
    (re.compile(r"(?i)([?&](?:api[_-]?key|access[_-]?token|auth|password|secret|token)=)[^&#\s]+"), r"\1[REDACTED]"),
    (API_KEY_RE, "[REDACTED_KEY]"),
)


def mask_secrets(value: str) -> str:
    for pattern, replacement in MASK_PATTERNS:
        value = pattern.sub(replacement, value)
    return value


def mask_and_shorten_with_metadata(
    value: str, limit: int = MAX_EVIDENCE_CHARS, queries: Iterable[str] = (),
) -> tuple[str, bool]:
    """Return masked evidence and whether normalized masked text was shortened."""
    # Mask before truncation so a secret crossing the truncation boundary cannot leak.
    return shorten_masked(mask_secrets(value), limit, queries)


def mask_json(serialized: str) -> str:
    """Mask decoded strings and secret-named fields without rescanning escaped JSON as text."""
    def redact_fields(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        return {key: "[REDACTED]" if SECRET_FIELD_RE.search(key) else value for key, value in pairs}

    masked = re.sub(
        r'"(?:\\.|[^"\\])*"',
        lambda match: json.dumps(mask_secrets(json.loads(match[0])), ensure_ascii=False),
        serialized,
    )
    return json.dumps(json.loads(masked, object_pairs_hook=redact_fields), ensure_ascii=False)


def shorten_masked(value: str, limit: int, queries: Iterable[str]) -> tuple[str, bool]:
    masked = re.sub(r"\s+", " ", value).strip()
    if limit <= 0:
        return "", bool(masked)
    if len(masked) <= limit:
        return masked, False

    folded = masked.casefold()
    positions = []
    for query in queries:
        query = re.sub(r"\s+", " ", query).strip().casefold()
        if query:
            position = folded.find(query)
            if position >= 0:
                positions.append(position)
    if positions and limit >= 3:
        # casefold can expand characters (e.g. ß -> ss); translate the offset
        # back to masked text without ever consulting the unmasked source.
        target = min(positions)
        folded_offset = 0
        for index, char in enumerate(masked):
            folded_offset += len(char.casefold())
            if folded_offset > target:
                break
        budget = limit - 2  # Reserve both possible omission markers.
        start = min(max(0, index - budget // 2), len(masked) - budget)
        end = start + budget
        return ("…" if start else "") + masked[start:end] + ("…" if end < len(masked) else ""), True
    return masked[: limit - 1] + "…", True
