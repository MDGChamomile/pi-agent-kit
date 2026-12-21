#!/usr/bin/env python3
"""Read-only aggregation of evidence across Pi session JSONL files."""

from __future__ import annotations

import argparse
import functools
import heapq
import json
import posixpath
import re
import sys
import unicodedata
from collections import Counter
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Iterable, Iterator

import session_common
import session_masking

DEFAULT_LIMIT = 20
MAX_BATCH_FILTERS = 8
MAX_BATCH_FILTER_CHARS = 4096
MAX_BATCH_FILTER_VALUES = 32
MAX_BATCH_FILTER_VALUE_CHARS = 256
MAX_ROLE_KEY_CHARS = 64
MAX_TOOL_KEY_CHARS = 128
MAX_SKILL_KEY_CHARS = 64
BATCH_FILTER_LIST_KEYS = ("query", "role", "tool", "skill")
SKILL_ENVELOPE_RE = re.compile(
    r'\A<skill name="([^"\r\n]+)" location="([^"\r\n]+)">\r?\n'
    r'References are relative to [^\r\n]+\.\r?\n\r?\n'
    r'.*\r?\n</skill>(?:\r?\n\r?\n.*)?\Z',
    re.DOTALL,
)
SKILL_FILE_RE = re.compile(r"(?:^|[/\\])([^/\\]+)[/\\]SKILL\.md$", re.IGNORECASE)


def direct_skills(text: str) -> list[str]:
    match = SKILL_ENVELOPE_RE.fullmatch(text)
    return [match.group(1)] if match else []


def recorded_skill_path(path: str, cwd: str = "") -> str:
    """Normalize recorded spellings without accessing today's filesystem."""
    path = path.replace("\\", "/")
    if not posixpath.isabs(path) and not re.match(r"^[A-Za-z]:/", path):
        path = posixpath.join(cwd.replace("\\", "/"), path)
    return posixpath.normpath(path)


def skill_read_name(
    tool_name: str, arguments: Any, names_by_path: dict[str, str] | None = None, cwd: str = "",
) -> str | None:
    if tool_name.lower() != "read" or not isinstance(arguments, dict):
        return None
    path = arguments.get("path")
    if not isinstance(path, str):
        return None
    path = recorded_skill_path(path, cwd)
    if names_by_path and path in names_by_path:
        return names_by_path[path]
    match = SKILL_FILE_RE.search(path)
    return match.group(1) if match else None


def record_skill_identity(
    entry: dict[str, Any], names_by_path: dict[str, str], cwd: str,
) -> dict[str, str]:
    """Copy only on an identity change so sibling branches keep their own state."""
    message = entry.get("message")
    if entry.get("type") != "message" or not isinstance(message, dict) or message.get("role") != "user":
        return names_by_path
    match = SKILL_ENVELOPE_RE.fullmatch(session_common.text_content(message.get("content")))
    if match:
        return {**names_by_path, recorded_skill_path(match.group(2), cwd): match.group(1)}
    return names_by_path


@dataclass(frozen=True)
class EventFilters:
    queries: tuple[str, ...]
    roles: frozenset[str]
    tools: frozenset[str]
    skills: frozenset[str]
    errors_only: bool

    @classmethod
    def from_values(
        cls, query: Iterable[str], role: Iterable[str], tool: Iterable[str], skill: Iterable[str], error: bool,
    ) -> "EventFilters":
        return cls(
            queries=tuple(value.casefold() for value in query),
            roles=frozenset(value.casefold() for value in role),
            tools=frozenset(value.casefold() for value in tool),
            skills=frozenset(value.casefold() for value in skill),
            errors_only=error,
        )

    @classmethod
    def from_args(cls, args: argparse.Namespace) -> "EventFilters":
        return cls.from_values(args.query, args.role, args.tool, args.skill, args.error)


@dataclass
class Event:
    """One message, tool call, or tool result found in a session entry."""

    session_id: str
    file: str
    timestamp: Any
    entry_id: Any
    role: str
    kind: str
    tool_name: str | None
    is_error: bool
    direct_skills: list[str]
    skill_file_read: str | None
    searchable: str
    evidence_raw: str
    on_latest_leaf: bool | None = None

    @property
    def skill_names(self) -> list[str]:
        return self.direct_skills or ([self.skill_file_read] if self.skill_file_read else [])


# Event with one entry's session, timestamp, ID, and role already filled in.
EntryEvent = Callable[..., Event]


def event_matches(event: Event, filters: EventFilters) -> bool:
    if filters.queries:
        searchable = event.searchable.casefold()
        if not all(query in searchable for query in filters.queries):
            return False
    if filters.roles and event.role.casefold() not in filters.roles:
        return False
    if filters.tools and (not event.tool_name or event.tool_name.casefold() not in filters.tools):
        return False
    if filters.errors_only and not event.is_error:
        return False
    if filters.skills and not any(name.casefold() in filters.skills for name in event.skill_names):
        return False
    return True


def _tool_event(
    entry_event: EntryEvent, kind: str, tool_name: str, text: str, read_skill: str | None,
    *, is_error: bool = False,
) -> Event:
    return entry_event(
        kind=kind,
        tool_name=tool_name,
        is_error=is_error,
        direct_skills=[],
        skill_file_read=read_skill,
        searchable="\n".join(filter(None, [tool_name, text, read_skill])),
        evidence_raw=text,
    )


def _call_event(
    entry_event: EntryEvent, tool_name: str, arguments: Any, read_skill: str | None, *, include_arguments: bool,
) -> Event:
    arguments_text = (
        json.dumps(arguments, ensure_ascii=False, sort_keys=True, default=str) if include_arguments else ""
    )
    return _tool_event(entry_event, "skill_file_read" if read_skill else "tool_call", tool_name, arguments_text, read_skill)


@dataclass(frozen=True)
class DirectToolCall:
    call_id: str | None
    name: str
    arguments: Any
    read_skill: str | None


def direct_tool_calls(entry: dict[str, Any], names_by_path: dict[str, str] | None, cwd: str) -> list[DirectToolCall]:
    message = entry.get("message")
    if entry.get("type") != "message" or not isinstance(message, dict) or message.get("role") != "assistant":
        return []
    content = message.get("content")
    if not isinstance(content, list):
        return []
    calls = []
    for block in content:
        if not isinstance(block, dict) or block.get("type") != "toolCall":
            continue
        name = str(block.get("name", "unknown"))
        arguments = block.get("arguments", {})
        call_id = block.get("id")
        calls.append(DirectToolCall(call_id if isinstance(call_id, str) else None, name, arguments,
                                    skill_read_name(name, arguments, names_by_path, cwd)))
    return calls


def _message_event(entry_event: EntryEvent, message: dict[str, Any], role: str) -> Event | None:
    text = session_common.text_content(message.get("content"))
    # Provider failures may have no text content; their details live in errorMessage.
    error_message = message.get("errorMessage")
    if role == "assistant" and isinstance(error_message, str):
        text = "\n".join(filter(None, [text, error_message]))
    skills = direct_skills(text) if role == "user" else []
    is_error = bool(message.get("isError", False) or message.get("stopReason") == "error")
    if not (text or is_error):
        return None
    return entry_event(
        kind="message",
        tool_name=None,
        is_error=is_error,
        direct_skills=skills,
        skill_file_read=None,
        searchable="\n".join([text, *skills]),
        evidence_raw=text,
    )


def _nested_call_events(
    entry_event: EntryEvent, message: dict[str, Any], names_by_path: dict[str, str] | None, cwd: str,
    *, include_arguments: bool,
) -> list[Event]:
    nested = message.get("nestedCalls")
    calls = nested.get("calls") if isinstance(nested, dict) else None
    events: list[Event] = []
    seen: set[str] = set()
    for call in calls if isinstance(calls, list) else []:
        if not isinstance(call, dict):
            continue
        call_id, name, status = call.get("id"), call.get("name"), call.get("status")
        if (not isinstance(call_id, str) or not isinstance(name, str) or not name
                or status not in ("ok", "error", "unfinished") or call_id in seen):
            continue
        seen.add(call_id)
        arguments = call.get("arguments")
        read_skill = skill_read_name(name, arguments, names_by_path, cwd)
        events.append(_call_event(
            entry_event, name, arguments, read_skill, include_arguments=include_arguments and isinstance(arguments, dict),
        ))
        if status != "unfinished":
            error = call.get("error")
            error_text = error if isinstance(error, str) else ""
            events.append(_tool_event(
                entry_event, "tool_error" if status == "error" else "tool_result",
                name, error_text, read_skill, is_error=status == "error",
            ))
    return events


def events_for_entry(
    entry: dict[str, Any],
    session_id: str,
    file: str,
    skills: LinearSkillState | BranchSkillState | None = None,
    *,
    include_arguments: bool = True,
    direct_calls: list[DirectToolCall] | None = None,
) -> list[Event]:
    """Build one entry's message, tool-call, tool-result, and nested-call events.

    skills is the session's skill state after advancing to this entry; without
    it, no recorded skill identity or call correlation applies. Tool-call
    arguments are serialized only with include_arguments, because only a query
    or evidence can use them. direct_calls reuses already parsed calls.
    """
    if entry.get("type") != "message" or not isinstance(entry.get("message"), dict):
        return []
    names_by_path = skills.names_by_path if skills else None
    cwd = skills.cwd if skills else ""
    skill_reads_by_call_id = skills.skill_reads_by_call_id if skills else None
    message = entry["message"]
    role = str(message.get("role", "unknown"))
    entry_event = functools.partial(
        Event, session_id=session_id, file=file, timestamp=entry.get("timestamp"), entry_id=entry.get("id"), role=role,
    )
    events: list[Event] = []
    if role != "toolResult":
        message_event = _message_event(entry_event, message, role)
        if message_event is not None:
            events.append(message_event)
    if direct_calls is None:
        direct_calls = direct_tool_calls(entry, names_by_path, cwd)
    for call in direct_calls:
        events.append(_call_event(entry_event, call.name, call.arguments, call.read_skill, include_arguments=include_arguments))
    if role == "toolResult":
        tool_name = str(message.get("toolName", "unknown"))
        tool_call_id = message.get("toolCallId")
        read_skill = (
            skill_reads_by_call_id.get(tool_call_id)
            if isinstance(tool_call_id, str) and skill_reads_by_call_id is not None
            else None
        )
        events.append(_tool_event(
            entry_event, "tool_error" if message.get("isError") else "tool_result",
            tool_name, session_common.text_content(message.get("content")), read_skill,
            is_error=bool(message.get("isError", False)),
        ))
        events.extend(_nested_call_events(entry_event, message, names_by_path, cwd, include_arguments=include_arguments))
    return events


def skill_read_calls_for_result(
    entry: dict[str, Any], calls_by_id: dict[str, dict[str, str | None]],
    parent_by_id: dict[str, Any],
) -> dict[str, str | None]:
    message = entry.get("message")
    if not isinstance(message, dict) or message.get("role") != "toolResult":
        return {}
    call_id = message.get("toolCallId")
    if not isinstance(call_id, str):
        return {}
    candidates = calls_by_id.get(call_id)
    if not candidates:
        return {}
    for ancestor in session_common.ancestor_ids(entry.get("parentId"), parent_by_id):
        if ancestor in candidates:
            return {call_id: candidates[ancestor]}
    return {}


class LinearSkillState:
    """Version 1 entries form one history, so later records shadow earlier ones."""

    def __init__(self, cwd: str) -> None:
        self.cwd = cwd
        self.names_by_path: dict[str, str] = {}
        self.skill_reads_by_call_id: dict[str, str | None] = {}

    def advance(self, entry: dict[str, Any]) -> list[DirectToolCall]:
        self.names_by_path = record_skill_identity(entry, self.names_by_path, self.cwd)
        calls = direct_tool_calls(entry, self.names_by_path, self.cwd)
        for call in calls:
            if call.call_id is not None:
                self.skill_reads_by_call_id[call.call_id] = call.read_skill
        return calls

    def leaf_membership(self) -> Callable[[Any], bool | None]:
        return lambda _entry_id: True


class BranchSkillState:
    """Version 2+ entries form a tree, so each entry sees only records on its parent chain."""

    def __init__(self, cwd: str) -> None:
        self.cwd = cwd
        self.names_by_path: dict[str, str] = {}
        self.skill_reads_by_call_id: dict[str, str | None] = {}
        self.parent_by_id: dict[str, Any] = {}
        self.leaf_id: str | None = None
        self.identities_by_entry: dict[str, dict[str, str]] = {}
        self.calls_by_id: dict[str, dict[str, str | None]] = {}

    def advance(self, entry: dict[str, Any]) -> list[DirectToolCall]:
        entry_id = entry.get("id")
        parent_id = entry.get("parentId")
        if isinstance(entry_id, str):
            self.parent_by_id[entry_id] = parent_id
            self.leaf_id = entry_id
        names_by_path = self.identities_by_entry.get(parent_id, {}) if isinstance(parent_id, str) else {}
        self.names_by_path = record_skill_identity(entry, names_by_path, self.cwd)
        if isinstance(entry_id, str):
            self.identities_by_entry[entry_id] = self.names_by_path
        calls = direct_tool_calls(entry, self.names_by_path, self.cwd)
        if isinstance(entry_id, str):
            for call in calls:
                if call.call_id is not None:
                    self.calls_by_id.setdefault(call.call_id, {})[entry_id] = call.read_skill
        self.skill_reads_by_call_id = skill_read_calls_for_result(entry, self.calls_by_id, self.parent_by_id)
        return calls

    def leaf_membership(self) -> Callable[[Any], bool | None]:
        leaf_path = set(session_common.ancestor_ids(self.leaf_id, self.parent_by_id))
        return lambda entry_id: entry_id in leaf_path if isinstance(entry_id, str) else None


def result_view(event: Event, queries: Iterable[str] = ()) -> dict[str, Any]:
    result: dict[str, Any] = {
        "session_id": event.session_id,
        "file": event.file,
        "timestamp": event.timestamp,
        "entry_id": event.entry_id,
        "role": event.role,
        "event": event.kind,
        "tool_name": event.tool_name,
        "is_error": event.is_error,
        "on_latest_leaf": event.on_latest_leaf,
    }
    if event.direct_skills:
        result["direct_skills"] = event.direct_skills
    if event.skill_file_read:
        result["skill_file_read"] = event.skill_file_read
    # Call evidence is JSON, or empty when the arguments were not usable. Search stays raw.
    is_json = event.kind in ("tool_call", "skill_file_read") and event.evidence_raw
    masked = session_masking.mask_json(event.evidence_raw) if is_json else session_masking.mask_secrets(event.evidence_raw)
    result["evidence"] = session_masking.shorten_masked(masked, session_masking.MAX_EVIDENCE_CHARS, queries)[0]
    return result


def build_parser() -> argparse.ArgumentParser:
    parser = session_common.SessionArgumentParser(description="Aggregate local evidence across multiple Pi sessions; use /resume for a single session.")
    parser.add_argument("-q", "--query", action="append", default=[], help="case-insensitive literal filter; repeat to require every value (AND)")
    session_common.add_time_arguments(parser)
    session_common.add_storage_scope_arguments(parser)
    parser.add_argument("--role", action="append", default=[], help="message role filter; repeat for alternatives")
    parser.add_argument("--tool", action="append", default=[], help="tool-name filter; repeat for alternatives")
    parser.add_argument("--error", action="store_true", help="include only error events")
    parser.add_argument("--skill", action="append", default=[], help="direct-invocation or skill-file-read name; repeat for alternatives")
    parser.add_argument("--batch-filter", action="append", default=[], metavar="JSON",
                        help=f"independent summary-only filter object; repeat up to {MAX_BATCH_FILTERS} times; "
                             f"keys: {', '.join(BATCH_FILTER_LIST_KEYS)} (string arrays), error (boolean)")
    parser.add_argument("--limit", type=int, default=DEFAULT_LIMIT, help=f"maximum evidence results with --include-evidence (default: {DEFAULT_LIMIT})")
    parser.add_argument(
        "--include-evidence",
        action="store_true",
        help="include masked snippets, session identifiers, and local paths; requires explicit user consent in agent workflows",
    )
    return parser


def aggregate_filters(args: argparse.Namespace) -> list[EventFilters]:
    """Validate a bounded batch before touching session storage; never echo input."""
    raw_filters = args.batch_filter
    if not raw_filters:
        return [EventFilters.from_args(args)]
    if len(raw_filters) > MAX_BATCH_FILTERS:
        raise session_common.InvalidArgumentError("too many batch filters")
    if args.include_evidence or args.query or args.role or args.tool or args.skill or args.error:
        raise session_common.InvalidArgumentError("batch filters cannot mix with evidence or individual filters")

    def unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in pairs:
            if key in result:
                raise session_common.InvalidArgumentError("duplicate filter key")
            result[key] = value
        return result

    filters: list[EventFilters] = []
    for raw in raw_filters:
        if len(raw) > MAX_BATCH_FILTER_CHARS:
            raise session_common.InvalidArgumentError("batch filter is too long")
        try:
            value = json.loads(raw, object_pairs_hook=unique_object)
        except RecursionError as error:
            raise session_common.InvalidArgumentError("filter nesting is too deep") from error
        except session_common.InvalidArgumentError:
            raise
        except ValueError as error:
            raise session_common.InvalidArgumentError("batch filter is not valid JSON") from error
        if not isinstance(value, dict) or value.keys() - {*BATCH_FILTER_LIST_KEYS, "error"}:
            raise session_common.InvalidArgumentError("invalid filter object")
        if not isinstance(value.get("error", False), bool):
            raise session_common.InvalidArgumentError("invalid error filter")
        for key in BATCH_FILTER_LIST_KEYS:
            items = value.get(key, [])
            if not isinstance(items, list) or len(items) > MAX_BATCH_FILTER_VALUES or any(
                not isinstance(item, str) or len(item) > MAX_BATCH_FILTER_VALUE_CHARS for item in items
            ):
                raise session_common.InvalidArgumentError("invalid filter values")
        filters.append(EventFilters.from_values(
            *(value.get(key, []) for key in BATCH_FILTER_LIST_KEYS), value.get("error", False),
        ))
    return filters


def summary_key(name: str, limit: int, *, spaces: bool = False) -> str:
    """Return a case-folded counter key, or "unknown" for a name that is not an identifier.

    The default summary is shown without evidence consent, but recorded names can hold
    paths or other text. Apply this only to counter keys: filters and call correlation
    use the recorded name.
    """
    key = name.casefold()
    is_mark = [unicodedata.category(char).startswith("M") for char in key]
    valid = 0 < len(key) <= limit and not is_mark[0] and key.strip(" .") == key and all(
        char.isalnum() or char in "_-." or (spaces and char == " ") or mark for char, mark in zip(key, is_mark)
    )
    return key if valid else "unknown"


class EventAggregation:
    """Per-filter counters and optional evidence; parsing is shared by all filters."""

    def __init__(self, filters: EventFilters, result_limit: int, include_evidence: bool) -> None:
        self.filters = filters
        self.result_limit = result_limit
        self.include_evidence = include_evidence
        self.result_heap: list[tuple[datetime, int, Event]] = []
        self.result_sequence = 0
        self.matched_sessions = 0
        self.matched_entries = 0
        self.matched_events = 0
        self.counters: dict[str, Counter[str]] = {
            key: Counter() for key in (
                "roles", "tool_calls", "tool_errors", "tool_error_sessions", "direct_skill_calls",
                "skill_file_read_attempts", "skill_file_read_successes", "skill_file_read_errors",
            )
        }
        self.start_session()

    def start_session(self) -> None:
        self.session_matched = False
        self.session_has_evidence = False
        self.session_error_tools: set[str] = set()

    def consume(self, events: list[Event], timestamp: datetime | None) -> None:
        entry_matched = False
        for event in events:
            if not event_matches(event, self.filters):
                continue
            self.matched_events += 1
            if not entry_matched:
                entry_matched = True
                self.matched_entries += 1
                if not self.session_matched:
                    self.session_matched = True
                    self.matched_sessions += 1
                self.counters["roles"][summary_key(event.role, MAX_ROLE_KEY_CHARS)] += 1
            tool_name = event.tool_name
            if event.kind in {"tool_call", "skill_file_read"} and tool_name:
                self.counters["tool_calls"][summary_key(tool_name, MAX_TOOL_KEY_CHARS)] += 1
            if event.is_error and tool_name:
                tool_key = summary_key(tool_name, MAX_TOOL_KEY_CHARS)
                self.counters["tool_errors"][tool_key] += 1
                if tool_key not in self.session_error_tools:
                    self.session_error_tools.add(tool_key)
                    self.counters["tool_error_sessions"][tool_key] += 1
            self.counters["direct_skill_calls"].update(
                summary_key(name, MAX_SKILL_KEY_CHARS, spaces=True) for name in event.direct_skills
            )
            read_skill = event.skill_file_read
            if read_skill:
                counter = {
                    "skill_file_read": "skill_file_read_attempts",
                    "tool_error": "skill_file_read_errors",
                    "tool_result": "skill_file_read_successes",
                }.get(event.kind)
                if counter:
                    self.counters[counter][summary_key(read_skill, MAX_SKILL_KEY_CHARS, spaces=True)] += 1
            if self.result_limit:
                self.result_sequence += 1
                result_key = timestamp or session_common.MIN_UTC_DATETIME
                item = (result_key, self.result_sequence, event)
                if len(self.result_heap) < self.result_limit:
                    heapq.heappush(self.result_heap, item)
                elif item[:2] > self.result_heap[0][:2]:
                    heapq.heapreplace(self.result_heap, item)
                else:
                    continue
                self.session_has_evidence = True

    def mark_branch(self, path: Path, membership: Callable[[Any], bool | None]) -> None:
        for _timestamp, _sequence, event in self.result_heap:
            if event.file == str(path):
                event.on_latest_leaf = membership(event.entry_id)

    def results(self) -> list[dict[str, Any]]:
        return [
            result_view(item[2], self.filters.queries)
            for item in sorted(self.result_heap, key=lambda item: item[:2], reverse=True)
        ]

    def summary(self, scan: dict[str, int]) -> dict[str, Any]:
        return {
            **scan,
            "matched_sessions": self.matched_sessions,
            "matched_entries": self.matched_entries,
            "matched_events": self.matched_events,
            "results_returned": len(self.result_heap),
            "result_limit": self.result_limit,
            "evidence_omitted": not self.include_evidence and self.matched_events > 0,
            "evidence_truncated": self.include_evidence and self.matched_events > len(self.result_heap),
            **{key: dict(sorted(value.items())) for key, value in self.counters.items()},
        }


@dataclass
class ScanCounters:
    files_selected: int = 0
    entries_scanned: int = 0
    entries_eligible: int = 0
    files_skipped_by_mtime: int = 0
    files_attempted: int = 0
    readable_headers: int = 0


def _aggregate_output(
    args: argparse.Namespace, time_range: session_common.TimeRange, target_cwd: str,
    scan: dict[str, int], aggregations: list[EventAggregation], warnings: session_common.WarningCollector,
) -> dict[str, Any]:
    return {
        "status": "ok",
        "evidence_included": args.include_evidence,
        "scope": {
            "cwd": target_cwd if args.include_evidence and not args.all_projects else None,
            "all_projects": args.all_projects,
            "days": args.days,
            **time_range.view(),
            "include_current": args.include_current,
        },
        **({
            "mode": "batch",
            "summary": {**scan, "filters_returned": len(aggregations)},
            "batches": [
                {"filter_index": index, "summary": aggregation.summary(scan)}
                for index, aggregation in enumerate(aggregations, 1)
            ],
        } if args.batch_filter else {"summary": aggregations[0].summary(scan)}),
        "results": aggregations[0].results(),
        "warnings": warnings.output(args.include_evidence),
    }


def aggregate(args: argparse.Namespace, now: datetime | None = None) -> dict[str, Any]:
    time_range = session_common.time_range_for_args(args, now)
    if args.limit < 0:
        raise session_common.InvalidArgumentError("--limit must be non-negative")
    filters = aggregate_filters(args)
    paths = session_common.discover_session_files(args.sessions_root)
    target_cwd = session_common.argument_path(args.cwd)
    file_exclusions = session_common.CurrentSessionExclusion(args.include_current)

    warnings = session_common.WarningCollector()
    result_limit = args.limit if args.include_evidence else 0
    aggregations = [EventAggregation(item, result_limit, args.include_evidence) for item in filters]
    include_arguments = args.include_evidence or any(item.queries for item in filters)
    counters = ScanCounters()

    def read_entries(
        path: Path, header: dict[str, Any], version: int, entries: Iterator[dict[str, Any]],
    ) -> None:
        # Shared counters preserve progress even when a file fails partway through.
        counters.files_selected += 1
        session_id = str(header.get("id", ""))
        for aggregation in aggregations:
            aggregation.start_session()
        header_cwd = header.get("cwd")
        recorded_cwd = header_cwd if isinstance(header_cwd, str) else ""
        state = BranchSkillState(recorded_cwd) if version >= 2 else LinearSkillState(recorded_cwd)

        for entry in entries:
            counters.entries_scanned += 1
            message = entry.get("message")
            nested = message.get("nestedCalls") if isinstance(message, dict) else None
            if isinstance(nested, dict) and nested.get("complete") is not True:
                warnings.add(path, "incomplete_nested_calls")
            if version >= 2 and not isinstance(entry.get("id"), str):
                warnings.add(path, "invalid_entry_id")
            calls = state.advance(entry)

            timestamp = session_common.parse_timestamp(entry.get("timestamp"))
            if not time_range.contains(timestamp):
                continue
            counters.entries_eligible += 1
            events = events_for_entry(
                entry, session_id, str(path), state, include_arguments=include_arguments, direct_calls=calls,
            )
            for aggregation in aggregations:
                aggregation.consume(events, timestamp)

        for aggregation in aggregations:
            if aggregation.session_has_evidence:
                aggregation.mark_branch(path, state.leaf_membership())

    scope_cwd = None if args.all_projects else target_cwd
    for file in paths:
        if file_exclusions.excludes(str(file.target)):
            continue
        if not time_range.may_include_file(file.target):
            counters.files_skipped_by_mtime += 1
            continue
        counters.files_attempted += 1
        file_scan = session_common.scan_session(file, scope_cwd, warnings, read_entries)
        if file_scan.header_valid:
            counters.readable_headers += 1
        if file_scan.version is not None and not file_scan.complete:
            # Keep already counted evidence, but never claim a complete branch scan.
            for aggregation in aggregations:
                aggregation.mark_branch(file.path, lambda _entry_id: None)

    if counters.files_attempted and not counters.readable_headers:
        raise session_common.SessionStorageError("all candidate session files were unreadable or invalid")

    scan = {
        "files_discovered": len(paths),
        "files_selected": counters.files_selected,
        "files_skipped_by_mtime": counters.files_skipped_by_mtime,
        **file_exclusions.summary(),
        "entries_scanned": counters.entries_scanned,
        "entries_eligible": counters.entries_eligible,
    }
    return _aggregate_output(args, time_range, target_cwd, scan, aggregations, warnings)


def main(argv: Iterable[str] | None = None) -> int:
    try:
        args = build_parser().parse_args(argv)
        output = aggregate(args)
    except session_common.InvalidArgumentError:
        return session_common.emit_invalid_argument()
    except (session_common.SessionStorageError, OSError):
        return session_common.emit_storage_unavailable()
    except Exception:
        return session_common.emit_internal_error()
    session_common.emit_json(output)
    return 0


if __name__ == "__main__":
    sys.exit(main())
