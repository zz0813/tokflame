# MCP Runtime Cost Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add `TF007` (per-session MCP process duplication, INFO) and a local `tokflame mcp-ps` command that groups running MCP processes per server with memory totals.

**Architecture:** `procs.py` is a new pure module (process listing isolated in `list_processes`, everything else pure functions over `ProcessInfo` lists). `TF007` reuses the scanner → `RuleTargetText` → `run_diagnostics` path with a new `mcp_server_config` category. CLI adds an `mcp-ps` subcommand; text rendering lives in `render.py`.

**Tech Stack:** Python 3.11+, stdlib only (`subprocess`, `json`, `dataclasses`, `shlex`), `unittest`.

**Spec:** `docs/superpowers/specs/2026-12-10-mcp-runtime-cost-design.md`

## Global Constraints

- `[project].dependencies = []`; no network access; no external CDN links.
- `src/tokflame/` strictly typed: `from __future__ import annotations`, passes `mypy --strict`.
- `TF007` severity is `INFO` only; `wasted_tokens = 0`.
- `mcp-ps` is not exposed as an MCP tool and not part of `check`.
- Tests run with `python -m unittest discover -s tests -v`.

## Review Focus

1. Windows `ConvertTo-Json` returns a single object (not an array) when there is one process → `parse_cim_json` must accept both (test in Task 1).
2. Processes whose `CommandLine` is null (access denied) → treated as empty string, never crash (test in Task 1).
3. `pwsh` missing on Windows → fall back to `powershell.exe`; both missing → `RuntimeError` → CLI exit 2 (test in Task 3).
4. No agent host running / hosts without MCP children → text output says so, JSON has empty `servers` (test in Task 3).
5. HTTP/SSE servers (`url` or `type: http|sse`) in `.mcp.json` must never get `TF007` (test in Task 2).

---

### Task 1: `procs.py` — process table parsing and grouping (dispatched to agy)

**Files:**
- Create: `src/tokflame/procs.py`
- Test: `tests/test_procs.py`

**Interfaces:**
- Produces:
  - `@dataclass(frozen=True, slots=True) class ProcessInfo: pid: int; ppid: int; name: str; cmdline: str; rss_bytes: int`
  - `@dataclass(frozen=True, slots=True) class ServerUsage: label: str; instances: int; sessions: int; processes: int; total_rss_bytes: int` with property `avg_rss_bytes -> int` and `to_dict() -> dict[str, Any]`
  - `@dataclass(slots=True) class McpUsageReport: servers: list[ServerUsage]; host_sessions: int; platform: str` with properties `total_instances`, `total_processes`, `total_rss_bytes` and `to_dict()`
  - `parse_cim_json(text: str) -> list[ProcessInfo]` (keys `ProcessId, ParentProcessId, Name, CommandLine, WorkingSetSize`)
  - `parse_ps_output(text: str) -> list[ProcessInfo]` (lines from `ps -axo pid=,ppid=,rss=,comm=,args=`; rss in KiB)
  - `is_host(proc: ProcessInfo) -> bool`
  - `server_label(cmdline: str, name: str) -> str`
  - `group_mcp_processes(procs: list[ProcessInfo], *, platform: str = "") -> McpUsageReport`
  - `list_processes() -> list[ProcessInfo]` (raises `RuntimeError` on failure)

Rules (verbatim from spec): host names `{claude, codex, gemini, opencode, cursor, copilot, windsurf}` (case-insensitive, `.exe` stripped) or a `node` process whose args contain one of them as a path component/entry; shells excluded by name `{bash, sh, zsh, pwsh, powershell}` (after `.exe` strip) or cmdline containing `chcp` / `shell-snapshots`; each direct non-host child of a host is one instance; its whole non-host descendant tree is summed. Labels: `npx [-y] <pkg>` / `uvx <pkg>` / `pnpm dlx <pkg>` / `bunx <pkg>` → `<pkg>`; `cmd /c <path>\x.cmd` → `x`; `python [-m] <mod|script.py>` / `uv run <script.py>` (with `--directory X`) → module or script name; otherwise the executable stem. Servers sorted by `total_rss_bytes` desc, then label.

- [ ] **Step 1: Write failing tests** `tests/test_procs.py` with fixtures:
  - `test_parse_cim_json_accepts_array_single_object_and_null_cmdline`: array of 2 → 2 items; single object → 1 item; `CommandLine: null` → `cmdline == ""`.
  - `test_parse_ps_output_reads_rss_kib_and_args_with_spaces`: `"  10     1  2048 node node /x/server.js --flag a b"` → `pid=10, ppid=1, rss_bytes=2048*1024, cmdline="node /x/server.js --flag a b"`.
  - `test_server_label_variants`: `npx.cmd -y @jshookmcp/jshook@0.3.4` → `@jshookmcp/jshook@0.3.4`; `cmd.exe /d /c C:\x\stealth-mcp.cmd` → `stealth-mcp`; `uv.exe --directory E:\j run jadx_mcp_server.py` → `jadx_mcp_server.py`; `python -m mcp_server_git` → `mcp_server_git`; `C:\bin\frida-mcp.exe` → `frida-mcp`.
  - `test_group_counts_instances_sessions_and_excludes_shells`: two `claude.exe` hosts (pid 100, 200), each with a `cmd.exe /d /c …\stealth-mcp.cmd` child that has a `node.exe` grandchild (rss 100 MiB and 50 MiB per host), plus one `pwsh.exe` child (excluded) → one `ServerUsage(label="stealth-mcp", instances=2, sessions=2, processes=4)`, `total_rss_bytes` = sum, `host_sessions == 2`.
  - `test_group_ignores_processes_not_under_a_host`: lone `node` MCP with no host parent → `servers == []`.
- [ ] **Step 2: Run** `python -m unittest tests.test_procs -v` → FAIL (module missing).
- [ ] **Step 3: Implement** `src/tokflame/procs.py` per Interfaces. `list_processes`: Windows → `pwsh` (fallback `powershell.exe`) `-NoProfile -NonInteractive -Command "Get-CimInstance Win32_Process | Select-Object ProcessId,ParentProcessId,Name,CommandLine,WorkingSetSize | ConvertTo-Json -Compress"`, timeout 30 s; POSIX → `ps -axo pid=,ppid=,rss=,comm=,args=`.
- [ ] **Step 4: Run** `python -m unittest tests.test_procs -v` → PASS.
- [ ] **Step 5: Commit** `feat: add procs module for MCP process grouping`.

### Task 2: `TF007` — Per-Session MCP Process Duplication

**Files:**
- Modify: `src/tokflame/scanner.py` (`_dissect_mcp_server`)
- Modify: `src/tokflame/diagnostics.py` (`run_diagnostics`)
- Test: `tests/test_scanner_and_diagnostics.py`

**Interfaces:**
- Produces: `RuleTargetText(category="mcp_server_config", location=f"{config_path}::{server_name}", text=json.dumps(server_def), tokens=0, meta={"server_name": str, "command": str, "args": list[str], "transport": "stdio"|"http"})`, emitted for every config entry (even unprobed ones), not for snapshot-only servers.

- [ ] **Step 1: Write failing tests:**
  - `test_tf007_flags_shared_backend_and_launcher_but_not_http`: `.mcp.json` with `browser` (`npx`, args `["-y","@playwright/mcp","--cdp-endpoint","http://127.0.0.1:9222"]`), `fs` (`npx`, `["-y","@modelcontextprotocol/server-filesystem","."]`), `remote` (`{"type":"http","url":"http://x/mcp"}`) → TF007 locations `.mcp.json::browser` (message contains `shared`) and `.mcp.json::fs` (message contains `launcher`); none for `remote`; all `Severity.INFO`.
  - `test_tf007_workspace_finding_for_five_stdio_servers`: five plain `{"command":"srv"}` servers → exactly one TF007 whose location is `.mcp.json` and message contains `5`.
- [ ] **Step 2: Run** → FAIL.
- [ ] **Step 3: Implement.** Shared-backend markers: `--cdp-endpoint`, `http://localhost`, `http://127.0.0.1`, `postgres://`, `postgresql://`, `mysql://`, `mongodb://`, `redis://`. Launchers (command basename, `.cmd`/`.exe` stripped): `npx`, `uvx`, `bunx`, `pnpm` with first arg `dlx`. Threshold: `>= 5` stdio servers per config file. Shared-backend wins over launcher (one finding per server). Remediation copy: "Run this server once as a shared HTTP/SSE server and point agents at its URL, or enable it only in projects that need it."
- [ ] **Step 4: Run** full suite → PASS (demo-based tests unchanged except new INFO findings).
- [ ] **Step 5: Commit** `feat: add TF007 per-session MCP duplication rule`.

### Task 3: `tokflame mcp-ps` CLI and rendering

**Files:**
- Modify: `src/tokflame/cli.py` (subcommand `mcp-ps`, add to `_SUBCOMMANDS`)
- Modify: `src/tokflame/render.py` (`render_mcp_usage_text(report: McpUsageReport, *, top: int = 20) -> str`)
- Test: `tests/test_cli_and_mcp.py`

**Interfaces:**
- Consumes: `list_processes`, `group_mcp_processes`, `McpUsageReport` from Task 1.

- [ ] **Step 1: Write failing tests** (patch `tokflame.cli.list_processes`):
  - `test_mcp_ps_json_groups_servers`: fixture from Task 1's grouping test → `main(["mcp-ps","--format","json"])` returns 0, JSON `servers[0]["label"] == "stealth-mcp"`, `servers[0]["instances"] == 2`.
  - `test_mcp_ps_reports_unreadable_process_list`: `list_processes` raises `RuntimeError("boom")` → exit 2, stderr contains `boom`.
  - `test_mcp_ps_text_when_no_mcp_processes`: empty list → exit 0, stdout contains `No MCP server processes`.
- [ ] **Step 2: Run** → FAIL.
- [ ] **Step 3: Implement.** Flags: `--format text|json` (default text), `--top N` (default 20). Text: header with host-session count, table `Server | Inst | Sess | Procs | Total MB | Avg MB`, totals line, then the hint for servers with `instances >= 2`.
- [ ] **Step 4: Run** full suite → PASS; run `python -m tokflame mcp-ps` on this machine and compare totals with the manual measurement (~124 instances).
- [ ] **Step 5: Commit** `feat: add tokflame mcp-ps runtime MCP usage report`.

### Task 4: Docs

**Files:** `README.md` (rule table → `TF001`–`TF007`, quickstart section for `mcp-ps`, roadmap), `docs/architecture.md` (rule table, module list), `docs/usage.md` (new `mcp-ps` section).

- [ ] **Step 1:** Update the three files.
- [ ] **Step 2:** `python -m tokflame check . --max-cold-tokens 8000 --min-score 90` → `CI GATE: PASSED`.
- [ ] **Step 3: Commit** `docs: document TF007 and mcp-ps`.
