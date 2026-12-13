# tokflame Usage Guide

## 1. Zero-Config Demo (No API Keys, 100% Offline)

tokflame is not on PyPI yet. Install it from GitHub (or run it once with `uvx --from git+https://github.com/zz0813/tokflame tokflame ...`):

```bash
pipx install git+https://github.com/zz0813/tokflame
```

Then try it on the built-in enterprise monorepo & 8-turn cache-bust fixtures:

```bash
# Instant terminal report (workspace cold-start + 8-turn prompt-cache autopsy)
tokflame --demo

# Also export an interactive single-file HTML flamegraph and GitHub-ready SVG
tokflame --demo --html tokflame-demo.html --svg tokflame-demo.svg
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

### Measuring MCP Servers (`tokflame snapshot`, `--probe-mcp`)

A static scan never starts processes, so it cannot see the tools of a server that is only named in a config. Such a server counts 0 tokens and is reported as `TF008` (MCP server schema not measured), and the report says the cold start is a lower bound. Two ways to measure it:

- **Snapshot (recommended for CI):** run once on a machine you trust, then commit the files:
  ```bash
  tokflame snapshot .                  # every stdio server in the workspace's agent configs
  tokflame snapshot . --server github  # one server; repeat --server for more
  ```
  This starts each server with the command, args and env from its config, asks only `initialize` + `tools/list`, and writes `.tokflame/mcp/<server>.tools.json` (`{"server": ..., "tools": [...]}`; launch args and env are never written). Later scans read the snapshot offline. Remote (HTTP/SSE) servers are skipped: save their `tools/list` result to the same path by hand. `<server-name>.mcp-tools.json` files anywhere in the workspace are read too.
- **Live probe:** on a trusted machine, `tokflame scan . --probe-mcp` (or `check` / `badge`) starts the stdio servers during the scan. `--probe-timeout SEC` sets the wait per server (default 30).

---

### What Each Agent Loads

The cold start is counted **per agent**, because an agent never loads another agent's files. The headline `Cold-Start Load` is the heaviest single agent; the flame breakdown and `workspace_total_tokens` show every file of every agent together.

| Agent | Instruction files (eager) | Listed by description only | MCP config |
| :--- | :--- | :--- | :--- |
| Claude Code | `CLAUDE.md`, `.claude/CLAUDE.md`, `CLAUDE.local.md`, plus files they `@import` | `.claude/skills/*/SKILL.md`, `.claude/agents/*.md`, `.claude/commands/*.md` | `.mcp.json` |
| Codex CLI | `AGENTS.md`, `AGENTS.override.md` | `.agents/skills/*/SKILL.md` | `.codex/config.toml` (`[mcp_servers.*]`) |
| Gemini CLI | `GEMINI.md`, plus files it `@imports` | `.gemini/skills/*/SKILL.md`, `.agents/skills/*/SKILL.md` | `.gemini/settings.json` |
| OpenCode | `AGENTS.md` (falls back to `CLAUDE.md` when there is no `AGENTS.md`) | `.opencode/skills/*/SKILL.md`, `.claude/skills/*/SKILL.md`, `.agents/skills/*/SKILL.md` | `opencode.json` / `opencode.jsonc` (`mcp`) |
| Cursor | `AGENTS.md`, `.cursor/rules/*.mdc` with `alwaysApply: true`, legacy `.cursorrules` | `.cursor/skills`, `.agents/skills`, `.claude/skills`, `.codex/skills` | `.cursor/mcp.json` |
| GitHub Copilot | `AGENTS.md`, `.github/copilot-instructions.md`, `.github/instructions/*.instructions.md` with `applyTo: "**"` | `.github/skills`, `.agents/skills`, `.claude/skills` | `.vscode/mcp.json`, `.mcp.json` |
| Windsurf | `AGENTS.md`, `.windsurf/rules/*.md` and `.devin/rules/*.md` that are `always_on` (or have no `trigger`), `.windsurfrules` | `.windsurf/skills`, `.devin/skills`, `.agents/skills` | `.devin/mcp_config.json` |
| Cline | `AGENTS.md`, `.clinerules` and `.cline/rules` (file or folder) without `paths`, `.cursorrules`, `.windsurfrules` | `.cline/skills`, `.clinerules/skills`, `.agents/skills`, `.claude/skills` | |

- Checked against each vendor's docs on 2026-12-13; the links are next to each entry in `src/tokflame/data/agents.toml`.
- `AGENTS.md`, `CLAUDE.md` and `GEMINI.md` in subfolders are counted as lazy: agents read them only when they work in that folder.
- Rule files that load only when their frontmatter matches (Cursor `globs` or no `alwaysApply`, Copilot `applyTo` narrower than `**`, Windsurf `glob`/`model_decision`/`manual`, Cline `paths`) are counted as lazy.
- Skills in any other folder, `mcp.json`, and standalone tool snapshots have no single owner, so they are counted for every agent found in the workspace.
- An `@path` import is counted once, for the agents that load the importing file, and only when the file is inside the workspace. `@` inside code spans and code blocks is ignored.
- Servers switched off in their config (`enabled = false`, `"enabled": false`, `"disabled": true`) are skipped.
- Claude Code's tool search loads MCP tool schemas only when a tool is used, by default on supported models. Its `.mcp.json` servers still count in its cold start, because they load up front when tool search is off or unavailable; the `May Defer` line (`agent_deferrable_mcp_tokens` in JSON) shows how much of that count it is. Copilot reads `.mcp.json` too and is counted as loading it up front, so `TF001` still reports those servers at full level and notes that Claude Code defers them.

---

### Ignoring Findings (`.tokflame.toml`)

Put a `.tokflame.toml` in the workspace root (or a `[tool.tokflame]` table in `pyproject.toml`; `--config FILE` picks another file):

```toml
[ignore]
rules = ["TF004"]                 # switch a rule off everywhere
paths = ["docs/examples/**"]      # never scan these files

[[ignore.finding]]                # switch one rule off for matching files only
rule = "TF006"
path = "SECURITY.md"
```

Paths are globs relative to the workspace; `*` and `**` both cross folders. Suppressed findings do not count toward the score or the CI gate, and the report says how many were suppressed. Unknown keys or rule ids are an error (exit code 2), so a typo never silently turns a check off.

---

### Removing Duplicated Instructions (`tokflame fix`)

```bash
tokflame fix --dry-run            # the default: print the edits as a unified diff, write nothing
tokflame fix path/to/repo --write # apply them
tokflame fix --demo               # the edits for the built-in demo workspace
```

`fix` looks for agent rule files that share at least 40% of their 4-word sequences with `AGENTS.md` (the `TF002` threshold) and proposes:

- `CLAUDE.md`, `CLAUDE.local.md`, `.claude/CLAUDE.md`, `GEMINI.md`: replace the file with `@AGENTS.md` followed by the lines (and their section headings) that `AGENTS.md` doesn't have. Claude Code and Gemini CLI both expand `@` imports.
- `.cursorrules`, `.github/copilot-instructions.md` and other files whose agents already read `AGENTS.md`: remove the repeated lines, or delete the file when nothing else is left.
- Files read by an agent that neither reads `AGENTS.md` nor expands `@` imports (for example `.windsurfrules`): a note only.

Lines are compared after trimming spaces and list markers, so reworded duplicates stay and are worth a manual look. `--write` refuses to touch a file that changed since it was read. MCP servers are never edited: servers over 2,500 tokens are listed with their five most expensive tools.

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

For a Claude Code session, `--latest` also lists **cache rebuilds**: requests that read less than half of what the previous request had cached and wrote it again instead (at least 1,024 tokens). Each row gives the time, the idle gap, the tokens written again, the extra cost (their cache-write price minus the cache-read price) and the most likely reason seen in the log:

- `cache expired`: the idle gap was longer than the cache lifetime (5 minutes, or 1 hour when the session writes 1-hour cache entries);
- `model switched`: the request went to another model, which has its own cache;
- `conversation compacted`: `/compact` (or auto-compaction) replaced the history;
- `prefix changed after the first N tokens`: none of the above, and only the first N tokens were still read from the cache;
- `whole prefix written again`: none of the above, and nothing was read. Claude Code's prompt-caching page lists the usual causes: a changed tool list, system prompt, effort level (on some models) or fast mode.

Claude Code 2.1.260 and later also show the likely cause of the last miss in `/usage`; this list covers every rebuild in the session after the fact.

The first request of a session writes the prefix for the first time and is not counted. Only the main transcript is read, since subagents keep their own caches. `--format json` adds the same list under `cache_rebuilds`. Codex sessions get no list: their logs report cached input but not cache writes, so a rebuild can't be told apart from a prompt that was never cached.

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
      - uses: zz0813/tokflame@main   # no release tag yet; pin a commit SHA for stable CI
        with:
          max-cold-tokens: "15000"
          min-score: "80"
          fail-on: "error"
          model: "gpt-5-codex"
          # probe-mcp: "true"   # start the repo's stdio MCP servers to measure them (trusted branches only)
```

`probe-mcp` is off by default because it runs commands from the checked-out repository; a pull request from a fork could change them. Prefer committed snapshots from `tokflame snapshot`.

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
      "command": "tokflame",
      "args": ["mcp"]
    }
  }
}
```

### OpenAI Codex CLI (`~/.codex/config.toml`)

```toml
[mcp_servers.tokflame]
command = "tokflame"
args = ["mcp"]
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
tokflame probe -- npx -y @modelcontextprotocol/server-filesystem@2.4.3 /tmp
tokflame probe --name fs --timeout 60 --format json -- npx -y @modelcontextprotocol/server-filesystem@2.4.3 /tmp
```

`probe` starts the command as a stdio MCP server, sends `initialize` and `tools/list` (following `nextCursor` pages), never calls a tool, and stops the process. The schema is scored exactly like `tokflame scan --probe-mcp`. Exit code 2 means the server did not answer `tools/list` in time. Running a server runs its code: probe only packages you would install anyway, or use the [leaderboard](leaderboard.md), which measures popular servers on isolated GitHub runners (`scripts/leaderboard/servers.json`, `.github/workflows/leaderboard.yml`).

Measured with `probe` on 2026-12-13 (default estimator, `claude-4-sonnet` profile; tool schemas as each server returns them):

| Server | Tools | Schema tokens | Largest tool | Findings |
| :--- | ---: | ---: | :--- | :--- |
| `@modelcontextprotocol/server-memory@2.2.3` | 9 | 1,807 | `search_nodes` (301) | none |
| `@modelcontextprotocol/server-filesystem@2.4.3` | 16 | 2,912 | `edit_file` (415) | `TF001` warning (over 2,500 tokens), `TF004` on 4 tools with no output size limit |

A probed server belongs to no agent, so its findings carry no agent-specific notes.

To run the leaderboard workflow in your own fork, turn on *Settings → Actions → General → Allow GitHub Actions to create and approve pull requests*. Without it the publish job pushes the `leaderboard/update` branch and fails with a hint, and you open the PR by hand. Locally, `python scripts/leaderboard/run.py measure --only-local` measures only tokflame's own server. Third-party packages run only on GitHub runners.
