# MCP Schema Leaderboard: `tokflame probe` + CI-measured leaderboard

Status: approved 2026-12-10.

## Why

"How many context tokens does this MCP server cost me?" has no public answer today. A leaderboard
of popular servers, measured reproducibly with pinned versions, is something people link to and
cite, and every row is a reason to run `tokflame` on their own config. It also gives server
maintainers a number to improve.

## Goals

1. `tokflame probe -- <cmd...>`: start one stdio MCP server, read `tools/list`, report schema
   tokens, tool count, the heaviest tools, and the schema findings (TF001 size, TF004
   unbounded output, TF006 hidden Unicode / tool poisoning). Text or JSON.
2. `scripts/leaderboard/servers.json`: popular MCP packages with **pinned** versions.
3. `.github/workflows/leaderboard.yml`: measures them on an isolated GitHub-hosted runner and opens
   a PR with `docs/leaderboard.md` + `docs/leaderboard.json`.

## Non-goals / safety

- Third-party MCP packages are **never run on a maintainer's machine**. `run.py` refuses to run
  unless `GITHUB_ACTIONS=true` or `--allow-local` is passed (used only with tokflame's own server).
- The measuring job has `contents: read` and no secrets; a separate job with write permission only
  downloads the result artifact and opens the PR, so measured code never sees a write token.
- Only `initialize` + `tools/list` are sent; no tool is ever called.
- No ranking by "quality": the table is a measurement of schema size and findings, nothing more.

## Design

### `src/tokflame/probe.py`

- `ProbeResult` dataclass: `name`, `command: list[str]`, `ok`, `error`, `tool_count`,
  `schema_tokens`, `tools: list[tuple[str, int]]` (name, tokens; heaviest first), `diagnostics:
  list[Diagnostic]` (rules TF001, TF004, TF006 only), `model`; `to_dict()`.
- `probe_server(cmd, *, name=None, model_name=DEFAULT_MODEL, timeout_sec=30.0, env=None,
  cwd=None) -> ProbeResult`:
  - Streams the handshake instead of `subprocess.run(input=...)` (which waits for exit; servers
    that ignore stdin EOF would time out): `Popen`, send `initialize`, wait for id 1, send
    `notifications/initialized`, then `tools/list`, following `nextCursor` (max 50 pages); a reader
    thread feeds stdout lines to a queue so the overall deadline works on Windows; stderr drained
    by another thread, last 2 KB kept for the error message; the process (tree) is always
    terminated at the end. `cmd[0]` resolved with `shutil.which` (Windows `npx.cmd`).
  - Scoring reuses the scanner: `analyze_workspace_files` on a synthetic `.mcp.json` with
    `probed_mcp_tools={name: tools}`, so tokens and rules are identical to `tokflame scan
    --probe-mcp`. Workspace-level rules (TF007 etc.) are dropped.
- `render_probe_text(result) -> str`.

CLI: `tokflame probe [--name N] [--timeout SEC] [--model M] [--format text|json] -- <cmd...>`.
Exit 0 when `tools/list` was read, 2 when the probe failed (message on stderr / in JSON).

### Leaderboard

`scripts/leaderboard/servers.json`:
`{"servers": [{"name", "package", "version", "ecosystem": "npm"|"pypi", "command": [...],
"env": {}, "notes": ""}]}`. `run.py` rejects an entry whose command does not contain the pinned
spec (`<package>@<version>` for npm, `<package>==<version>` for pypi).

`scripts/leaderboard/run.py` (stdlib + installed tokflame): probes every entry, writes
`docs/leaderboard.json` (results + tokflame version + date + runner OS + Python) and
`docs/leaderboard.md` via a pure `render_markdown(data) -> str`: ranked table (server, version,
tools, schema tokens, tokens/tool, TF004/TF006 counts, status), then Methodology, Reproduce, and
Corrections & opt-out sections.

Workflow: `workflow_dispatch` + weekly schedule. Job `measure` (ubuntu-latest, `contents: read`,
setup-python, setup-node, setup-uv, `pip install .`, `python scripts/leaderboard/run.py`, upload
artifact). Job `publish` (`contents: write`, `pull-requests: write`, needs measure): download the
artifact, commit on branch `leaderboard/update-<run id>`, `gh pr create`. Not run locally; verified
only by YAML parse and by running `run.py --allow-local` against tokflame's own server.

## Testing

- `probe_server` against `python -m tokflame mcp` (4 tools, tokens > 0, ok).
- Fake stdio servers (temp scripts): one that never exits on EOF (must finish within the timeout),
  one that paginates with `nextCursor`, one that exits immediately (ok False, error set);
  a missing executable.
- `run.py`: pin validation, refusal without CI/`--allow-local`, `render_markdown` on fixture data
  (ranking order, failed rows last, sections present).
- CLI `probe --format json -- python -m tokflame mcp`.
