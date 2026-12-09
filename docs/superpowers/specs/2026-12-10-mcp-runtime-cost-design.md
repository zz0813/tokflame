# MCP Runtime Cost: `TF007` + `tokflame mcp-ps`

Status: approved 2026-12-10.

## Why

Every agent session (Claude Code, Codex, Gemini CLI, OpenCode, ...) spawns its own copy of each
stdio MCP server. A real machine with 23 open sessions carried 124 MCP instances, 440 processes and
~10 GB of working set. tokflame already measures what MCP servers cost in *context tokens*; this
adds what they cost at *runtime*, so one report answers "is this server worth keeping resident?".

## Goals

1. **`TF007` (static, runs in `scan` / `check` / CI):** flag stdio MCP server definitions whose
   per-session duplication is avoidable or expensive.
2. **`tokflame mcp-ps` (local only):** measure running MCP processes per agent session and group
   them per server: instances, sessions, processes, total and average memory.

## Non-goals

- No automatic config rewriting or process management (report only).
- `scan` keeps reading only the workspace; it does not read `~/.claude.json` or other user-level
  configs, so CI results stay machine-independent. User-level servers show up in `mcp-ps`.
- `mcp-ps` is not part of the CI gate and not exposed as an MCP tool (keeps the schema budget).

## Anti-goals

- Adding a mandatory dependency (`psutil`) or any network access.
- `TF007` failing existing CI gates: it is `INFO` only.

## Approaches

| Approach | Trade-off | Decision |
| :--- | :--- | :--- |
| `subprocess` to `ps` (POSIX) / PowerShell CIM (Windows) | Zero deps, ~1 s on Windows, parsing text/JSON | **Chosen** |
| `psutil` optional extra | Accurate, but a new dependency and still needs host/MCP classification | Rejected (invariant) |
| `ctypes` Win32 + `/proc` | Zero deps but several times the code per platform | Rejected |

## Design

### `TF007` — Per-Session MCP Process Duplication (`INFO`)

`scanner._dissect_mcp_server` emits a `RuleTargetText(category="mcp_server_config")` per configured
server with `meta = {server_name, command, args, transport}`. Only stdio servers (a `command`, no
`url`/`type: http|sse`) are checked. One finding per server, first matching reason wins:

1. **Shared backend:** an arg contains `--cdp-endpoint`, `http://localhost`, `http://127.0.0.1`,
   or a DB URL scheme (`postgres://`, `postgresql://`, `mysql://`, `mongodb://`, `redis://`). Every
   session runs a client process for the same backend; one shared HTTP/SSE instance would do.
2. **Launcher chain:** command is `npx`/`npx.cmd`/`uvx`/`pnpm dlx`/`bunx`, so each session also
   pays for the launcher process tree on top of the server.

Plus one workspace-level finding when the workspace defines `>= 5` stdio servers ("each agent
session spawns N processes"). Location: config path `::server`. `wasted_tokens = 0`.

### `tokflame mcp-ps`

New module `src/tokflame/procs.py` (pure parsing/grouping, process listing isolated in one function):

- `ProcessInfo(pid, ppid, name, cmdline, rss_bytes)` dataclass.
- `list_processes() -> list[ProcessInfo]`: Windows runs PowerShell
  `Get-CimInstance Win32_Process | Select ... | ConvertTo-Json -Compress`; POSIX runs
  `ps -axo pid=,ppid=,rss=,comm=,args=`. Errors raise `RuntimeError` with a clear message.
- `parse_ps_output(text)` / `parse_cim_json(text)`: pure parsers.
- Host detection: process name (case-insensitive, `.exe` stripped) in
  `{claude, codex, gemini, opencode, opencode-cli, cursor, copilot, windsurf, agy}`, or a `node` process whose args
  contain one of those CLI entry names. Hosts nested under another host are still hosts (subagents).
- MCP candidates: each direct non-host child of a host, plus its whole descendant tree.
  Excluded as tool shells: children whose name is a shell (`bash`, `sh`, `zsh`, `pwsh`,
  `powershell`) or the Windows console host (`conhost`) or whose cmdline contains `chcp` or `shell-snapshots`.
- `server_label(cmdline, name)`: `npx [-y] <pkg>` / `uvx <pkg>` → package;
  `cmd /c <path>\x.cmd` → `x`; `python [-m] <mod|script.py>` / `uv run <script.py>` → module or
  script name; otherwise the executable stem.
- `group_mcp_processes(procs) -> McpUsageReport`: per label: instances, distinct host sessions,
  process count, total RSS, average RSS; plus totals and host-session count.

CLI: `tokflame mcp-ps [--format text|json] [--top N]`. Text output is a table sorted by total
memory, then totals, then a hint line for servers with `instances >= 2`
("run once as a shared HTTP server or enable it only in the projects that need it").
Exit 0; exit 2 with a message when the process list cannot be read.

### Testing

- `procs.py`: fixture process tables (Windows CIM JSON and `ps` text) covering host detection,
  shell exclusion, descendant summing, label extraction, grouping.
- `TF007`: workspace fixtures for shared-backend, launcher and count cases; HTTP servers ignored.
- CLI: `mcp-ps --format json` with `list_processes` patched.

## Left to the builder

Exact table formatting, label edge cases beyond those listed, and the `--top` default (20).
