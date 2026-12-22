# Session Search

`session-search` is an [Agent Skill](https://agentskills.io/) for factual analysis across multiple local [Pi](https://github.com/earendil-works/pi) session files. Its aggregate helper can count matching entries, identify repeated tool errors, and distinguish direct skill invocations from reads of a skill's `SKILL.md`. Its recall helper can rank related prior sessions and return bounded conversation windows from one candidate.

Read [`SKILL.md`](SKILL.md) for the executable agent workflow. Use Pi's built-in `/resume` command instead when you want to open or continue a session interactively.

## In action

A real Pi run recalls a retry diagnosis from three hand-authored synthetic sessions: find path-free candidates, approve disclosure of bounded snippets, then explain the recorded decision and its limits.

![Session-search showing candidate metadata, requesting evidence-disclosure approval, and explaining a prior retry decision](https://raw.githubusercontent.com/MDGChamomile/pi-agent-kit/4d061492b34caa5ead7fc7b32d144b0b1052e9f5/docs/assets/session-search-demo.gif)

The GIF replays actual terminal output with typing and waits accelerated; model responses and helper results are not scripted. It uses `pi-ask-user` for the consent prompt, an isolated session directory, and no personal session history. It shows the workflow, not search quality or latency. The image loads from the repository history, so viewing it requires network access.

## Safety model

- Reads session JSONL files without changing them, and writes no index, cache, or token file.
- Uses only the Python standard library and makes no network requests.
- Searches only sessions whose recorded working directory exactly matches the current directory by default.
- Excludes the active session by default when `PI_SESSION_FILE` is set.
- Returns a path-free aggregate summary or path-free candidate list by default.
- Returns bounded, masked evidence only with `--include-evidence`.
- Aggregate search scans every recorded branch. Recall uses only the active branch and leaves out thinking, tool calls, and tool results.

### Evidence consent

Session data is inherently sensitive. In an agent workflow, local tool output becomes context for the active model and may therefore reach a remote model provider.

| Request | What it may send to the model |
| --- | --- |
| Aggregate summary, batch, or `find` | Counts and path-free candidate metadata; no evidence approval needed |
| Aggregate search with `--include-evidence` | Masked snippets, local paths, session identifiers, and warning paths; requires explicit approval |
| `recall`, including every later page | Masked conversation snippets and their timestamps; requires explicit approval |

Masking is best-effort. It cannot recognize every credential or personal detail and is not a data-loss-prevention guarantee.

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

The agent normally runs the helper scripts for you. To run them yourself, start from the project directory whose sessions you want to search and use the installed script's path. The default project filter uses your current working directory, not the script's location; `--cwd /path/to/project` selects another project.

```bash
# Count matching events in sessions for the current project (safe default)
python3 ~/.pi/agent/skills/session-search/scripts/session_search.py --query timeout

# Include representative evidence after explicit disclosure approval
python3 ~/.pi/agent/skills/session-search/scripts/session_search.py --days 7 --error --tool bash --include-evidence

# Compare direct invocations with SKILL.md reads across all projects
python3 ~/.pi/agent/skills/session-search/scripts/session_search.py --all-projects --skill deep-plan
```

`session_search.py --help`, `session_recall.py find --help`, and `session_recall.py recall --help` list every option. On Windows, run the scripts with `py` or `python`, depending on how Python 3 is installed.

- Repeated `--query` values must all match (AND). Repeated `--role`, `--tool`, and `--skill` values are alternatives within each filter.
- Spell options in full: abbreviations such as `--include-ev` are rejected.
- Use `--option=value` for a filter or path that starts with a dash, such as `--query=-inf`, `--term=-nan`, or `--cwd=-infinity`. Quoting a separate value does not change argument parsing.
- `--days` accepts only finite, non-negative numbers.

### Errors

A failure is one path-free JSON error with exit code 2:

| Code | Meaning |
| --- | --- |
| `INVALID_ARGUMENT` | An option, filter, time boundary, or continuation token was rejected |
| `SESSION_STORAGE_UNAVAILABLE` | Session storage could not be read, so the history was not verified |
| `CANDIDATE_NOT_FOUND` | The selected recall candidate is unavailable or has changed |
| `INTERNAL_ERROR` | The helper itself failed; this says nothing about the session history |

### Time ranges

Aggregate, batch, `find`, and `recall` accept `--since` (inclusive) and `--until` (exclusive), or `--days` for a lower bound relative to now.

```bash
python3 ~/.pi/agent/skills/session-search/scripts/session_search.py \
  --since 2026-08-01T00:00:00Z --until 2026-09-01T00:00:00Z --query timeout
```

Boundary syntax:

- Use `YYYY-MM-DDTHH:MM:SS[.ffffff]Z`, or replace `Z` with an explicit `±HH:MM` offset. Values are normalized to UTC.
- Fractional seconds may have 1–6 digits. Dates alone, timezone-free inputs, and greater precision are rejected rather than guessed or rounded.
- Either boundary may be omitted. If both are given, the start must precede the end. Neither can be combined with `--days`.
- Invalid time options fail before session discovery.

What is included:

- Filtering uses entry timestamps, not session headers. Record timestamps without a timezone are read as UTC.
- With any time bound, records with a missing or invalid timestamp are excluded; without one they are included.
- `--days` sets no upper bound, so future records are included.
- Branch ancestry, skill identities, and tool-call links from before the range are still used. Recall neighbors come only from messages in the range.
- With a lower bound, a file last modified more than one day before it is skipped without being opened: sessions are append-only, so it cannot hold an entry in range. A file restored with an older modification time is therefore missed; update its modification time or search without a lower bound. Aggregate `summary.files_skipped_by_mtime` counts these files across all projects, and they produce no warnings.

`scope.since` and `scope.until` report the actual UTC boundaries (or null), including the lower bound computed for `--days`; `scope.days` reports the `--days` value. Reuse the same time options for find and recall. Fixed boundaries stabilize the time range, not session contents or candidate ranks.

### Session directory

The directory is selected in this order; empty environment values are ignored:

1. `--sessions-root PATH`;
2. `PI_CODING_AGENT_SESSION_DIR`;
3. `PI_CODING_AGENT_DIR` with `/sessions` appended;
4. `~/.pi/agent/sessions`.

If Pi uses `--session-dir` or the `sessionDir` setting in `settings.json`, pass that location as `--sessions-root`: the helper does not read Pi settings or recover Pi's CLI arguments, and does not infer search scope from `PI_SESSION_FILE`. Environment paths expand `~` and `~/` to your home (`~\` also works on Windows); `~other` remains a literal relative directory, as in Pi.

`--all-projects` selects all projects within that directory, not other storage locations.

- **Links:** file symlinks are followed only when their targets resolve inside the directory, and aliases of one file count once. Nested directory symlinks are not followed, but the root itself may be a directory symlink. Aggregate evidence and warnings show the path found during discovery, including an alias; reads use the target it resolved to at that time.
- **Copies:** separate copies, including files with the same session ID, and hard links remain separate files.
- **File types:** only regular files are read, so a FIFO cannot stall the scan.
- **Failures:** a missing or non-directory root, or a directory traversal failure, returns `SESSION_STORAGE_UNAVAILABLE` rather than a partial summary. An empty directory is valid. For individual files, see [warnings and partial reads](#warnings-and-partial-reads).

## Batch summaries

For several independent counts over the same scope, repeat `--batch-filter` rather than launching a full scan for every condition:

```bash
python3 ~/.pi/agent/skills/session-search/scripts/session_search.py \
  --all-projects \
  --batch-filter '{"skill":["deep-plan"]}' \
  --batch-filter '{"tool":["bash"],"error":true}' \
  --batch-filter '{"query":["timeout"],"role":["assistant","toolresult"]}'
```

Filters:

- A batch accepts 1–8 JSON objects of up to 4,096 characters each.
- Allowed keys are `query`, `role`, `tool`, `skill` (arrays of up to 32 strings, each up to 256 characters), and `error` (boolean). They combine exactly as in a single search.
- Omitted keys and empty arrays do not restrict matching, so `{}` counts all eligible events. Empty strings keep their single-search meaning.
- Unknown or duplicate keys and invalid types fail before session storage is accessed.
- Filters are independent, so one event may contribute to several summaries.

Scope, time, and current-session options apply to the whole batch. Each selected file is read and parsed once; comparison work still grows with the number of filters.

Output has `mode: "batch"`, shared scan counts in `summary`, and a `batches` array in input order. Each item has a one-based `filter_index` and a `summary` with the same counters as the corresponding single search. Scope and warnings appear once at the top level; filter text and paths are not echoed.

Batches are summary-only: `results` stays empty, `evidence_included` is false, and `--limit` has no effect. They cannot be combined with `--include-evidence`, `--query`, `--role`, `--tool`, `--skill`, or `--error`. For evidence, run a single-filter search after approval.

## Prior-session recall

Start with a path-free candidate search:

```bash
python3 ~/.pi/agent/skills/session-search/scripts/session_recall.py find \
  --term authentication --term cache
```

- Each `--term` is a case-insensitive literal alternative (OR), not part of one exact phrase. Leading and trailing whitespace is trimmed; internal whitespace must match the message literally.
- Supply one to eight distinct terms of 2–100 characters, counted after trimming and Unicode case folding (`ß` counts as two).
- Candidates are ranked by the number of distinct terms found, then matching message count, then recency.
- The output contains ranks and match counts but no session ID, path, cwd, query text, or conversation snippet.

After explicit evidence approval, recall one candidate by rank using the same terms and scope:

```bash
python3 ~/.pi/agent/skills/session-search/scripts/session_recall.py recall \
  --term authentication --term cache --candidate-rank 1 --include-evidence
```

**Candidate selection.** Recall applies the same scope rules as `find`, repeats its ranking, and reads only the selected candidate again for evidence. If that candidate changes during the second read, recall returns `CANDIDATE_NOT_FOUND`. A rank can refer to a different candidate when files change between separate invocations, so run `find` again when the session store may have changed.

**Active branch.** For v2 and v3 sessions, recall follows the parent chain from the last recorded entry; for v1 it uses the linear entry sequence. It searches user and assistant text only. Compaction summaries and `retainedTail` are not emitted, so they do not duplicate the original messages. Messages with a non-string role are ignored, but their branch links are kept. Invalid or cyclic branch structures are skipped with path-free warning counts.

**Windows.** A window contains a matching message and at most one neighboring text message on each side. Overlapping windows are merged up to five messages. A page is capped at three windows, 300 characters per message, and 6,000 evidence characters overall.

- Omitted-message counts make gaps visible.
- `text_truncated` marks a message whose masked, whitespace-normalized text was shortened. Masking alone does not set it.
- `evidence_truncated` in the summary reports omitted windows or unrepresented matching messages, not shortening within a returned message.

**Read failures.** If no candidate can be returned and a read failure was disclosed in the selected scope, `find` and `recall` return `SESSION_STORAGE_UNAVAILABLE`, not a successful empty result. If candidates remain, results keep path-free read-failure warnings and may be incomplete. Explain a reported read failure as an inability to verify the history, not as no prior discussion. A successful empty result does not prove historical absence either, because failures whose project cannot be determined stay undisclosed in the default scope.

### Interpret recalled experience

Recalled conclusions are historical claims, not current project facts, reusable rules, or authorization for a new action. Because recall excludes tool results, a past assistant's claim that tests passed is not direct inspection of the test output. A message marked `text_truncated` may omit the outcome even on the final page. When a conclusion is missing, terms from the approved evidence can support a fresh find-then-recall within the same project, time, exclusions, and disclosure scope; changed terms cannot use an existing continuation token.

### Read more matching windows

Recall returns `next_continuation` when more matching windows remain, or `null` when there are none. If the page does not answer the question, pass that opaque token to another recall with the same terms and scope:

```bash
python3 ~/.pi/agent/skills/session-search/scripts/session_recall.py recall \
  --term authentication --term cache --continuation '<next_continuation>' --include-evidence
```

- **Same candidate:** continuation stays with the same active-branch conversation even if another session takes its rank, so it cannot be combined with `--candidate-rank`. A changed, removed, or moved candidate returns `CANDIDATE_NOT_FOUND`; start again with `find`.
- **Same scope:** changed terms, scope, or time boundaries and malformed tokens return `INVALID_ARGUMENT`. Equivalent timezone offsets are accepted. With `--days`, the original cutoff is kept across pages.
- **Per-page counts:** every page keeps the same limits and masking. The summary describes that page, but `matching_messages` counts all eligible matches. `evidence_truncated` can stay true on the final page, so use `next_continuation` to tell whether another page exists.
- **Reach:** continuation exposes later matching windows, not the full text of shortened messages or arbitrary non-matching conversation tails.
- **Token contents:** tokens hold no plaintext paths, session IDs, search terms, or conversation text. They are stateless locators, not authorization or encryption: every invocation rescans the eligible sessions in the supplied scope and rechecks the conversation fingerprint. A token does not expand the user's evidence approval.

Read another page only when needed, and stop once the evidence is sufficient; do not automatically collect the entire conversation.

## Aggregate output and evidence

The command emits one JSON object:

| Field | Safe default | With `--include-evidence` |
| --- | --- | --- |
| `scope` | Path-free project selection and time range | Also includes the exact cwd |
| `summary` | Scan and match counts grouped by role, tool, and skill | Also reports evidence truncation |
| `results` | Empty | Bounded representative evidence, newest first |
| `warnings` | Deduplicated counts by kind | Up to 100 file-path details |

In `summary`:

- `evidence_omitted` is true when the safe default withheld evidence for matching events. `evidence_truncated` is true when `--limit` left out matching results.
- `matched_sessions` is the overall matching-file count, not a per-tool distribution.
- `tool_errors` counts matching error events per tool. `tool_error_sessions` counts the session files with at least one such event, so repeated failures of one tool in one file count once.
- Tool names are case-insensitive. Files with identical session IDs count separately; branches, copies, and retries are not deduplicated into inferred bugs or tasks.
- Role, tool, and skill keys are identifiers only: letters, digits, `_`, `-`, and inner `.`, plus inner spaces for skills, up to 64 characters for roles and skills and 128 for tools after case folding. Any other recorded name, such as one containing a path or an `sk-` or `pk-` key or a GitHub token, is counted under `unknown`, together with a name that is literally `unknown`. Filters still compare the recorded name. This keeps paths and free text out of the default output; it cannot recognize every sensitive value that looks like an identifier, or a skill name made of ordinary words.

`--error` also counts assistant failures with empty content. Their `errorMessage` text is searchable alongside any partial response, under the same evidence and masking rules.

### Evidence snippets

Each aggregate snippet stays within 300 characters, including omission markers. The full text is masked before whitespace is collapsed and a window is selected, and hidden values are never restored.

Masking covers:

- common quoted credentials, including spaces, escaped quotes, and JSON nested in a JSON string;
- complete Authorization and Cookie/Set-Cookie header values. An Authorization value is masked up to the quote that closes a quoted argument, or otherwise to the end of its line and any deeper-indented or shell line continuation, so text later on the same line can be hidden too;
- an Authorization name and its `<scheme> <credential>` value as two quoted arguments or a pair, as in `headers.set(...)`;
- an unquoted `auth: <scheme> <credential>` value or assignment, as a whole, including a quoted credential or a parameter list;
- a secret-named field inside or right below another one, such as `password:` under `auth:`. Its label can be hidden as well;
- the value after a secret-named command option, as in `--password <value>`, and the password of `-u <user>:<password>`;
- GitHub tokens and `sk-`/`pk-` keys without a label;
- the value recorded beside a secret name, as in `{"name": "Password", "value": "..."}`. In text, `value` must directly follow the name;
- in tool-call evidence, decoded argument strings, secret-named fields, and `[name, value]` pairs in header lists, before JSON escaping.

Role, tool, and skill names in results are masked and shortened the same way. Local paths and session identifiers are shown as recorded.

Matching always uses the full original text and arguments. For long text, the window centers on the earliest query occurrence that is still visible, regardless of query order; matching there ignores case and collapses query whitespace. Distant AND terms need not all appear in it. If no query is visible, for example because it was masked or matched only tool metadata, or none was supplied, the snippet starts at the beginning of the masked text.

### Warnings and partial reads

Without `--all-projects`, warnings cover only files whose header confirms the selected cwd, for recall as well. Files with an unreadable header, an unconfirmed cwd, or a different project are skipped without a warning count or path. Only an absolute recorded cwd can confirm a project; an empty, relative, `~`, drive-less Windows, or otherwise unusable cwd never matches, because it would resolve against the searcher's location rather than the session's. Use `--all-projects` to include their warnings, for example when checking for damaged session files.

These warnings affect how to read the results:

| Warning | Meaning |
| --- | --- |
| `invalid_json_line` | A malformed row was skipped, including Python integer-conversion and nesting-depth failures. Recall still validates the surviving branch. |
| `unreadable_file` | A file failed during reading, for example in UTF-8 decoding. Aggregate search keeps the events already read and counts the matching file once, so the counts are partial; recall skips the file. |
| `invalid_entry_id` | A v2/v3 entry has a missing or non-string ID. Its events remain searchable. |
| `incomplete_nested_calls` | Pi recorded only part of the [nested calls](#nested-tool-calls-pi-099). |

Other kinds name an unusable header, version, row, or branch, or a recall file outside the session directory. Stored-data failures do not become `INVALID_ARGUMENT`.

Aggregate evidence reports `on_latest_leaf`, whether the entry is on the latest branch. It is `null` (unknown) for entries with an invalid ID and for all evidence from a file that failed during reading. Legacy v1 is linear and does not require entry IDs.

Escaped lone surrogates remain searchable and are emitted as JSON `\uXXXX` escapes, while ordinary Unicode stays readable.

### Skill invocations and file reads

Direct calls are reported separately from `SKILL.md` read attempts, successes, and errors. Reading instructions, quoting partial XML, or mentioning a skill is not evidence that the skill was invoked.

**Direct invocations.** Only a user message matching Pi's complete skill envelope counts. Identical XML pasted manually cannot be told apart.

**File reads.** Reads of `SKILL.md` are recognized at any installation location, not only below a directory named `skills`, with either slash style. Relative paths use the session's recorded cwd. The name comes from:

1. a complete user skill envelope recorded earlier with that location, even if its name differs from the directory. In v2/v3 it must be in the read's ancestry, so sibling branches do not share names and missing parent history supplies none; v1 uses linear file order. Envelopes from before a time filter still apply;
2. otherwise the containing directory. This is a path-based classification, not proof that Pi loaded a valid skill.

A bare `SKILL.md` without a recorded cwd or known envelope cannot be named. The helper never opens today's skill files to infer historical names, and does not resolve historical symlinks, renamed paths, or `~` home aliases, or rename earlier reads.

**Results.** A result takes the name of the nearest matching call on its parent chain in v2/v3, or the latest matching call in v1. Reused IDs on sibling branches stay separate, and a non-skill call with the same ID shadows an earlier skill read.

### Nested tool calls (Pi 0.99+)

Aggregate search also reads `nestedCalls` on tool results, such as calls made by codemode.

- Each recorded inner call contributes one attempt. `ok` and `error` statuses add a success or error result; `unfinished` adds only an attempt.
- Skill reads use the same rules as direct calls. Duplicate inner IDs within one result are counted once, and the calling tool remains a separate event.
- Pi bounds these records and does not store inner results. Missing arguments cannot identify a skill read, and omitted calls cannot be recovered. Records with `complete: false` produce an `incomplete_nested_calls` warning, so their counts must not be treated as complete.
- Inner error text follows the same evidence and masking rules.

## Known limitations

- Searches are case-insensitive literal matches, not regular expressions or semantic search.
- Counts and candidate ranks describe recorded messages and entries, not inferred tasks or outcomes.
- There is no persistent index, so every invocation repeats the scan. `find` reads each selected body to determine its active branch, and `recall` then reads the chosen candidate again.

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
