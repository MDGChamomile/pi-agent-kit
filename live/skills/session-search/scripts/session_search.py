#!/usr/bin/env python3
"""Read-only aggregation of evidence across Pi session JSONL files."""

from __future__ import annotations

import argparse
import functools
import heapq
import json
import sys
import unicodedata
from collections import Counter
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Iterable, Iterator

import session_common
import session_events
import session_masking
from session_events import Event

DEFAULT_LIMIT = 20
MAX_BATCH_FILTERS = 8
MAX_BATCH_FILTER_CHARS = 4096
MAX_BATCH_FILTER_VALUES = 32
MAX_BATCH_FILTER_VALUE_CHARS = 256
MAX_ROLE_KEY_CHARS = 64
MAX_TOOL_KEY_CHARS = 128
MAX_SKILL_KEY_CHARS = 64
BATCH_FILTER_LIST_KEYS = ("query", "role", "tool", "skill")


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


def _shown_name(name: str) -> str:
    # Recorded names are free text. Mask and shorten them like the evidence beside them.
    return session_masking.mask_and_shorten_with_metadata(name)[0]


def result_view(event: Event, queries: Iterable[str] = ()) -> dict[str, Any]:
    result: dict[str, Any] = {
        "session_id": event.session_id,
        "file": event.file,
        "timestamp": event.timestamp,
        "entry_id": event.entry_id,
        "role": _shown_name(event.role),
        "event": event.kind,
        "tool_name": None if event.tool_name is None else _shown_name(event.tool_name),
        "is_error": event.is_error,
        "on_latest_leaf": event.on_latest_leaf,
    }
    if event.direct_skills:
        result["direct_skills"] = [_shown_name(name) for name in event.direct_skills]
    if event.skill_file_read:
        result["skill_file_read"] = _shown_name(event.skill_file_read)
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


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise session_common.InvalidArgumentError("duplicate filter key")
    return result


def parse_batch_filter(raw: str) -> EventFilters:
    if len(raw) > MAX_BATCH_FILTER_CHARS:
        raise session_common.InvalidArgumentError("batch filter is too long")
    try:
        value = json.loads(raw, object_pairs_hook=_unique_object)
    except RecursionError as error:
        raise session_common.InvalidArgumentError("filter nesting is too deep") from error
    except session_common.InvalidArgumentError:
        raise
    except ValueError as error:
        raise session_common.InvalidArgumentError("batch filter is not valid JSON") from error
    if not isinstance(value, dict) or value.keys() - {*BATCH_FILTER_LIST_KEYS, "error"}:
        raise session_common.InvalidArgumentError("invalid filter object")
    errors_only = value.get("error", False)
    if not isinstance(errors_only, bool):
        raise session_common.InvalidArgumentError("invalid error filter")
    lists = [value.get(key, []) for key in BATCH_FILTER_LIST_KEYS]
    for items in lists:
        if not isinstance(items, list) or len(items) > MAX_BATCH_FILTER_VALUES or any(
            not isinstance(item, str) or len(item) > MAX_BATCH_FILTER_VALUE_CHARS for item in items
        ):
            raise session_common.InvalidArgumentError("invalid filter values")
    return EventFilters.from_values(*lists, errors_only)


def aggregate_filters(args: argparse.Namespace) -> list[EventFilters]:
    """Validate a bounded batch before touching session storage; never echo input."""
    if not args.batch_filter:
        return [EventFilters.from_args(args)]
    if len(args.batch_filter) > MAX_BATCH_FILTERS:
        raise session_common.InvalidArgumentError("too many batch filters")
    if args.include_evidence or args.query or args.role or args.tool or args.skill or args.error:
        raise session_common.InvalidArgumentError("batch filters cannot mix with evidence or individual filters")
    return [parse_batch_filter(raw) for raw in args.batch_filter]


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
    ) and not session_masking.API_KEY_RE.search(key)
    return key if valid else "unknown"


SKILL_READ_COUNTERS = {
    "skill_file_read": "skill_file_read_attempts",
    "tool_result": "skill_file_read_successes",
    "tool_error": "skill_file_read_errors",
}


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
                *SKILL_READ_COUNTERS.values(),
            )
        }
        self.start_session()

    def start_session(self) -> None:
        self.session_matched = False
        self.session_has_evidence = False
        self.session_error_tools: set[str] = set()

    def consume(self, events: list[Event], timestamp: datetime | None) -> None:
        matched = [event for event in events if event_matches(event, self.filters)]
        if not matched:
            return
        if not self.session_matched:
            self.session_matched = True
            self.matched_sessions += 1
        self.matched_entries += 1
        self.matched_events += len(matched)
        # All events of one entry share its role.
        self.counters["roles"][summary_key(matched[0].role, MAX_ROLE_KEY_CHARS)] += 1
        for event in matched:
            self._count_tool(event)
            self._count_skills(event)
            if self.result_limit:
                self._retain(event, timestamp)

    def _count_tool(self, event: Event) -> None:
        if event.tool_name is None:
            return
        tool_key = summary_key(event.tool_name, MAX_TOOL_KEY_CHARS)
        if event.kind in {"tool_call", "skill_file_read"}:
            self.counters["tool_calls"][tool_key] += 1
        if event.is_error:
            self.counters["tool_errors"][tool_key] += 1
            if tool_key not in self.session_error_tools:
                self.session_error_tools.add(tool_key)
                self.counters["tool_error_sessions"][tool_key] += 1

    def _count_skills(self, event: Event) -> None:
        self.counters["direct_skill_calls"].update(
            summary_key(name, MAX_SKILL_KEY_CHARS, spaces=True) for name in event.direct_skills
        )
        counter = SKILL_READ_COUNTERS.get(event.kind)
        if event.skill_file_read and counter:
            self.counters[counter][summary_key(event.skill_file_read, MAX_SKILL_KEY_CHARS, spaces=True)] += 1

    def _retain(self, event: Event, timestamp: datetime | None) -> None:
        """Keep the newest result_limit events; a later event wins a timestamp tie."""
        self.result_sequence += 1
        item = (timestamp or session_common.MIN_UTC_DATETIME, self.result_sequence, event)
        if len(self.result_heap) < self.result_limit:
            heapq.heappush(self.result_heap, item)
        elif item[:2] > self.result_heap[0][:2]:
            heapq.heapreplace(self.result_heap, item)
        else:
            return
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


def _read_session(
    path: Path, header: dict[str, Any], version: int, entries: Iterator[dict[str, Any]], *,
    time_range: session_common.TimeRange, aggregations: list[EventAggregation], counters: ScanCounters,
    warnings: session_common.WarningCollector, include_arguments: bool,
) -> None:
    """Feed one selected session to every aggregation.

    The shared counters preserve progress even when a file fails partway through.
    """
    counters.files_selected += 1
    session_id = str(header.get("id", ""))
    for aggregation in aggregations:
        aggregation.start_session()
    header_cwd = header.get("cwd")
    recorded_cwd = header_cwd if isinstance(header_cwd, str) else ""
    state = session_events.BranchSkillState(recorded_cwd) if version >= 2 else session_events.LinearSkillState(recorded_cwd)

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
        events = session_events.events_for_entry(
            entry, session_id, str(path), state, include_arguments=include_arguments, direct_calls=calls,
        )
        for aggregation in aggregations:
            aggregation.consume(events, timestamp)

    for aggregation in aggregations:
        if aggregation.session_has_evidence:
            aggregation.mark_branch(path, state.leaf_membership())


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
    counters = ScanCounters()

    read_entries = functools.partial(
        _read_session, time_range=time_range, aggregations=aggregations, counters=counters, warnings=warnings,
        include_arguments=args.include_evidence or any(item.queries for item in filters),
    )
    scope_cwd = None if args.all_projects else target_cwd
    for file in paths:
        if file_exclusions.excludes(str(file.target)):
            continue
        if not time_range.may_include_file(file.target):
            counters.files_skipped_by_mtime += 1
            continue
        counters.files_attempted += 1
        file_scan = session_common.scan_session(file, scope_cwd, warnings, read_entries)
        counters.readable_headers += int(file_scan.header_valid)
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
