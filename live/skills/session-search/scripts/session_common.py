"""Storage, scope, time, masking, and output helpers shared by the session CLIs."""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import stat
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, BinaryIO, Callable, Iterable, Iterator

MAX_EVIDENCE_CHARS = 300
MAX_WARNING_ITEMS = 100
# File times can trail the clock that stamps entries (coarse kernel clock, FAT rounding).
MTIME_MARGIN_SECONDS = 86400
MIN_UTC_DATETIME = datetime.min.replace(tzinfo=timezone.utc)

SECRET_NAME = r"(?:api[_-]?key|access[_-]?token|auth(?:orization)?|(?:set-)?cookie|password|passwd|secret|token)"
SECRET_FIELD_RE = re.compile(SECRET_NAME + r"\Z", re.I)
AUTH_HEADER = r"(?:(?:proxy|x(?:-[a-z0-9]+)*)-)?authorization[ \t]*:[ \t]*"

MASK_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"-----BEGIN [^-\n]*PRIVATE KEY-----.*?-----END [^-\n]*PRIVATE KEY-----", re.I | re.S), "[REDACTED_PRIVATE_KEY]"),
    # Authorization headers are masked by their boundary, never by scheme syntax: up to the
    # delimiter that opened a quoted argument, or else to the end of the logical line.
    (re.compile(rf"""(?<!\\)(\\*["'`])({AUTH_HEADER})(?=[ \t]*\S|\r?\n[ \t]+\S)(?:(?!(?<!\\)\1)[^\r\n]|\r?\n[ \t]+)+""", re.I), r"\1\2[REDACTED]"),
    # Only lines indented deeper than the header continue it, so YAML siblings stay visible.
    (re.compile(
        rf"""^([ \t]*)({AUTH_HEADER})(?![ \t"'])(?:[^\r\n]+|\r?\n\1[ \t]+[\w-]+[ \t]+[^\r\n]+)"""
        r"""(?:\r?\n\1[ \t]+[^\r\n]*)*""",
        re.I | re.M,
    ), r"\1\2[REDACTED]"),
    (re.compile(rf"""(?:(?<![\w"'`-])|(?<=\\[nrt]))({AUTH_HEADER})(?![ \t"'])[^\r\n]+""", re.I), r"\1[REDACTED]"),
    (re.compile(r"\b(Bearer|Basic)\s+[A-Za-z0-9._~+/=-]+", re.I), r"\1 [REDACTED]"),
    (re.compile(r"(?i)(https?://)([^\s/@:]+):([^\s/@]+)@"), r"\1[REDACTED]@"),
    # Header values can contain several cookies and folded continuation lines.
    (re.compile(r"(?im)(?<![\w-])((?:set-cookie|cookie)[ \t]*:[ \t]*)[^\r\n]*(?:\r?\n[ \t]+[^\r\n]*)*"), r"\1[REDACTED]"),
    # An unquoted assignment of "<scheme> <credential>", as in an .env or .ini file.
    (re.compile(r"(authorization[ \t]*=[ \t]*)[a-z][\w-]*[ \t]+[^\s\"'`]+", re.I), r"\1[REDACTED]"),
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
        # Keep the closing delimiter that follows a header masked above.
        r'''(?:\[REDACTED\](?=[`\\])|"(?:\\.|[^"\\])*(?:"|\\?$)|'(?:\\.|[^'\\])*(?:'|\\?$)|[^"'\s,;}]+)''',
        re.I | re.S,
    ), r"\1[REDACTED]"),
    (re.compile(r"(?i)([?&](?:api[_-]?key|access[_-]?token|auth|password|secret|token)=)[^&#\s]+"), r"\1[REDACTED]"),
    (re.compile(r"\b(?:sk|pk)-[A-Za-z0-9_-]{12,}\b"), "[REDACTED_KEY]"),
)


class InvalidArgumentError(ValueError):
    pass


class SessionStorageError(RuntimeError):
    pass


def pi_environment_path(value: str) -> Path:
    """Expand only Pi's own-home tilde forms, never another user's home."""
    if value == "~":
        return Path.home()
    if value.startswith("~/") or (os.name == "nt" and value.startswith("~\\")):
        return Path.home() / value[2:]
    # Prevent later generic expanduser calls from expanding a literal ~user.
    return Path(value).absolute()


def default_sessions_root() -> Path:
    """Resolve Pi's storage overrides when building a CLI, not at import time."""
    if value := os.environ.get("PI_CODING_AGENT_SESSION_DIR"):
        return pi_environment_path(value)
    agent_dir = os.environ.get("PI_CODING_AGENT_DIR")
    return (pi_environment_path(agent_dir) if agent_dir else Path.home() / ".pi" / "agent") / "sessions"


def parse_timestamp(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        return as_utc(datetime.fromisoformat(value.replace("Z", "+00:00")))
    except (ValueError, OverflowError):
        return None


def as_utc(value: datetime) -> datetime:
    """Convert value to UTC, interpreting a naive datetime as UTC."""
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def format_timestamp(value: datetime | None) -> str | None:
    return value.isoformat().replace("+00:00", "Z") if value is not None else None


def normalized_path(value: str | Path) -> str:
    try:
        return str(Path(value).expanduser().resolve(strict=False))
    except RuntimeError as error:  # Symlink loops before Python 3.13.
        raise SessionStorageError("path could not be resolved") from error


def argument_path(value: str | Path) -> str:
    """Normalize a path option; a malformed value is an argument error, not a storage error."""
    try:
        return normalized_path(value)
    except ValueError as error:
        raise InvalidArgumentError("path option is invalid") from error


def recorded_cwd(value: Any) -> str | None:
    """Return the header's project path, or None when it cannot identify one.

    Empty, relative, "~", and drive-less Windows paths would otherwise resolve
    against whoever runs the search rather than the recorded session.
    """
    if not isinstance(value, str) or not Path(value).is_absolute():
        return None
    try:
        return normalized_path(value)
    except (ValueError, OSError, RuntimeError):
        return None


def mask_secrets(value: str) -> str:
    for pattern, replacement in MASK_PATTERNS:
        value = pattern.sub(replacement, value)
    return value


def mask_and_shorten(
    value: str, limit: int = MAX_EVIDENCE_CHARS, queries: Iterable[str] = (),
) -> str:
    return mask_and_shorten_with_metadata(value, limit, queries)[0]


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


def text_content(content: Any) -> str:
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    return "\n".join(
        block.get("text", "")
        for block in content
        if isinstance(block, dict) and block.get("type") == "text" and isinstance(block.get("text"), str)
    )


class WarningCollector:
    def __init__(self) -> None:
        self._counts: Counter[str] = Counter()
        self._items: list[dict[str, str]] = []
        self._seen: set[tuple[str, str]] = set()

    def add(self, path: Path, kind: str) -> None:
        path_text = str(path)
        key = (path_text, kind)
        if key in self._seen:
            return
        self._seen.add(key)
        self._counts[kind] += 1
        if len(self._items) < MAX_WARNING_ITEMS:
            self._items.append({"path": path_text, "kind": kind})

    @property
    def count(self) -> int:
        return len(self._seen)

    def count_of(self, kind: str) -> int:
        return self._counts.get(kind, 0)

    def output(self, include_items: bool) -> dict[str, Any]:
        result: dict[str, Any] = {
            "count": self.count,
            "by_kind": dict(sorted(self._counts.items())),
        }
        if include_items:
            result["items"] = list(self._items)
            result["truncated"] = self.count > len(self._items)
        return result


def read_session_header(handle: BinaryIO) -> dict[str, Any] | None:
    """Decode only the header; callers retain their own scope and warning policy."""
    text = handle.readline().decode("utf-8")
    try:
        header = json.loads(text)
    except (ValueError, TypeError, RecursionError):
        return None
    return header if isinstance(header, dict) and header.get("type") == "session" else None


def read_session_entries(
    handle: BinaryIO, path: Path, warnings: WarningCollector,
) -> Iterator[dict[str, Any]]:
    """Skip malformed JSON entries; leave I/O and decoding failures to callers."""
    for line in handle:
        text = line.decode("utf-8")
        try:
            entry = json.loads(text)
        except (ValueError, TypeError, RecursionError):
            warnings.add(path, "invalid_json_line")
            continue
        if not isinstance(entry, dict):
            warnings.add(path, "invalid_entry")
            continue
        yield entry


def session_version(header: dict[str, Any], path: Path, warnings: WarningCollector) -> int | None:
    value = header.get("version")
    if value is None:
        warnings.add(path, "missing_session_version")
        return 1
    if not isinstance(value, int) or isinstance(value, bool) or value < 1:
        warnings.add(path, "invalid_session_version")
        return None
    if value > 3:
        warnings.add(path, "unsupported_session_version")
        return None
    return value


def ancestor_ids(entry_id: Any, parent_by_id: dict[str, Any]) -> Iterator[str]:
    """Yield entry_id and its ancestors until a root, an unknown ID, or a cycle.

    Callers decide whether a chain that stops before a root is acceptable.
    """
    seen: set[str] = set()
    while isinstance(entry_id, str) and entry_id in parent_by_id and entry_id not in seen:
        seen.add(entry_id)
        yield entry_id
        entry_id = parent_by_id[entry_id]


@dataclass(frozen=True)
class SessionFile:
    path: Path
    target: Path


@dataclass
class SessionScan:
    header_valid: bool = False
    version: int | None = None
    complete: bool = False


def open_session_file(path: Path) -> BinaryIO:
    # Non-blocking, so a FIFO without a writer cannot stall the scan.
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0))
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise OSError("session is not a regular file")
        return os.fdopen(fd, "rb")
    except BaseException:
        os.close(fd)
        raise


def scan_session(
    file: SessionFile, target_cwd: str | None, warnings: WarningCollector,
    read_entries: Callable[[Path, dict[str, Any], int, Iterator[dict[str, Any]]], None],
) -> SessionScan:
    """Pass a selected file's entries to read_entries under the shared warning policy.

    A None target_cwd selects every project. Otherwise only files whose header
    confirms target_cwd may add warnings; files with an unreadable header or a
    different project stay undisclosed. version is set once the file is selected.
    """
    path = file.path
    scan = SessionScan()
    in_scope = target_cwd is None
    try:
        # Decode only the header line before deciding scope. TextIOWrapper can
        # decode body bytes ahead of readline() and hide an in-scope failure.
        with open_session_file(file.target) as handle:
            header = read_session_header(handle)
            if header is None:
                if in_scope:
                    warnings.add(path, "invalid_header")
                return scan
            scan.header_valid = True
            if target_cwd is not None and recorded_cwd(header.get("cwd")) != target_cwd:
                return scan
            in_scope = True
            scan.version = session_version(header, path, warnings)
            if scan.version is None:
                return scan
            read_entries(path, header, scan.version, read_session_entries(handle, path, warnings))
        scan.complete = True
    except (OSError, UnicodeError):
        if in_scope:
            warnings.add(path, "unreadable_file")
    return scan


class SessionArgumentParser(argparse.ArgumentParser):
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        kwargs.setdefault("allow_abbrev", False)
        super().__init__(*args, **kwargs)

    def error(self, message: str) -> None:
        raise InvalidArgumentError(message)


def add_storage_scope_arguments(parser: argparse.ArgumentParser) -> None:
    scope = parser.add_mutually_exclusive_group()
    scope.add_argument("--all-projects", action="store_true", help="search sessions from every project")
    scope.add_argument("--cwd", default=os.getcwd(), help="project cwd to match exactly (default: current cwd)")
    parser.add_argument("--include-current", action="store_true", help="include PI_SESSION_FILE (excluded by default)")
    parser.add_argument(
        "--sessions-root", type=Path, default=default_sessions_root(), metavar="PATH",
        help="replace the primary sessions directory; default precedence: PI_CODING_AGENT_SESSION_DIR, "
             "PI_CODING_AGENT_DIR/sessions, ~/.pi/agent/sessions",
    )


class CurrentSessionExclusion:
    """Skip the active session file before it is read, unless --include-current is set."""

    def __init__(self, include_current: bool) -> None:
        current = os.environ.get("PI_SESSION_FILE")
        self.current = normalized_path(current) if current and not include_current else None
        self.excluded = 0

    def excludes(self, path_key: str) -> bool:
        if self.current is None or path_key != self.current:
            return False
        self.excluded += 1
        return True

    def summary(self) -> dict[str, int]:
        return {"current_session_files_excluded": self.excluded}


def discover_session_files(
    root: Path, on_outside: Callable[[Path], None] | None = None,
) -> list[SessionFile]:
    """Fail visibly on traversal errors; keep only files that resolve inside the root."""
    try:
        root = root.expanduser()
    except RuntimeError as error:
        raise SessionStorageError("session root is unavailable") from error
    if not root.is_dir():
        raise SessionStorageError("session root is unavailable")
    allowed = normalized_path(root)
    paths: dict[str, SessionFile] = {}

    def traversal_error(error: OSError) -> None:
        raise error

    # Unlike Path.rglob, walk's onerror makes inaccessible subtrees visible.
    # Do not follow nested directory symlinks.
    for directory, _dirs, files in os.walk(root, onerror=traversal_error):
        for name in files:
            if name.endswith(".jsonl"):
                path = Path(directory) / name
                resolved = Path(normalized_path(path))
                if not resolved.is_relative_to(allowed):
                    if on_outside is not None:
                        on_outside(path)
                    continue
                paths.setdefault(str(resolved), SessionFile(path, resolved))
    return sorted(paths.values(), key=lambda file: file.path)


def cutoff_for_days(
    days: float | None, now: datetime | None = None
) -> datetime | None:
    if days is None:
        return None
    if not math.isfinite(days) or days < 0:
        raise InvalidArgumentError("--days must be a finite non-negative number")
    try:
        return as_utc(now or datetime.now(timezone.utc)) - timedelta(days=days)
    except OverflowError as error:
        raise InvalidArgumentError("--days exceeds the supported date range") from error


def add_time_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--days", type=float, help="include entries/messages from the last N days")
    parser.add_argument("--since", metavar="TIMESTAMP",
                        help="inclusive start: YYYY-MM-DDTHH:MM:SS[.ffffff]Z or ±HH:MM offset; not with --days")
    parser.add_argument("--until", metavar="TIMESTAMP",
                        help="exclusive end: same timezone-required format as --since; not with --days")


def parse_time_boundary(value: str) -> datetime:
    # Keep CLI validation separate from the permissive historical-record parser.
    match = re.fullmatch(
        r"([0-9]{4}-[0-9]{2}-[0-9]{2}T(?:[01][0-9]|2[0-3]):[0-9]{2}:[0-9]{2})"
        r"(?:\.([0-9]{1,6}))?(Z|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])", value,
    )
    if match is None:
        raise InvalidArgumentError("time boundary is invalid")
    # Python 3.10 fromisoformat accepts only 3 or 6 fractional digits.
    seconds, fraction, offset = match.groups()
    parsed = parse_timestamp(f"{seconds}.{(fraction or '').ljust(6, '0')}{offset}")
    if parsed is None:
        raise InvalidArgumentError("time boundary is invalid")
    return parsed


@dataclass(frozen=True)
class TimeRange:
    since: datetime | None = None
    until: datetime | None = None

    def contains(self, timestamp: datetime | None) -> bool:
        if self.since is None and self.until is None:
            return True
        return (timestamp is not None
                and (self.since is None or timestamp >= self.since)
                and (self.until is None or timestamp < self.until))

    def may_include_file(self, path: Path) -> bool:
        """False only when the file was last modified well before since.

        Sessions are append-only, so such a file holds no entry in range.
        """
        if self.since is None:
            return True
        try:
            modified = path.stat().st_mtime
        except OSError:
            return True
        return modified >= self.since.timestamp() - MTIME_MARGIN_SECONDS

    def view(self) -> dict[str, str | None]:
        return {"since": format_timestamp(self.since), "until": format_timestamp(self.until)}


def time_range_for_args(args: argparse.Namespace, now: datetime | None = None) -> TimeRange:
    if args.days is not None and (args.since is not None or args.until is not None):
        raise InvalidArgumentError("relative and absolute time bounds cannot be combined")
    since = parse_time_boundary(args.since) if args.since is not None else cutoff_for_days(args.days, now)
    until = parse_time_boundary(args.until) if args.until is not None else None
    if since is not None and until is not None and since >= until:
        raise InvalidArgumentError("time range is empty or reversed")
    return TimeRange(since, until)


def emit_json(value: Any) -> None:
    serialized = json.dumps(value, ensure_ascii=False, sort_keys=True)
    # JSON accepts lone surrogates, but UTF-8 cannot encode them. Keep ordinary
    # Unicode readable while emitting these code points as valid JSON escapes.
    try:
        print(serialized.encode("utf-8", "backslashreplace").decode("utf-8"))
    except UnicodeEncodeError:
        # A stream that cannot encode the text still receives the same JSON, escaped.
        print(json.dumps(value, ensure_ascii=True, sort_keys=True))


def emit_error(code: str, message: str) -> int:
    output = {
        "status": "error",
        "error": {"code": code, "message": message},
        "results": [],
    }
    emit_json(output)
    return 2


def emit_invalid_argument() -> int:
    return emit_error("INVALID_ARGUMENT", "Arguments are invalid.")


def emit_storage_unavailable() -> int:
    return emit_error("SESSION_STORAGE_UNAVAILABLE", "Session storage could not be read.")


def emit_internal_error() -> int:
    # Never echo an unexpected exception: its message can contain local paths.
    return emit_error("INTERNAL_ERROR", "The session helper failed unexpectedly.")
