"""Read message, tool-call, and tool-result events, and skill identities, from session entries."""

from __future__ import annotations

import functools
import json
import posixpath
import re
from dataclasses import dataclass
from typing import Any, Callable

import session_common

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


# Every kind that _call_event produces.
CALL_KINDS = ("tool_call", "skill_file_read")


def _call_event(
    entry_event: EntryEvent, tool_name: str, arguments: Any, read_skill: str | None, *, include_arguments: bool,
) -> Event:
    arguments_text = (
        json.dumps(arguments, ensure_ascii=False, sort_keys=True, default=str) if include_arguments else ""
    )
    return _tool_event(entry_event, "skill_file_read" if read_skill else "tool_call", tool_name, arguments_text, read_skill)


def _result_event(
    entry_event: EntryEvent, tool_name: str, text: str, read_skill: str | None, *, is_error: bool,
) -> Event:
    return _tool_event(
        entry_event, "tool_error" if is_error else "tool_result", tool_name, text, read_skill, is_error=is_error,
    )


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
            events.append(_result_event(entry_event, name, error_text, read_skill, is_error=status == "error"))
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
        events.append(_result_event(
            entry_event, tool_name, session_common.text_content(message.get("content")), read_skill,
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
