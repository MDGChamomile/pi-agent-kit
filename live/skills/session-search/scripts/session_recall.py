#!/usr/bin/env python3
"""Find and recall bounded evidence from active branches of local Pi sessions."""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Iterator

import session_common
import session_continuation
import session_masking
from session_continuation import Continuation

DEFAULT_CANDIDATE_LIMIT = 10
MAX_CANDIDATE_LIMIT = 50
MAX_TERMS = 8
MAX_TERM_CHARS = 100
MIN_TERM_CHARS = 2
MAX_WINDOWS = 3
MAX_MESSAGES_PER_WINDOW = 5
MAX_MESSAGE_CHARS = 300
MAX_TOTAL_EVIDENCE_CHARS = 6000


@dataclass(frozen=True)
class RecallMessage:
    entry_id: str | None
    timestamp: datetime | None
    role: str
    text: str


@dataclass(frozen=True)
class Candidate:
    path: Path
    matching_messages: int
    matched_terms: int
    latest_match: datetime
    message_fingerprint: str


class CandidateNotFoundError(Exception):
    pass


class RecallReadError(session_common.SessionStorageError):
    """Disclosed read failures prevent verifying an empty recall."""


def normalize_terms(values: Iterable[str]) -> tuple[str, ...]:
    terms: list[str] = []
    seen: set[str] = set()
    for value in values:
        normalized = value.strip().casefold()
        if len(normalized) < MIN_TERM_CHARS or len(normalized) > MAX_TERM_CHARS:
            raise session_common.InvalidArgumentError("recall terms have invalid lengths")
        if normalized not in seen:
            seen.add(normalized)
            terms.append(normalized)
    if not terms or len(terms) > MAX_TERMS:
        raise session_common.InvalidArgumentError("recall requires a bounded number of terms")
    return tuple(terms)


def matching_terms(text: str, terms: tuple[str, ...]) -> set[str]:
    searchable = text.casefold()
    return {term for term in terms if term in searchable}


def active_entries(entries: list[dict[str, Any]], version: int) -> list[dict[str, Any]] | None:
    if version == 1:
        return entries

    by_id: dict[str, dict[str, Any]] = {}
    parent_by_id: dict[str, str | None] = {}
    leaf_id: str | None = None
    for entry in entries:
        entry_id = entry.get("id")
        if not isinstance(entry_id, str) or entry_id in by_id:
            return None
        parent_id = entry.get("parentId")
        if parent_id is not None and not isinstance(parent_id, str):
            return None
        by_id[entry_id] = entry
        parent_by_id[entry_id] = parent_id
        leaf_id = entry_id

    if leaf_id is None:
        return []
    path = [by_id[entry_id] for entry_id in session_common.ancestor_ids(leaf_id, parent_by_id)]
    # Unlike search, recall rejects a chain that stops at a missing parent or a cycle.
    if path[-1].get("parentId") is not None:
        return None
    path.reverse()
    return path


def recall_text(entry: dict[str, Any]) -> RecallMessage | None:
    if entry.get("type") != "message" or not isinstance(entry.get("message"), dict):
        return None
    message = entry["message"]
    role = message.get("role")
    if not isinstance(role, str) or role not in {"user", "assistant"}:
        return None
    text = session_common.text_content(message.get("content"))
    if not text:
        return None
    entry_id = entry.get("id")
    return RecallMessage(
        entry_id=entry_id if isinstance(entry_id, str) else None,
        timestamp=session_common.parse_timestamp(entry.get("timestamp")),
        role=role,
        text=text,
    )


def retain_recall_entry(entry: dict[str, Any]) -> dict[str, Any]:
    # Keep every node for branch validation, but not its unused payloads.
    retained = {
        key: entry[key]
        for key in ("type", "id", "parentId", "timestamp")
        if key in entry
    }
    message = entry.get("message")
    if entry.get("type") == "message" and isinstance(message, dict):
        role = message.get("role")
        retained["message"] = {"role": role}
        if role in ("user", "assistant"):
            retained["message"]["content"] = session_common.text_content(message.get("content"))
    return retained


def read_active_messages(
    path: Path,
    target_cwd: str,
    all_projects: bool,
    warnings: session_common.WarningCollector,
) -> tuple[list[RecallMessage], int] | None:
    entries: list[dict[str, Any]] = []

    def retain(_path: Path, _header: dict[str, Any], _version: int, records: Iterator[dict[str, Any]]) -> None:
        entries.extend(retain_recall_entry(entry) for entry in records)

    scan = session_common.scan_session(
        session_common.SessionFile(path, path), None if all_projects else target_cwd, warnings, retain,
    )
    if not scan.complete:
        return None
    branch = active_entries(entries, scan.version)
    if branch is None:
        warnings.add(path, "invalid_branch_structure")
        return None
    messages = [message for entry in branch if (message := recall_text(entry)) is not None]
    return messages, len(entries)


def permitted_files(
    root: Path, warnings: session_common.WarningCollector
) -> list[Path]:
    files = session_common.discover_session_files(
        root, on_outside=lambda path: warnings.add(path, "file_outside_session_root"),
    )
    return [file.target for file in files]


def candidate_sort_key(candidate: Candidate) -> tuple[int, int, datetime, str]:
    return (
        candidate.matched_terms,
        candidate.matching_messages,
        candidate.latest_match,
        str(candidate.path),
    )


def message_fingerprint(messages: Iterable[RecallMessage]) -> str:
    # surrogatepass encodes valid text exactly as UTF-8 and JSON's lone surrogates
    # distinctly instead of raising.
    digest = hashlib.sha256()
    for message in messages:
        encoded = json.dumps(
            [message.entry_id, session_common.format_timestamp(message.timestamp), message.role, message.text],
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode("utf-8", "surrogatepass")
        digest.update(len(encoded).to_bytes(8, "big"))
        digest.update(encoded)
    return digest.hexdigest()


def candidate_for_messages(
    path: Path,
    messages: list[RecallMessage],
    terms: tuple[str, ...],
    time_range: session_common.TimeRange,
    *,
    fingerprint: bool = True,
    eligible: list[RecallMessage] | None = None,
) -> Candidate | None:
    """Score a session, optionally collecting in-range messages for recall windows."""
    matched_terms: set[str] = set()
    matching_messages = 0
    latest_match = session_common.MIN_UTC_DATETIME
    for message in messages:
        timestamp = message.timestamp
        if not time_range.contains(timestamp):
            continue
        if eligible is not None:
            eligible.append(message)
        present = matching_terms(message.text, terms)
        if not present:
            continue
        matching_messages += 1
        matched_terms.update(present)
        if timestamp is not None and timestamp > latest_match:
            latest_match = timestamp
    if not matching_messages:
        return None
    return Candidate(
        path,
        matching_messages,
        len(matched_terms),
        latest_match,
        message_fingerprint(messages) if fingerprint else "",
    )


def scan_candidates(
    args: argparse.Namespace,
    terms: tuple[str, ...],
    time_range: session_common.TimeRange,
    *, fingerprints: bool = True,
) -> tuple[list[Candidate], dict[str, int], session_common.WarningCollector]:
    warnings = session_common.WarningCollector()
    paths = permitted_files(args.sessions_root, warnings)
    target_cwd = session_common.argument_path(args.cwd)
    file_exclusions = session_common.CurrentSessionExclusion(args.include_current)
    candidates: list[Candidate] = []
    files_selected = 0
    scanned_entries = 0

    for path in paths:
        if file_exclusions.excludes(str(path)) or not time_range.may_include_file(path):
            continue
        loaded = read_active_messages(path, target_cwd, args.all_projects, warnings)
        if loaded is None:
            continue
        messages, scanned = loaded
        files_selected += 1
        scanned_entries += scanned
        candidate = candidate_for_messages(
            path, messages, terms, time_range, fingerprint=fingerprints,
        )
        if candidate is not None:
            candidates.append(candidate)

    # Only disclosed, in-scope failures can invalidate an empty result. In
    # current-project searches, failures in unknown or foreign-project files stay private.
    if not candidates and warnings.count_of("unreadable_file"):
        raise RecallReadError("read failures prevent verifying an empty recall")

    candidates.sort(key=candidate_sort_key, reverse=True)
    summary = {
        "files_selected": files_selected,
        **file_exclusions.summary(),
        "entries_scanned": scanned_entries,
        "matched_sessions": len(candidates),
    }
    return candidates, summary, warnings


def matching_indices(messages: list[RecallMessage], terms: tuple[str, ...]) -> list[int]:
    return [
        index
        for index, message in enumerate(messages)
        if matching_terms(message.text, terms)
    ]


def window_ranges(
    message_count: int, hits: list[int], window_start: int = 0,
) -> tuple[list[tuple[int, int]], bool]:
    ranges: list[tuple[int, int]] = []
    for hit in hits:
        start = max(0, hit - 1)
        end = min(message_count, hit + 2)
        if ranges:
            previous_start, previous_end = ranges[-1]
            if hit < previous_end:
                # The matching message is already represented; do not create
                # an overlapping window just to add another neighbor.
                continue
            if start <= previous_end:
                merged_end = max(previous_end, end)
                if merged_end - previous_start <= MAX_MESSAGES_PER_WINDOW:
                    ranges[-1] = (previous_start, merged_end)
                    continue
                start = previous_end
        ranges.append((start, end))
    next_start = window_start + MAX_WINDOWS
    return ranges[window_start:next_start], len(ranges) > next_start


def window_messages(
    messages: list[RecallMessage], terms: tuple[str, ...], evidence_budget: int,
) -> tuple[list[dict[str, Any]], int]:
    """Return masked excerpts until the next one would exceed evidence_budget, and their total length."""
    items: list[dict[str, Any]] = []
    evidence_chars = 0
    for message in messages:
        evidence, text_truncated = session_masking.mask_and_shorten_with_metadata(
            message.text, limit=MAX_MESSAGE_CHARS, queries=terms
        )
        if evidence_chars + len(evidence) > evidence_budget:
            break
        evidence_chars += len(evidence)
        items.append({
            "role": message.role,
            "timestamp": session_common.format_timestamp(message.timestamp),
            "evidence": evidence,
            "text_truncated": text_truncated,
            "matches_term": bool(matching_terms(message.text, terms)),
        })
    return items, evidence_chars


def recall_windows(
    messages: list[RecallMessage], terms: tuple[str, ...], window_start: int = 0,
) -> tuple[list[dict[str, Any]], dict[str, Any], bool]:
    hits = matching_indices(messages, terms)
    ranges, has_more_windows = window_ranges(len(messages), hits, window_start)
    windows_truncated = has_more_windows
    windows: list[dict[str, Any]] = []
    evidence_chars = 0
    represented_hits = 0
    previous_end = 0

    for start, end in ranges:
        items, chars = window_messages(messages[start:end], terms, MAX_TOTAL_EVIDENCE_CHARS - evidence_chars)
        if items:
            omitted = start - previous_end
            if windows:
                windows[-1]["messages_omitted_after"] = omitted
            windows.append({"messages_omitted_before": omitted, "messages": items, "messages_omitted_after": 0})
            previous_end = start + len(items)
            evidence_chars += chars
            represented_hits += sum(item["matches_term"] for item in items)
        if len(items) < end - start:
            windows_truncated = True
            break
    if windows:
        windows[-1]["messages_omitted_after"] = len(messages) - previous_end

    return windows, {
        "matching_messages": len(hits),
        "matching_messages_represented": represented_hits,
        "windows_returned": len(windows),
        "messages_returned": sum(len(window["messages"]) for window in windows),
        "evidence_chars": evidence_chars,
        "evidence_truncated": windows_truncated or represented_hits < len(hits),
    }, has_more_windows


def add_scope_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--term", action="append", default=[], required=True,
                        help="case-insensitive literal recall term; repeat for alternatives (OR)")
    session_common.add_time_arguments(parser)
    session_common.add_storage_scope_arguments(parser)


def build_parser() -> argparse.ArgumentParser:
    parser = session_common.SessionArgumentParser(
        description="Find or recall bounded evidence from active branches of local Pi sessions."
    )
    subparsers = parser.add_subparsers(dest="mode", required=True)
    find = subparsers.add_parser("find", help="rank matching sessions without returning conversation evidence")
    add_scope_arguments(find)
    find.add_argument("--limit", type=int, default=DEFAULT_CANDIDATE_LIMIT,
                      help=f"maximum candidates to return (default: {DEFAULT_CANDIDATE_LIMIT})")

    recall = subparsers.add_parser("recall", help="return bounded windows from one ranked candidate")
    add_scope_arguments(recall)
    selection = recall.add_mutually_exclusive_group()
    selection.add_argument("--candidate-rank", type=int, default=1,
                           help="ranked candidate to recall (default: 1)")
    selection.add_argument("--continuation", metavar="TOKEN",
                           help="read the next matching windows from a previous recall; reuse its terms and scope")
    recall.add_argument("--include-evidence", action="store_true", required=True,
                        help="include masked conversation snippets; requires explicit user consent in agent workflows")
    return parser


def scope_view(args: argparse.Namespace, time_range: session_common.TimeRange) -> dict[str, Any]:
    return {
        "all_projects": args.all_projects,
        "days": args.days,
        **time_range.view(),
        "include_current": args.include_current,
        "branch_scope": "active",
    }


def find_output(args: argparse.Namespace, now: datetime | None = None) -> dict[str, Any]:
    terms = normalize_terms(args.term)
    if args.limit < 1 or args.limit > MAX_CANDIDATE_LIMIT:
        raise session_common.InvalidArgumentError("candidate limit is invalid")
    time_range = session_common.time_range_for_args(args, now)
    candidates, summary, warnings = scan_candidates(args, terms, time_range, fingerprints=False)
    returned = candidates[:args.limit]
    summary.update({
        "candidates_returned": len(returned),
        "candidate_limit": args.limit,
        "candidates_truncated": len(candidates) > len(returned),
    })
    return {
        "status": "ok",
        "mode": "find",
        "evidence_included": False,
        "scope": scope_view(args, time_range),
        "summary": summary,
        "candidates": [
            {
                "rank": rank,
                "matched_terms": candidate.matched_terms,
                "matching_messages": candidate.matching_messages,
            }
            for rank, candidate in enumerate(returned, 1)
        ],
        "results": [],
        "warnings": warnings.output(False),
    }


def candidate_digest(candidate: Candidate, scope: str) -> str:
    return session_continuation.continuation_candidate(scope, candidate.path, candidate.message_fingerprint)


def select_candidate(
    candidates: list[Candidate], candidate_rank: int, scope: str, expected_candidate: str | None,
) -> tuple[int, Candidate]:
    if expected_candidate is not None:
        selected = [
            (rank, candidate) for rank, candidate in enumerate(candidates, 1)
            if candidate_digest(candidate, scope) == expected_candidate
        ]
        if len(selected) != 1:
            raise CandidateNotFoundError
        return selected[0]
    if candidate_rank > len(candidates):
        raise CandidateNotFoundError
    return candidate_rank, candidates[candidate_rank - 1]


def reread_candidate(
    args: argparse.Namespace, candidate: Candidate, terms: tuple[str, ...],
    time_range: session_common.TimeRange, warnings: session_common.WarningCollector,
) -> list[RecallMessage]:
    """Read the selected session again and return its in-range messages, unless it changed since ranking."""
    loaded = read_active_messages(
        candidate.path, session_common.argument_path(args.cwd), args.all_projects, warnings,
    )
    if loaded is None:
        raise CandidateNotFoundError
    messages, _scanned = loaded
    eligible: list[RecallMessage] = []
    if candidate_for_messages(candidate.path, messages, terms, time_range, eligible=eligible) != candidate:
        raise CandidateNotFoundError
    return eligible


def recall_output(args: argparse.Namespace, now: datetime | None = None) -> dict[str, Any]:
    terms = normalize_terms(args.term)
    if args.candidate_rank < 1 or args.candidate_rank > MAX_CANDIDATE_LIMIT:
        raise session_common.InvalidArgumentError("candidate rank is invalid")
    page = Continuation.decode(args.continuation, MAX_WINDOWS) if args.continuation is not None else None
    reference_time = page.reference_time if page else session_common.as_utc(now or datetime.now(timezone.utc))
    window_start = page.offset if page else 0
    time_range = session_common.time_range_for_args(args, reference_time)
    scope = session_continuation.continuation_scope(args, terms, reference_time, time_range)
    if page and scope != page.scope:
        raise session_common.InvalidArgumentError("continuation scope changed")

    candidates, scan_summary, warnings = scan_candidates(args, terms, time_range)
    selected_rank, candidate = select_candidate(
        candidates, args.candidate_rank, scope, page.candidate if page else None,
    )
    messages = reread_candidate(args, candidate, terms, time_range, warnings)
    windows, evidence_summary, has_more = recall_windows(messages, terms, window_start)
    if not windows:
        raise CandidateNotFoundError
    next_page = Continuation(
        reference_time, scope, candidate_digest(candidate, scope), window_start + MAX_WINDOWS,
    ) if has_more else None
    return {
        "status": "ok",
        "mode": "recall",
        "evidence_included": True,
        "next_continuation": next_page.encode() if next_page else None,
        "scope": scope_view(args, time_range),
        "summary": {
            **scan_summary,
            "selected_candidate_rank": selected_rank,
            **evidence_summary,
        },
        "results": windows,
        "warnings": warnings.output(False),
    }


def main(argv: Iterable[str] | None = None) -> int:
    try:
        args = build_parser().parse_args(argv)
        output = find_output(args) if args.mode == "find" else recall_output(args)
    except session_common.InvalidArgumentError:
        return session_common.emit_invalid_argument()
    except CandidateNotFoundError:
        return session_common.emit_error("CANDIDATE_NOT_FOUND", "The selected candidate is unavailable.")
    except RecallReadError:
        return session_common.emit_error(
            "SESSION_STORAGE_UNAVAILABLE",
            "One or more in-scope session files could not be read, so the requested history could not be verified.",
        )
    except (session_common.SessionStorageError, OSError):
        return session_common.emit_storage_unavailable()
    except Exception:
        return session_common.emit_internal_error()
    session_common.emit_json(output)
    return 0


if __name__ == "__main__":
    sys.exit(main())
