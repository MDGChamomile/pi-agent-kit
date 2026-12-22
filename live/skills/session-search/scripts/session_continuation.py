"""Stateless recall page tokens: a time, a scope digest, a candidate digest, and a window offset."""

from __future__ import annotations

import argparse
import base64
import binascii
import hashlib
import json
import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

import session_common

TOKEN_VERSION = 1
MAX_TOKEN_CHARS = 512
MAX_OFFSET = 2**31
DIGEST_RE = re.compile(r"[0-9a-f]{64}")


def continuation_digest(value: Any) -> str:
    encoded = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode(
        "utf-8", "surrogatepass",
    )
    return hashlib.sha256(encoded).hexdigest()


def continuation_scope(
    args: argparse.Namespace, terms: tuple[str, ...], reference_time: datetime,
    time_range: session_common.TimeRange,
) -> str:
    return continuation_digest({
        **time_range.view(),
        "root": session_common.argument_path(args.sessions_root),
        "cwd": None if args.all_projects else session_common.argument_path(args.cwd),
        "all_projects": args.all_projects,
        "include_current": args.include_current,
        "excluded_current": session_common.CurrentSessionExclusion(args.include_current).current,
        "days": args.days,
        "terms": sorted(terms),
        "reference_time": reference_time.isoformat(),
    })


def continuation_candidate(scope: str, path: Path, message_fingerprint: str) -> str:
    # A one-way digest, not an encoded path or a globally reusable message hash.
    return continuation_digest([scope, str(path), message_fingerprint])


def _is_digest(value: Any) -> bool:
    return isinstance(value, str) and DIGEST_RE.fullmatch(value) is not None


@dataclass(frozen=True)
class Continuation:
    reference_time: datetime
    scope: str
    candidate: str
    offset: int

    def encode(self) -> str:
        cursor = [TOKEN_VERSION, self.reference_time.isoformat(), self.scope, self.candidate, self.offset]
        return base64.urlsafe_b64encode(json.dumps(cursor, separators=(",", ":")).encode("utf-8")).decode("ascii")

    @classmethod
    def decode(cls, token: str, page_size: int) -> "Continuation":
        """Accept only a token that encode could have written for a later page."""
        try:
            if len(token) > MAX_TOKEN_CHARS:
                raise ValueError
            version, timestamp, scope, candidate, offset = cls._cursor(token)
            reference_time = session_common.parse_timestamp(timestamp)
            if type(version) is not int or version != TOKEN_VERSION:
                raise ValueError
            if reference_time is None or timestamp != reference_time.isoformat():
                raise ValueError
            if not _is_digest(scope) or not _is_digest(candidate):
                raise ValueError
            if type(offset) is not int or not 0 < offset <= MAX_OFFSET or offset % page_size:
                raise ValueError
        except (ValueError, TypeError, UnicodeError, binascii.Error, RecursionError) as error:
            raise session_common.InvalidArgumentError("continuation is invalid") from error
        return cls(reference_time, scope, candidate, offset)

    @staticmethod
    def _cursor(token: str) -> list[Any]:
        value = json.loads(base64.b64decode(token.encode("ascii"), altchars=b"-_", validate=True))
        if not isinstance(value, list) or len(value) != 5:
            raise ValueError
        return value
