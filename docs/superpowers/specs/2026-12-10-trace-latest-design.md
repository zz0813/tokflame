# Real Session Usage: `tokflame trace --latest` / `--list`

Status: approved 2026-12-10.

## Why

`tokflame trace FILE` simulates a prefix cache on a transcript. Real agent logs already record what
the provider billed per request (`cache_read_input_tokens`, `cached_input_tokens`, ...), so the
actual hit rate and cost are known exactly. Finding the log file by hand is the main friction:
`--latest` picks the newest session of the current project, `--list` shows the recent ones. One
command, no path, real numbers: that is what makes people run it after a long session.

## Log structure (read on 2026-12-10; keys and types only)

**Claude Code** — `~/.claude/projects/<project-key>/<session-uuid>.jsonl`, where `<project-key>` is
the absolute cwd with every non-alphanumeric character replaced by `-` (`E:\Repo\tokflame` →
`E--Repo-tokflame`, `.claude\worktrees` → `-claude-worktrees`). One JSON object per line; many
record types (`user`, `assistant`, `system`, `attachment`, `api-request`, ...). Usage lives only in
`type == "assistant"` records:

```json
{"type": "assistant", "cwd": "str", "sessionId": "str", "timestamp": "2026-12-10T01:02:03.456Z",
 "isSidechain": false,
 "message": {"id": "msg_...", "model": "claude-...",
   "usage": {"input_tokens": 2, "cache_creation_input_tokens": 43638,
             "cache_read_input_tokens": 43708, "output_tokens": 390, "...": "..."}}}
```

One API response is split into several `assistant` records (one per content block) that repeat the
same `message.id` and identical `usage`: **dedupe by `message.id`** (observed: 330 records, 126
unique ids). `input_tokens` excludes cache reads and writes. Subagent transcripts live next to
the session file in `<session-uuid>/subagents/agent-*.jsonl` (same record shape); their usage
belongs to the session and is added to its totals (dedupe by `message.id` across all files).

**Codex** — `~/.codex/sessions/YYYY/MM/DD/rollout-<timestamp>-<uuid>.jsonl`. Records are
`{"timestamp", "type", "payload"}`. First record `type == "session_meta"` has `payload.cwd`.
Usage: `type == "event_msg"`, `payload.type == "token_count"`, `payload.info` (may be null) with
`total_token_usage` / `last_token_usage`:
`{"input_tokens", "cached_input_tokens", "cache_write_input_tokens", "output_tokens",
"reasoning_output_tokens", "total_tokens"}`. `token_count` events repeat without a new request, so
use the **last** `total_token_usage` for totals and count requests as the number of distinct
`total_token_usage` values. `input_tokens` **includes** `cached_input_tokens`.

## Design

New module `src/tokflame/sessions.py` (imports only `tokflame.models` for `ModelProfile`):

- `SessionUsage` dataclass: `agent` (`claude-code` | `codex`), `path`, `session_id`, `cwd`,
  `model` (last seen, may be ""), `started`, `ended` (ISO strings, may be ""), `requests`,
  `input_tokens` (uncached), `cache_read_tokens`, `cache_write_tokens`, `output_tokens`;
  `subagent_files` (count of subagent transcripts merged);
  properties `prompt_tokens` (= input + read + write) and `cache_hit_pct` (read / prompt × 100,
  0.0 when no prompt tokens); `cost_usd(profile)`; `to_dict()`.
- `parse_claude_session(path) -> SessionUsage` / `parse_codex_session(path) -> SessionUsage`:
  tolerate bad lines and missing keys; Codex uncached input = `input - cached`.
- `claude_project_key(cwd: str) -> str`.
- `find_sessions(cwd, *, home, agent="auto", limit) -> list[Path]` newest first by mtime:
  Claude: `home/.claude/projects/<key>/*.jsonl`; Codex: `home/.codex/sessions/**/rollout-*.jsonl`
  whose `session_meta.payload.cwd` matches `cwd` (case-insensitive on Windows, normalized).
  `agent` filters `claude-code` / `codex`.
- Cost: `input × uncached + read × cached + write × uncached × 1.25 + output × output` (USD per
  1M from `ModelProfile`). `shortcut:` 1.25 is the 5-minute cache-write multiplier; 1-hour writes
  cost 2×, which the logs distinguish only for Claude.

CLI: `tokflame trace --latest [--agent auto|claude-code|codex] [--format text|json]` analyzes the
newest session for the current directory: prints the measured block (requests, tokens, real cache
hit %, cost with the `--model` profile). `tokflame trace --list [-n 10]` prints a table of the
newest N sessions (time, agent, requests, prompt tokens, hit %, cost). No log found → exit 2 with
a message naming the directories searched. Run from a subdirectory, the lookup walks up the parent
directories until a session is found. A log with no usage records falls back to the existing
simulation. Without `--model`, each session is priced by its recorded model id via
`tokenizer.resolve_pricing_profile` (exact id or alias; else family guess or vendor default with a
`pricing:` warning). Claude 1-hour cache writes (`cache_creation.ephemeral_1h_input_tokens`) are
billed at 2x input, 5-minute writes at 1.25x. Prices are from the vendors' pricing pages on
2026-12-10. The existing simulation (`trace FILE`) is unchanged.

## Privacy

Only numeric usage fields, ids, timestamps, model names and cwd are read into memory; message
content is never stored, printed, or sent anywhere.

## Testing

Synthetic fixtures written to a temp `home`: Claude log with duplicated `message.id`, bad line,
non-assistant records, sidechain; Codex log with repeated `token_count`, `info: null`. Checks:
dedupe, totals, hit %, cost, project-key mapping, `find_sessions` ordering and cwd filter, CLI
`--latest` / `--list` json, "no logs" message.
