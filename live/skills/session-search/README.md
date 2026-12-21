# Session Search

`session-search` is an [Agent Skill](https://agentskills.io/) for factual analysis across multiple local [Pi](https://github.com/earendil-works/pi) session files. Its aggregate helper can count matching entries, identify repeated tool errors, and distinguish direct skill invocations from reads of a skill's `SKILL.md`. Its recall helper can rank related prior sessions and return bounded conversation windows from one candidate.

Read [`SKILL.md`](SKILL.md) for the executable agent workflow. Use Pi's built-in `/resume` command instead when you want to open or continue a session interactively.

## In action

A real Pi run recalls a retry diagnosis from three hand-authored synthetic sessions: find path-free candidates, approve disclosure of bounded snippets, then explain the recorded decision and its limits. No personal session history is used.

![Session-search showing candidate metadata, requesting evidence-disclosure approval, and explaining a prior retry decision](https://raw.githubusercontent.com/MDGChamomile/pi-agent-kit/4d061492b34caa5ead7fc7b32d144b0b1052e9f5/docs/assets/session-search-demo.gif)

The GIF replays actual terminal output with typing and waits accelerated; model responses and helper results are not scripted. The demonstration uses `pi-ask-user` for the consent prompt and an isolated session directory. It shows the recall workflow, not a search-quality or latency benchmark.

The demo GIF is kept in the repository history, outside this installable directory. The README uses an online image URL so it also works when copied on its own; viewing the demo requires network access.

## Safety model

- Reads session JSONL files without changing them or building an index.
- Searches only sessions whose recorded working directory exactly matches the current directory by default.
- Excludes the active session by default when `PI_SESSION_FILE` is set.
- Returns a path-free aggregate summary or path-free recall candidate list by default.
- Searches only the active branch for recall; aggregate search scans every recorded branch.
- Returns bounded, best-effort-masked evidence only with `--include-evidence`.
- Excludes thinking, tool calls, tool results, and unrelated session bookends from recall evidence.
- Uses only the Python standard library and makes no network requests.

Session data is inherently sensitive. In an agent workflow, local tool output becomes context for the active model and may therefore reach a remote model provider. A cross-session request authorizes only the default aggregate or path-free candidate metadata. Aggregate evidence requires explicit approval to send masked snippets, local paths, session identifiers, and warning paths. Recall evidence requires explicit approval to send masked conversation snippets and associated timestamps. Masking cannot recognize every credential or personal detail.

## Requirements

- Pi session JSONL files in the default or a configured session directory
- Python 3.10 or later

The parser supports Pi session versions 1 through 3. It treats a missing version as legacy v1 with a warning and skips newer, unsupported versions visibly instead of guessing at their structure.

## Installation

From the repository root, copy this directory into one of Pi's skill locations, for example:

```bash
mkdir -p ~/.pi/agent/skills
cp -R live/skills/session-search ~/.pi/agent/skills/
```

Restart Pi after installing it, or use `/reload`. Pi will expose the skill as `/skill:session-search` when skill commands are enabled.

## Script usage

The agent normally runs the helper scripts for you. You can also invoke them directly:

```bash
python3 ~/.pi/agent/skills/session-search/scripts/session_search.py --help
python3 ~/.pi/agent/skills/session-search/scripts/session_recall.py --help
python3 ~/.pi/agent/skills/session-search/scripts/session_recall.py find --help
python3 ~/.pi/agent/skills/session-search/scripts/session_recall.py recall --help
```

Run these examples from the project directory whose sessions you want to search, using the installed script's absolute path. Do not change into the skill directory to run it: the default project filter uses your current working directory, not the script's location. Use `--cwd /path/to/project` to select another project explicitly. On Windows, run the scripts with `py` or `python` instead of `python3`, depending on how Python 3 is installed.

```bash
# Count matching events in sessions for the current project (safe default)
python3 ~/.pi/agent/skills/session-search/scripts/session_search.py --query timeout

# Include representative evidence after explicit disclosure approval
python3 ~/.pi/agent/skills/session-search/scripts/session_search.py --days 7 --error --tool bash --include-evidence

# Compare direct invocations with SKILL.md reads across all projects
python3 ~/.pi/agent/skills/session-search/scripts/session_search.py --all-projects --skill deep-plan
```

Repeated `--query` values use AND logic. Repeated `--role`, `--tool`, and `--skill` values are alternatives within each aggregate filter.

Use `--option=value` for dash-prefixed strings, for example `--query=-inf`,
`--term=-nan`, or `--cwd=-infinity`. This applies to filters and path options;
quoting a separate value does not change argument parsing. `--days` accepts
only finite, non-negative numbers, including when supplied with `=`.
Spell options in full: abbreviations such as `--include-ev` are rejected
with `INVALID_ARGUMENT`.

A failure is reported as one path-free JSON error with exit code 2:
`INVALID_ARGUMENT` for a rejected option, `SESSION_STORAGE_UNAVAILABLE` when
session storage could not be read, and, for recall, `CANDIDATE_NOT_FOUND` when
the selected candidate is unavailable. `INTERNAL_ERROR` reports an unexpected
failure in the helper itself; it says nothing about the session history.

### Time ranges

Aggregate, batch, `find`, and `recall` accept optional `--since` (inclusive) and
`--until` (exclusive) boundaries. Use `YYYY-MM-DDTHH:MM:SS[.ffffff]Z` or replace
`Z` with an explicit `±HH:MM` offset. Fractional seconds may have 1–6 digits;
dates alone, timezone-free inputs, and greater precision are rejected rather
than guessed or rounded. Values are normalized to UTC. One boundary may be
omitted; if both are supplied, the start must precede the end.

```bash
python3 ~/.pi/agent/skills/session-search/scripts/session_search.py \
  --since 2026-08-01T00:00:00Z --until 2026-09-01T00:00:00Z --query timeout
```

Do not combine either boundary with `--days`. Invalid time options fail with
path-free `INVALID_ARGUMENT` before session discovery. `--days` sets only a
lower bound, so future records are included. `scope.since` and `scope.until`
report the actual UTC boundaries (or null), including the computed lower bound
for `--days`; `scope.days` reports the `--days` value. With any time bound,
missing or invalid record timestamps are excluded; without time options they
are included. Record timestamps without a timezone are read as UTC; the strict
syntax applies only to CLI boundaries.

Filtering uses entry timestamps, not session headers. With a lower bound
(`--since` or `--days`), a file last modified more than one day before that
bound is skipped without being opened: sessions are append-only, so it cannot
hold an entry in range. A file restored or copied with a preserved older
modification time is therefore missed; update its modification time or search
without a lower bound. Aggregate `summary.files_skipped_by_mtime` counts these
files across all projects, and skipped files produce no warnings. Full
branch ancestry and earlier skill-identity/tool-call relationships are retained
before filtering. Recall neighbors come only from time-eligible messages.
Reuse the same time options for find and recall. Fixed boundaries stabilize the
time range, not session contents or candidate ranks between separate invocations.

### Session directory

The primary directory is selected in this order (empty environment values are ignored):

1. `--sessions-root PATH`;
2. `PI_CODING_AGENT_SESSION_DIR`;
3. `PI_CODING_AGENT_DIR` with `/sessions` appended;
4. `~/.pi/agent/sessions`.

These rules apply to aggregate, `find`, and `recall`. `--sessions-root` replaces that directory; it does not require the default directory to exist. If Pi uses `--session-dir` or the `sessionDir` setting in `settings.json`, pass that location as `--sessions-root`: the helper does not read Pi settings or recover Pi's CLI arguments, and does not infer search scope from `PI_SESSION_FILE`. Environment paths expand `~` and `~/` to your home (`~\` also works on Windows); `~other` remains a literal relative directory, as in Pi.

```bash
python3 ~/.pi/agent/skills/session-search/scripts/session_search.py \
  --sessions-root /path/to/session-store
```

File symlink aliases are deduplicated by resolved file path before counting. File symlinks are considered only when their targets resolve inside the session directory. `--all-projects` selects all projects within that directory, not other storage locations. Reads use the canonical target found during discovery and accept only regular files. A FIFO cannot stall the scan. Aggregate evidence and warnings show the path found during discovery, including a symlink alias when one was used. Separate copies (including files with the same session ID) and hard links remain separate files. Nested directory symlinks are not followed; a directory symlink explicitly supplied as the root is supported. A missing or non-directory root and directory traversal failures return a path-free `SESSION_STORAGE_UNAVAILABLE` error (exit code 2), rather than a partial summary. Empty directories are valid. Individual unreadable session files retain the existing warning behavior.

## Batch summaries

For several independent counts over the same scope, use repeated `--batch-filter`
JSON objects rather than launching a full scan for every condition:

```bash
python3 ~/.pi/agent/skills/session-search/scripts/session_search.py \
  --all-projects \
  --batch-filter '{"skill":["deep-plan"]}' \
  --batch-filter '{"tool":["bash"],"error":true}' \
  --batch-filter '{"query":["timeout"],"role":["assistant","toolresult"]}'
```

A batch accepts 1–8 filter objects. Allowed keys are `query`, `role`, `tool`,
`skill` (arrays of strings), and `error` (boolean). Omitted keys are unfiltered;
`{}` counts all eligible events. Query values use AND logic; values in each
role/tool/skill array are alternatives, exactly as in a single search. Filters
are independent, so the same event may contribute to several summaries. Empty
arrays do not restrict matching; empty strings retain the single-search meaning.
Each object is limited to 4,096 characters, each array to 32 values, and each
value to 256 characters. Unknown or duplicate keys and invalid types fail before
session storage is accessed.

Scope options (`--cwd` or `--all-projects`, `--days` or `--since`/`--until`, the session
directory, and current session inclusion) apply to the whole batch. Every selected body is read and
parsed once; filters are then evaluated separately. Batch output has `mode:
"batch"`, shared scan counts in `summary`, and a `batches` array in input order.
Each item has a one-based `filter_index` and a `summary` with the same counters
as the corresponding single search. Shared scope and warnings appear once at the
top level; supplied filter text and paths are not echoed. There is no persistent
index or cache, and filter comparison work still grows with the number of filters.

Batches are summary-only: `results` stays empty and `evidence_included` is false.
Do not combine batch filters with `--include-evidence` or the individual
`--query`, `--role`, `--tool`, `--skill`, or `--error` flags. `--limit` has no
effect on summary output. For evidence, obtain the normal disclosure approval
and run a bounded single-filter search. Batch summaries keep the same
evidence-consent boundary and aggregate branch semantics as a single search.

## Prior-session recall

Recall uses a separate CLI with its own candidate and evidence contract. Start with a path-free candidate search:

```bash
python3 ~/.pi/agent/skills/session-search/scripts/session_recall.py find \
  --term authentication --term cache
```

Each `--term` is a case-insensitive literal alternative (OR), not part of one exact phrase. Leading and trailing whitespace is trimmed; internal spaces, tabs, and newlines are preserved and must match the message literally. Supply one to eight distinct terms of 2–100 characters, counted after trimming and Unicode case folding (`ß` counts as two). Candidate ranking first favors the number of distinct terms found, then matching message count and recency. The output contains ranks and match counts but no session ID, path, cwd, query text, or conversation snippet.

After explicit evidence approval, recall one candidate by rank using the same terms and scope:

```bash
python3 ~/.pi/agent/skills/session-search/scripts/session_recall.py recall \
  --term authentication --term cache --candidate-rank 1 --include-evidence
```

Recall re-runs the deterministic candidate ranking rather than selecting a candidate by a user-provided path or session ID. It validates discovered files against the selected session roots, applies the same cwd and current-session defaults as aggregate search, and reads only the selected candidate again for evidence. If the selected candidate changes during that second read, recall returns `CANDIDATE_NOT_FOUND` rather than mixing stale rank metadata with new evidence. A rank can still refer to a different candidate when files change between separate find and recall invocations, so run `find` again when the session store may have changed.

For v2 and v3 sessions, recall follows the parent chain from the last recorded entry and searches user and assistant text on that active branch. For v1 it uses the linear entry sequence. Compaction entries and `retainedTail` are not emitted as messages, so they do not duplicate original branch messages. Invalid or cyclic branch structures are skipped with path-free warning counts. Non-string message roles are ignored for matching and evidence without discarding their branch links. UTF-8 body failures produce a path-free warning once the header confirms the selected project; files with an unknown or different project remain undisclosed in the default scope. If no candidate can be returned and a read failure was disclosed within the selected scope, `find` and `recall` return `SESSION_STORAGE_UNAVAILABLE` (exit code 2), not a successful empty result. If candidates remain, results retain path-free read-failure warnings and may be incomplete. Explain reported read failures as an inability to verify the history, not as no prior discussion. Successful empty results also do not prove historical absence: failures whose project cannot be determined remain undisclosed by design.

A recall window contains a matching message and at most one neighboring text message on each side. Overlapping windows are merged up to five messages. Output is capped at three windows, 300 characters per message, and 6,000 evidence characters overall. Omitted-message counts make gaps visible. Each returned message has a `text_truncated` boolean indicating whether its masked, whitespace-normalized text was shortened for the excerpt; masking alone does not set this flag. The summary's `evidence_truncated` still reports omitted windows or unrepresented matching messages, not shortening within a returned message. Thinking blocks, tool calls, tool results, compaction summaries, and unrelated first or last messages are excluded. First or last messages can still appear when they are naturally adjacent to a match.

### Interpret recalled experience

Recalled conclusions are historical claims, not current project facts, reusable rules, or authorization for a new action. Because recall excludes tool results, a past assistant's claim that tests passed is not direct inspection of the test output. A message marked `text_truncated` may omit the outcome even on the final page. When a conclusion is missing, terms from the approved evidence can support a fresh find-then-recall within the same project, time, exclusions, and disclosure scope; changed terms cannot use an existing continuation token.

### Read more matching windows

Recall returns `next_continuation` when more matching windows remain, or `null` when there are no further windows. If the first page does not answer the question, pass that opaque token to another recall using the same terms and scope:

```bash
python3 ~/.pi/agent/skills/session-search/scripts/session_recall.py recall \
  --term authentication --term cache --continuation '<next_continuation>' --include-evidence
```

Do not combine `--continuation` with `--candidate-rank`. Initial recall still selects the current rank; continuation stays with the same active-branch conversation even if another session takes that rank. A changed, removed, or moved candidate returns `CANDIDATE_NOT_FOUND`, rather than silently switching sessions. Re-run `find` and start a new ranked recall if needed. Scope or term changes and malformed tokens return `INVALID_ARGUMENT`. With `--days`, the original time cutoff is retained across pages. Absolute boundaries must also be reused: changing a boundary is rejected before scanning, while equivalent timezone offsets are accepted.

Each page keeps the same three-window, five-message-per-window, 300-character-per-message, and total evidence limits and masking. The summary counts describe that page; `matching_messages` still counts all eligible matches. `evidence_truncated` can remain true on the final page because other matches were returned on earlier pages. Use `next_continuation`, not that flag, to determine whether another page exists. Continuation exposes later matching windows, not the full text of shortened messages or arbitrary non-matching conversation tails.

Tokens do not contain plaintext paths, session IDs, search terms, or conversation text. They are stateless locators, not authorization or encryption: every invocation rediscovers files inside the supplied scope and rechecks the conversation fingerprint. No index, cache, or token file is written; continuation still rescans eligible sessions. Read another page only when needed to answer the question, and stop once the evidence is sufficient; do not automatically collect the entire conversation.

`find` never requires evidence consent because it returns only path-free candidate metadata. Every `recall` page requires `--include-evidence`; in an agent workflow this flag may be used only within the user's explicit approval to send masked snippets and timestamps to the active model provider. A continuation token does not expand that approval.

## Aggregate output and evidence

The command emits one JSON object:

| Field | Safe default | With `--include-evidence` |
| --- | --- | --- |
| `scope` | Path-free project selection and time range | Also includes the exact cwd |
| `summary` | Scan and match counts grouped by role, tool, and skill | Also reports evidence truncation |
| `results` | Empty | Bounded representative evidence, newest first |
| `warnings` | Deduplicated counts by kind | Up to 100 file-path details |

In `summary`, `evidence_omitted` is true when the safe default withheld evidence for matching events; `evidence_truncated` is true when `--include-evidence` returned fewer results than matched because of `--limit`.

In `summary`, `tool_errors` counts matching error events per tool; `tool_error_sessions` counts session files with at least one such event per tool, using the same filters and case-insensitive tool names. Repeated failures of one tool in one file count once in `tool_error_sessions`. Files with identical session IDs still count separately; branches, copies, and retries are not deduplicated into inferred bugs or tasks. `matched_sessions` remains the overall matching-file count, not a per-tool distribution.

Role, tool, and skill keys in `summary` are identifiers only: letters, digits, `_`, `-`, and inner `.`, plus inner spaces for skills, up to 64 characters for roles and skills and 128 for tools after case folding. Any other recorded name, such as one containing a path, is counted under `unknown`, together with a name that is literally `unknown`. Filters still compare the recorded name. This keeps paths and free text out of the default output; it cannot recognize a sensitive value that looks like an identifier.

### Evidence snippets

For the aggregate CLI, with `--include-evidence`, each snippet stays within 300 characters, including omission markers. The full evidence text is masked before whitespace is collapsed and a window is selected. Common quoted credentials (including spaces, escaped quotes, and JSON nested in a JSON string) and complete Authorization and Cookie/Set-Cookie header values are masked. An Authorization value is masked up to the quote that closes a quoted argument, or otherwise to the end of its line and any deeper-indented continuation, so text later on the same line can be hidden too; an unquoted `auth: <scheme> <credential>` value or assignment is masked as a whole. This remains best-effort, not a guarantee that all sensitive data is removed. Tool-call evidence instead masks decoded argument strings and secret-named fields before JSON escaping, while search matching retains the original arguments. For long text, the window centers on the earliest remaining query occurrence (case-insensitive, with query whitespace collapsed too), regardless of query order. Distant AND terms need not all appear in that single window; matching still uses the full original searchable event. If no query remains visible—for example, it was masked or matched only tool metadata—or no query was supplied, the snippet uses the masked text's beginning. Hidden values are never restored. Results remain newest first.

Assistant failures are counted by `--error` even when their content is empty. Their `errorMessage` text is searchable alongside any partial response and is subject to the same opt-in evidence and masking rules.

### Warnings and partial reads

Without `--all-projects`, warnings cover only files whose header confirms the selected cwd. Only an absolute recorded cwd can confirm a project; an empty, relative, `~`, drive-less Windows, or otherwise unusable cwd never matches, because it would resolve against the searcher's location rather than the session's. As in recall, files with an unreadable header, an unconfirmed cwd, or a different project are skipped without a warning count or path; use `--all-projects` to include their warnings, for example when checking for damaged session files.

Malformed JSON rows, including Python integer-conversion and nesting-depth limit failures, are skipped with `invalid_json_line`; an unparseable header is skipped under the scope policy above. These stored-data failures do not become `INVALID_ARGUMENT`. Recall still validates the surviving branch. Escaped lone surrogates remain searchable and are emitted as JSON `\uXXXX` escapes, while ordinary Unicode stays readable. Actual UTF-8 decoding failures are reported as `unreadable_file`.

If an individual file fails during reading, aggregate search keeps the events already read, counts that matching file once, and reports `unreadable_file`. These are partial counts, not a complete-file result. Evidence from that file has `on_latest_leaf: null` (unknown), rather than a claim about the latest branch. Files that finish reading retain boolean branch membership for valid IDs. In v2/v3, non-string or missing entry IDs produce `invalid_entry_id`; their events remain searchable, but their branch membership is also `null`. Legacy v1 remains linear and does not require entry IDs.

### Skill invocations and file reads

A direct skill invocation is counted only for a user message matching Pi's complete skill envelope; this means the recorded message matches Pi's invocation envelope, not that provenance can be distinguished from identical XML pasted manually. Direct calls are reported separately from `SKILL.md` read attempts, successes, and errors.

Reads of `SKILL.md` are recognized at any installation location, not only below a directory named `skills`. Relative read paths use the session's recorded cwd; both slash styles are recognized. The containing directory supplies the fallback name.

When a prior complete user skill envelope records a name and location in the read's ancestry (v2/v3), that name is used for the read, even if it differs from the directory name. Sibling branches do not share identity observations. Legacy v1 uses prior envelopes in linear file order; missing parent history in v2/v3 supplies no identity. Identity observations before a time filter still apply to later matching reads; tool results retain the identity assigned to their original call.

Results use the nearest matching call on their parent chain in v2/v3, or the latest matching call in linear v1 records. Reused IDs on sibling branches stay separate, and a non-skill call with the same ID shadows an earlier skill read.

The helper never opens today's skill files to infer historical names. It does not resolve historical symlinks, renamed paths, `~` home aliases, or retroactively rename earlier reads. Without a prior recorded envelope, a declared frontmatter name that differs from the directory cannot be inferred; the fallback name is a path-based read classification, not proof that Pi loaded a valid skill. A bare `SKILL.md` without a recorded cwd or known envelope cannot be named. Reading instructions, quoting partial XML, or mentioning a skill is not evidence that the skill was invoked.

### Nested tool calls (Pi 0.99+)

Aggregate search also reads `nestedCalls` on tool results, such as calls made by
codemode. Each recorded inner call contributes one attempt; `ok` and `error`
statuses contribute a success or error result, while `unfinished` contributes
only an attempt. Skill reads use the same recorded-path and ancestry rules as
direct calls. Duplicate inner IDs within one result are counted once. The
calling tool remains a separate event, not another copy of the inner call.

Pi bounds these records and does not store inner results. Missing arguments
cannot identify a skill read, and omitted calls cannot be recovered. Records
with `complete: false` produce an `incomplete_nested_calls` warning, so their
counts must not be treated as complete. Inner error text follows the same
opt-in evidence and masking rules. Recall still excludes tool results.

## Known limitations

- Searches are case-insensitive literal matches, not regular expressions or semantic search.
- Counts and candidate ranks describe recorded messages and entries, not inferred tasks or outcomes.
- Aggregate search still scans recorded branches and only marks evidence from the inferred latest branch. Recall restricts matching and evidence to the active branch.
- Aggregate opens each selected session body once, including for a batch of independent summary filters. Separate CLI invocations still repeat the scan. Recall find must read a selected body to determine its active branch; recall then reads the chosen candidate again to build evidence. There is no persistent index.
- Recall candidate ranks can change if session files change between find and initial recall invocations. Continuation preserves only the already recalled candidate, not the find ranking.
- Secret masking is deliberately best-effort and is not a data-loss-prevention guarantee.

## Tests

From this directory:

```bash
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests -v
```

The suite includes hand-authored troubleshooting histories for revised hypotheses,
claimed verification, distant outcomes, and shortened messages. These check helper
output, not model judgment. See the [behavior evaluation guide](references/behavior-evals.md)
for the shared fixtures, expected interpretation and consent boundaries, and
separately authorized baseline comparisons. No live model evaluation is implied
by an offline pass.

## License

[MIT](LICENSE). Keep the bundled license notice when copying or redistributing this skill.
