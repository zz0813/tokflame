# tokflame Usage Guide

## 1. Zero-Config Demo (No API Keys, 100% Offline)

Try `tokflame` immediately on built-in enterprise monorepo & 8-turn cache-bust fixtures:

```bash
# Instant terminal report (workspace cold-start + 8-turn prompt-cache autopsy)
uvx tokflame --demo

# Also export an interactive single-file HTML flamegraph and GitHub-ready SVG
uvx tokflame --demo --html tokflame-demo.html --svg tokflame-demo.svg
```

---

## 2. Scanning a Repository (`tokflame scan`)

```bash
# Scan the current repository (default model: claude-4-sonnet)
tokflame scan .

# Or simply run `tokflame` with no arguments:
tokflame

# Profile against OpenAI Codex or Gemini 2.5 Pro context windows & pricing
tokflame scan . --model gpt-5-codex
tokflame scan . --model gemini-2.5-pro

# Export interactive HTML flamegraph + vector SVG
tokflame scan . --html context-flame.html --svg docs/context-flame.svg

# Export JSON snapshot or SARIF 2.1.0 security report
tokflame scan . --format json --out baseline.tokflame.json
tokflame scan . --format sarif --out tokflame.sarif
```

### Dissecting Live Stdio MCP Servers (`--probe-mcp` vs Snapshots)

By default, `tokflame scan` never executes subprocesses. To inspect full tool schemas for MCP servers configured in `.mcp.json` / `.cursor/mcp.json`:

- **Option A — Static Snapshot (Recommended for CI):** Save a server's `tools/list` JSON response to `.tokflame/mcp/<server-name>.tools.json` (or `<server-name>.mcp-tools.json`). `tokflame` discovers and dissects it offline automatically.
- **Option B — Live Local Stdio Probe:** On a trusted local developer machine, run:
  ```bash
  tokflame scan . --probe-mcp
  ```
  `tokflame` performs a bounded 5-second JSON-RPC `initialize` → `tools/list` handshake over stdio.

---

## 3. Auditing Multi-Turn Session Transcripts (`tokflame trace`)

```bash
# Run on built-in 8-turn cache-invalidation demo
tokflame trace --demo

# Analyze a saved session transcript JSONL file
tokflame trace path/to/session.jsonl --model gpt-5-codex --html trace-report.html
```

### Real usage of your own sessions (`--latest` / `--list`)

```bash
tokflame trace --latest                      # newest session for the current directory
tokflame trace --list -n 20                  # table of recent sessions
tokflame trace --list --agent codex --format json
```

`--latest` and `--list` find logs by the current directory: Claude Code in `~/.claude/projects/<cwd with non-alphanumerics as ->/*.jsonl` (subagent transcripts merged), Codex in `~/.codex/sessions/**/rollout-*.jsonl` whose recorded `cwd` matches. They read only the provider usage numbers (`cache_read_input_tokens`, `cached_input_tokens`, ...), so the hit rate is measured, not simulated; message text is never printed or stored. Cost uses the price of the model id recorded in the log (Claude, OpenAI and Gemini current models; 1-hour cache writes billed at 2x); an unknown id is priced by its family or the vendor default, with a `pricing:` warning. `--model` overrides it. If a log has no usage records, `--latest` falls back to the simulated analysis.

Supported JSONL transcript layouts:
1. **Request-Snapshot JSONL:** Each line contains `{"system": "...", "tools": [...], "messages": [...]}` or `{"label": "...", "segments": [{"kind": "system", "name": "...", "content": "..."}]}`.
2. **Incremental Agent Event JSONL:** Append-only event streams with `{"type": "system"|"tools"|"user"|"tool_result"|"assistant", "content": "..."}`.

---

## 4. Enforcing CI Context Budgets (`tokflame check` & `tokflame diff`)

### GitHub Actions (Composite Action)

Add `.github/workflows/context-budget.yml`:

```yaml
name: Agent Context Budget
on: [pull_request]

jobs:
  tokflame:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: zz0813/tokflame@v0
        with:
          max-cold-tokens: "15000"
          min-score: "80"
          fail-on: "error"
          model: "gpt-5-codex"
```

### Direct CLI Gate & Snapshot Diffing

```bash
# Fail CI if cold-start tokens > 12,000, score < 85, or any ERROR/WARNING triggers
tokflame check . --max-cold-tokens 12000 --min-score 85 --fail-on warning --github-summary

# Compare base branch vs PR head snapshots and block >1,500-token regressions
tokflame diff main.tokflame.json pr.tokflame.json --max-delta-tokens 1500 --format markdown
```

---

## 5. Connecting `tokflame` as an MCP Server (`tokflame mcp`)

Let your coding agent profile and optimize its own context footprint!

### Claude Code / Cursor / `.mcp.json`

```json
{
  "mcpServers": {
    "tokflame": {
      "command": "uvx",
      "args": ["tokflame", "mcp"]
    }
  }
}
```

### OpenAI Codex CLI (`~/.codex/config.toml`)

```toml
[mcp_servers.tokflame]
command = "uvx"
args = ["tokflame", "mcp"]
```

### Exposed MCP Tools (`<450` tokens total!)

- `tokflame_scan_workspace(path=".", model="claude-4-sonnet")`
- `tokflame_analyze_trace(trace_path="demo", model="gpt-5-codex")`
- `tokflame_diff_snapshots(base_json="base.json", head_json="head.json")`
- `tokflame_export_flamegraph(path=".", output_path="flamegraph.html")`

## 6. Measuring MCP Runtime Cost (`tokflame mcp-ps`)

Each agent session spawns its own copy of every stdio MCP server, so many open sessions can hold gigabytes of memory. `tokflame mcp-ps` groups the running MCP processes per server:

```bash
tokflame mcp-ps                 # text table sorted by total memory
tokflame mcp-ps --top 50        # show more servers
tokflame mcp-ps --format json   # machine-readable
```

Columns: `Inst` (running copies), `Sess` (agent sessions holding a copy), `Procs` (processes incl. launcher trees), `Total MB` / `Avg MB` (resident memory). Servers with two or more copies are listed in a hint: run them once as a shared HTTP/SSE server and point agents at its URL, or enable them only in the projects that need them. The static counterpart is rule `TF007`, which `tokflame scan` / `check` report for `.mcp.json` entries.

## 7. README Badge (`tokflame badge`)

```bash
tokflame badge . --out .github/tokflame-badge.svg                     # shields.io flat-style SVG
tokflame badge . --format shields-json --out .github/tokflame-badge.json
tokflame badge . --label "agent context" --model gpt-5-codex          # custom label / model
```

The message is `<cold-start tokens> tok · <grade>`; the color follows the health score (green ≥ 85, yellow ≥ 65, red below). The SVG is self-contained (no fonts or URLs to fetch). In CI, set the Action input `badge-output` to write it on every run.

## 8. Probing One MCP Server (`tokflame probe`)

```bash
tokflame probe -- npx -y @modelcontextprotocol/server-filesystem@2.4.2 /tmp
tokflame probe --name fs --timeout 60 --format json -- npx -y @modelcontextprotocol/server-filesystem@2.4.2 /tmp
```

`probe` starts the command as a stdio MCP server, sends `initialize` and `tools/list` (following `nextCursor` pages), never calls a tool, and stops the process. The schema is scored exactly like `tokflame scan --probe-mcp`. Exit code 2 means the server did not answer `tools/list` in time. Running a server runs its code: probe only packages you would install anyway, or use the [leaderboard](leaderboard.md), which measures popular servers on isolated GitHub runners (`scripts/leaderboard/servers.json`, `.github/workflows/leaderboard.yml`).

To run the leaderboard workflow in your own fork, turn on *Settings → Actions → General → Allow GitHub Actions to create and approve pull requests*. Without it the publish job pushes the `leaderboard/update` branch and fails with a hint, and you open the PR by hand. Locally, `python scripts/leaderboard/run.py measure --only-local` measures only tokflame's own server. Third-party packages run only on GitHub runners.
