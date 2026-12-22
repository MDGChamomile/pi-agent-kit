"""Best-effort secret masking and bounded evidence excerpts for the session CLIs."""

from __future__ import annotations

import json
import re
from typing import Any, Iterable

MAX_EVIDENCE_CHARS = 300
SECRET_NAME = (
    r"(?:api[_-]?key|(?:secret|private)[_-]?(?:access[_-]?)?key|access[_-]?token|auth(?:orization)?"
    r"|(?:set-)?cookie|password|passwd|secret|token)"
)
SECRET_FIELD_RE = re.compile(SECRET_NAME + r"\Z", re.I)
SECRET_FIELD = SECRET_NAME + r"""(?:\\*["'])?\s*[:=]\s*"""
AUTH_NAME = r"(?:(?:proxy|x(?:-[a-z0-9]+)*)-)?authorization"
AUTH_HEADER = AUTH_NAME + r"[ \t]*:[ \t]*"
API_KEY_RE = re.compile(r"\b(?:(?:sk|pk)-[A-Za-z0-9_-]{12,}|(?:gh[opsur]|github_pat)_[A-Za-z0-9_]{20,})\b")
PRIVATE_KEY_RE = re.compile(r"-----BEGIN [^-\n]*PRIVATE KEY-----.*?-----END [^-\n]*PRIVATE KEY-----", re.I | re.S)


def _quoted(group: str, delimiter: str = r"""\\*["']""") -> str:
    """Match one quoted value up to the same, equally escaped delimiter or the end of the input."""
    return rf"(?P<{group}>{delimiter})(?:(?!(?<!\\)(?P={group}))[\s\S])*(?:(?P={group})|\Z)"


def _parameter(group: str) -> str:
    return rf"""[\w-]+[ \t]*=[ \t]*(?:{_quoted(group)}|[^\s,;"'\\]*)"""


# One shell word without quotes. It can hold escaped symbols, but ends before a literal \n.
SHELL_WORD = r"""(?:\\[^\sa-z"'\\]|[^\s"'\\])+"""
ESCAPED_QUOTED = _quoted("quote", r"""\\+["']""")
# <name>=<value> pairs. After a comma or semicolon, an item can also be a bare value.
PARAMETER_LIST = (
    rf"""{_parameter("first")}(?:(?:[ \t]*[,;]\s*|[ \t]+){_parameter("next")}"""
    rf"""|[ \t]*[,;][ \t]*(?:{_quoted("item")}|[^\s,;"'\\]*))*"""
)

# Every rule searches the original text, so rules cannot hide text from each other and their
# order does not matter. A rule masks its "value" group, or else everything after its "label".
MASK_RULES: tuple[re.Pattern[str], ...] = (
    # Authorization headers are masked by their boundary, never by scheme syntax.
    # A quoted argument ends at its delimiter. It continues after a fold or a shell line continuation.
    re.compile(
        rf"""(?P<label>(?<!\\)(?P<quote>\\*["'`]){AUTH_HEADER})(?=[ \t]*\S|\r?\n[ \t]+\S)"""
        r"""(?:(?!(?<!\\)(?P=quote))[^\r\n]|\r?\n[ \t]+|(?<=\\)\r?\n)+""", re.I,
    ),
    # An unquoted shell argument can continue on the next line, up to the first unescaped space.
    re.compile(rf"(?P<label>(?<![\w-]){AUTH_NAME}:)(?:\\\r?\n|\\.|[^\s\\])+", re.I),
    # A header on its own line includes the lines indented deeper, so YAML siblings stay visible.
    # A value that starts below its label is "<scheme> <credential>" on one line or on two.
    re.compile(
        rf"""^(?P<label>(?P<indent>[ \t]*){AUTH_HEADER})(?![ \t"'])"""
        r"""(?:[^\r\n]+|\r?\n(?P=indent)[ \t]+[\w-]+(?:[ \t]+[^\r\n]+|[ \t]*(?=\r?\n(?P=indent)[ \t]+\S)))"""
        r"""(?:\r?\n(?P=indent)[ \t]+[^\r\n]*)*""", re.I | re.M,
    ),
    # Any other unquoted header ends with its line.
    re.compile(rf"""(?P<label>(?:(?<![\w"'`-])|(?<=\\[nrt])){AUTH_HEADER})(?![ \t"'])[^\r\n]+""", re.I),
    # The name and "<scheme> <credential>" as two quoted arguments or a pair.
    re.compile(
        rf"""(?P<label>(?<!\\)(?P<name>\\*["']){AUTH_NAME}(?P=name)\s*,\s*)"""
        rf"""(?=\\*["']\s*[a-z][\w-]*[ \t]+\S){_quoted("quote")}""", re.I,
    ),
    # Other unquoted "<scheme> <credential>" values: auth: token ..., an .env assignment, or a value
    # below its label. The credential is a parameter list, a quoted value, or one word.
    re.compile(
        r"""(?P<label>(?:auth["']?\s*[:=]|(?<![a-z])authorization["']?\s*:|authorization["']?\s*=)\s*)"""
        r"""[a-z][\w-]*[ \t]+(?![:=]\s)"""
        rf"""(?:{PARAMETER_LIST}|{_quoted("whole")}|[^\s"'`]+)""", re.I,
    ),
    re.compile(r"(?P<label>\b(?:Bearer|Basic)\s+)[A-Za-z0-9._~+/=-]+", re.I),
    # Cookie headers can contain several cookies and folded continuation lines.
    re.compile(r"(?P<label>(?<![\w-])(?:set-cookie|cookie)[ \t]*:[ \t]*)[^\r\n]*(?:\r?\n[ \t]+[^\r\n]*)*", re.I),
    # Secret-named fields: a quoted value, which may span lines, or one word up to the next field.
    # The value is only looked at, so a field inside or right after it is found as well: auth: above
    # password: x, or a closing quote taken for an opening one, as in "Password: " password="x y".
    # The first two rules cover escaped text: \"password\": \"...\" and password=\"...\".
    re.compile(rf"(?P<label>{SECRET_FIELD})(?=(?P<value>{ESCAPED_QUOTED}))", re.I),
    re.compile(rf"""(?P<label>{SECRET_NAME}\\+["']\s*[:=]\s*)[^\s"'\\,;}}\]]+""", re.I),
    re.compile(
        rf"""(?P<label>{SECRET_FIELD})(?=(?P<value>"(?:\\.|[^"\\])*(?:"|\\?\Z)|'(?:\\.|[^'\\])*(?:'|\\?\Z)"""
        rf"""|(?:(?!{SECRET_FIELD})[^"'\s,;}}])+))""", re.I | re.S,
    ),
    # A record of a name and its value, as in header lists, form fields and environment lists.
    re.compile(
        rf"""(?P<label>(?<!\\)(?P<key>\\*["'])(?:name|key)(?P=key)\s*:\s*(?P=key)[^"'\\]*{SECRET_NAME}(?P=key)\s*,"""
        rf"""\s*(?P=key)value(?P=key)\s*:\s*){_quoted("quote")}""", re.I,
    ),
    # Command options: --password <value>, and the password of -u <user>:<password>.
    re.compile(
        rf"""(?P<label>(?<![\w-])--(?:[a-z0-9]+-)*{SECRET_NAME}[ \t]+)(?:\$?{_quoted("quote")}|(?![<>|&;-]){SHELL_WORD})""", re.I,
    ),
    re.compile(
        r"""(?P<label>(?<![\w-])(?:-u|--user)(?:[ \t]+|=)(?P<quote>\\*["'])?(?=[^\s:]*[a-z])[^\s:"'\\]+:(?!//))"""
        r"""(?(quote)(?:(?!(?<!\\)(?P=quote))[^\r\n])+"""
        rf"""|(?:\$?(?P<inner>\\*["'])(?=\S)(?:(?!(?<!\\)(?P=inner))[^\r\n])+(?P=inner)?|{SHELL_WORD}))""", re.I,
    ),
    re.compile(r"(?P<label>[?&](?:api[_-]?key|access[_-]?token|auth|password|secret|token)=)[^&#\s]+", re.I),
    re.compile(r"(?P<label>https?://)[^\s/@:]+:[^\s/@]+(?=@)", re.I),
    PRIVATE_KEY_RE,
    API_KEY_RE,
)
MARKERS = {PRIVATE_KEY_RE: "[REDACTED_PRIVATE_KEY]", API_KEY_RE: "[REDACTED_KEY]"}


def mask_secrets(value: str) -> str:
    """Replace the union of everything that any rule finds."""
    spans: list[tuple[int, int, str]] = []
    for rule in MASK_RULES:
        for match in rule.finditer(value):
            start = match.end("label") if "label" in rule.groupindex else match.start()
            end = match.end("value") if "value" in rule.groupindex else match.end()
            if start < end:
                spans.append((start, end, MARKERS.get(rule, "[REDACTED]")))
    parts: list[str] = []
    masked_to = -1
    for start, end, marker in sorted(spans):
        if start > masked_to:
            parts += [value[max(masked_to, 0):start], marker]
        masked_to = max(masked_to, end)
    return "".join(parts) + value[max(masked_to, 0):]


def mask_and_shorten_with_metadata(
    value: str, limit: int = MAX_EVIDENCE_CHARS, queries: Iterable[str] = (),
) -> tuple[str, bool]:
    """Return masked evidence and whether normalized masked text was shortened."""
    # Mask before truncation so a secret crossing the truncation boundary cannot leak.
    return shorten_masked(mask_secrets(value), limit, queries)


def mask_json(serialized: str) -> str:
    """Mask decoded strings and secret-named fields without rescanning escaped JSON as text."""
    def is_secret(name: Any) -> bool:
        return isinstance(name, str) and SECRET_FIELD_RE.search(name) is not None

    def redact_fields(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        # The name can also be a value itself: {"name": ..., "value": ...} or a [name, value] header.
        secret_record = any(key.lower() in ("name", "key") and is_secret(value) for key, value in pairs)
        fields = {}
        for key, value in pairs:
            if is_secret(key) or secret_record and key.lower() == "value":
                value = "[REDACTED]"
            elif key.lower().endswith("headers") and isinstance(value, list):
                value = [
                    [item[0], "[REDACTED]"] if isinstance(item, list) and len(item) == 2 and is_secret(item[0]) else item
                    for item in value
                ]
            fields[key] = value
        return fields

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
