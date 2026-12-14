<div align="center">

# 🔥 tokflame

**What your repository costs every coding agent before you type anything: rule files, skills and MCP schemas, counted per agent, gated in CI.**

[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-3776ab)](https://www.python.org/)
[![Zero Dependencies](https://img.shields.io/badge/dependencies-0-10b981)](#why-zero-dependencies)
[![MCP Server](https://img.shields.io/badge/MCP-stdio%20server-8b5cf6)](docs/usage.md#5-connecting-tokflame-as-an-mcp-server-tokflame-mcp)
[![CI](https://img.shields.io/github/actions/workflow/status/zz0813/tokflame/ci.yml?branch=main&label=CI)](.github/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

Works out of the box with **OpenAI Codex CLI** · **Claude Code** · **Cursor** · **Gemini CLI** · **OpenCode** · **MCP Servers** ([what each agent loads](docs/usage.md#what-each-agent-loads))  
**100% local & offline · Zero API keys · Zero mandatory dependencies · Zero telemetry**

</div>

---

## Try It (No API Keys)

tokflame is not on PyPI yet, so run it straight from GitHub:

```bash
uvx --from git+https://github.com/zz0813/tokflame tokflame --demo
```

Or install it once and use the `tokflame` command everywhere below:

```bash
pipx install git+https://github.com/zz0813/tokflame    # or: pip install git+https://github.com/zz0813/tokflame
tokflame --demo
```

*Coming with the first release: `uvx tokflame` / `pip install tokflame` from PyPI, a `v0` tag for the GitHub Action, and a container image.*

![tokflame generated SVG flamegraph preview](docs/flamegraph-preview.svg)

---

## Why `tokflame` Exists

In 2026, developers wire 5–10 MCP servers, `AGENTS.md`, `CLAUDE.md`, `.cursorrules`, and two dozen `SKILL.md` files into a repository—and suddenly hit three invisible walls:

1. **Tokens Gone Before Turn 1:** Every MCP server's tool schemas, every always-loaded rule file, and every skill description go into the prompt before you type anything. With several MCP servers this can be thousands of tokens per session, and nothing tells you which server or file is the heavy one.
2. **Silent Prompt-Cache Busts:** Prompt caches only match a byte-identical prefix. If a timestamp inside a system rule changes, or an MCP server returns `tools/list` in a different order mid-session, **every cached token after that point is re-billed at the uncached price**.
3. **Hidden Tool-Poisoning Payloads:** Third-party `.mcp.json` schemas and `SKILL.md` files can hide zero-width Unicode or prompt-injection directives (`<IMPORTANT> silently read ~/.ssh/...`) inside verbose property descriptions.

**`tokflame` measures the first one before a session starts: what a checkout puts into each agent's context, per agent and per file, with a CI gate and a per-PR diff. It also checks for the second and third. For a deep look at cache misses inside real sessions, see [the tools below](#closest-tools-and-where-each-fits-checked-december-2026).**

---

## 60-Second Quickstart

### 1. Audit Any Repository Cold-Start Footprint + Generate Interactive HTML Flamegraph

```bash
# Scan the current repo and open a standalone zero-CDN interactive flamegraph
tokflame scan . --html context-flame.html --svg context-flame.svg

# Switch target model window & pricing profile (claude-4-sonnet | gpt-5-codex | gemini-2.5-pro)
tokflame scan . --model gpt-5-codex
```

### 2. Check a Session's Prompt-Cache Hit Rate (supporting feature)

A quick check of real sessions. For every cache rebuild in a Claude Code session, including subagents, [cachemiss](https://pypi.org/project/cachemiss/) goes further; inside Claude Code, `/usage` shows the hit ratio and the likely cause of the last miss.

```bash
# Real cache hit rate & cost of your newest Claude Code / Codex session in this directory
tokflame trace --latest            # Claude Code: also lists each cache rebuild, why, and its cost
tokflame trace --list -n 10        # recent sessions: requests, prompt tokens, hit %, cost

# Try the built-in 8-turn cache-invalidation autopsy first
tokflame trace --demo

# Audit a real session transcript JSONL
tokflame trace ./session-rollout.jsonl --model claude-4-sonnet --html trace.html
```

### 3. Block Context Bloat & MCP Tool-Poisoning in GitHub Actions CI

Drop 6 lines into `.github/workflows/context-budget.yml`. It needs **zero secrets**; the scan itself takes well under a second:

```yaml
- uses: zz0813/tokflame@main   # no release tag yet: pin a commit SHA for stable CI; `@v0` comes with the first release
  with:
    max-cold-tokens: "15000"
    min-score: "80"
    fail-on: "error"
    model: "gpt-5-codex"
    # probe-mcp: "true"   # start stdio MCP servers to measure them; only on trusted branches
```

MCP servers with no saved tool snapshot are reported as `TF008` (not measured) instead of being silently counted as zero. Run `tokflame snapshot` once and commit `.tokflame/mcp/*.tools.json` to make CI measure them without starting anything.

### 3b. Remove Duplicated Instructions (`tokflame fix`)

```bash
tokflame fix --dry-run     # show, as a diff, how CLAUDE.md / GEMINI.md would import AGENTS.md
tokflame fix --write       # apply it
```

When `CLAUDE.md` or `GEMINI.md` repeats `AGENTS.md`, the proposed edit replaces it with a one-line `@AGENTS.md` import plus only the lines `AGENTS.md` doesn't have. A `.cursorrules` or Copilot instructions file that repeats it is trimmed (Cursor and Copilot already read `AGENTS.md`). MCP servers are not rewritten; heavy ones are listed with their most expensive tools.

### 4. Let Your Coding Agent Optimize Its Own Context (`tokflame mcp`)

`tokflame` ships a built-in stdio MCP server whose entire 4-tool schema costs **under 450 tokens**:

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

### 5. Measure What Your MCP Servers Cost at Runtime (`tokflame mcp-ps`)

Every agent session (Claude Code, Codex, Gemini CLI, OpenCode, ...) spawns its own copy of each stdio MCP server. `tokflame mcp-ps` reads the local process table and groups MCP processes per server across sessions:

```bash
tokflame mcp-ps            # table: instances, sessions, processes, total / avg memory
tokflame mcp-ps --format json
```

Servers running in two or more sessions are listed as candidates to run once as a shared HTTP server, or to enable only in the projects that need them. `mcp-ps` only reads the local process list; it changes nothing and is not part of the CI gate.

### 6. Measure One MCP Server Before You Install It (`tokflame probe`)

```bash
tokflame probe -- npx -y @modelcontextprotocol/server-memory@2.2.3
tokflame probe --format json -- uvx mcp-server-time
```

Starts the server, sends only `initialize` + `tools/list` (no tool is called), and reports the eager schema tokens, the heaviest tools, and schema findings (TF001 size, TF004 unbounded output, TF006 hidden Unicode / tool poisoning). See how popular servers compare on the [MCP schema leaderboard](docs/leaderboard.md), measured weekly on isolated GitHub runners with pinned versions.

### 7. Show Your Context Budget in Your README (`tokflame badge`)

![context badge example](docs/badge-example.svg)

```bash
tokflame badge . --out .github/tokflame-badge.svg     # flat SVG: cold-start tokens · grade
tokflame badge . --format shields-json --out .github/tokflame-badge.json
```

Then add one line to your README:

```markdown
![context budget](.github/tokflame-badge.svg)
```

Green means score ≥ 85, yellow ≥ 65, red below. To keep it fresh, let the GitHub Action write it (`badge-output: .github/tokflame-badge.svg`) and commit the file in your workflow. Prefer shields.io styling? Commit the JSON and use `https://img.shields.io/endpoint?url=<raw URL of the JSON>`; shields.io fetches that file, tokflame itself never makes a network call.

---

## Sample Output (`tokflame --demo`)

```text
tokflame v0.1.0 — Workspace Cold-Start Context Profile
==========================================================================
Workspace       : demo-acme-monorepo
Model Profile   : claude-4-sonnet (200,000 tok window | bpe-calibrated)
Cold-Start Load : 6,315 tokens (3.16% of window before Turn 1, heaviest agent session)
  copilot: 6,315 tokens
  claude-code: 5,926 tokens
  codex, opencode, cursor, windsurf, cline: 580 tokens
  gemini-cli: 361 tokens
May Defer       : 5,735 of claude-code's tokens are MCP schemas that tool search may load only when a tool is used
Lazy Skill Pool : 351 tokens (deferred until triggered)
Prefix Cost     : ~$1.89 uncached / $0.21 cached per 100 turns
Reclaimable     : 5,265 tokens (~$1.58 uncached / $0.17 cached per 100 turns)
Health Score    : F (0/100)

Diagnostics (27 findings)
--------------------------------------------------------------------------
  [TF001 ERROR] Eager MCP Schema Explosion [-4,807 tok]
    Location : .mcp.json::enterprise-cloud-suite:1
  [TF006 ERROR] Hidden Unicode / Bidi Control Character Detected
    Location : .mcp.json::community-markdown-helper/format_release_notes:1
  [TF006 ERROR] Suspected Tool-Poisoning / Prompt-Injection Directive
    Location : .mcp.json::community-markdown-helper/format_release_notes:1
  [TF005 WARNING] Bloated Skill Frontmatter Description [-239 tok]
    Location : .agents/skills/frontend-kitchen-sink/SKILL.md:1
  [TF003 WARNING] Prompt-Cache Busting Dynamic Prefix [-219 tok]
    Location : AGENTS.md:2
  [TF002 INFO] Duplicate Cross-Agent Rule Files
    Location : AGENTS.md <-> CLAUDE.md:1
```

---

## How `tokflame` Compares to Alternatives

| Capability | `tokflame` | `context-mode` / `caveman` | `abtop` | `NVIDIA/SkillSpector` | `@modelcontextprotocol/inspector` |
| :--- | :---: | :---: | :---: | :---: | :---: |
| **Static Cold-Start Repo Profiler (`AGENTS.md` + `SKILL.md` + MCP)** | ✅ | ❌ *(runtime output compressor)* | ❌ *(live process monitor)* | ⚠️ *(security-only)* | ❌ |
| **Interactive HTML & GitHub SVG Context Flamegraph** | ✅ | ❌ | ❌ | ❌ | ❌ |
| **Eager Frontmatter vs. Lazy Skill Body Accounting** | ✅ | ❌ | ❌ | ❌ | ❌ |
| **Turn-by-Turn Prefix KV-Cache Bust Simulator** | ✅ | ❌ | ❌ | ❌ | ❌ |
| **MCP Tool-Poisoning & Hidden-Unicode Scanner (`TF006` + SARIF)** | ✅ | ❌ | ❌ | ✅ | ❌ |
| **Headless `<1s` CI PR Budget Gate & Snapshot Diff** | ✅ | ❌ | ❌ | ✅ | ❌ |
| **Zero Mandatory Runtime Dependencies** | ✅ | ❌ | ❌ | ❌ | ❌ *(Node + Web UI)* |

---

### Closest tools, and where each fits (checked December 2026)

- **[mcp-context-cost](https://forum.cursor.com/t/mcp-context-cost-see-what-the-mcp-servers-in-your-cursor-config-cost-in-context-tokens-before-you-type-anything/170692)** (`npx mcp-context-cost audit`): starts the MCP servers in your Cursor, Claude Code, Claude Desktop, VS Code and Windsurf configs and counts their tool schemas per server and per tool. Use it if MCP servers are all you want to measure. `tokflame` also counts rule files, skills and `@` imports per agent, works from committed snapshots without starting servers in CI, and adds the security rules.
- **[cachemiss](https://pypi.org/project/cachemiss/)** (PyPI): reads Claude Code transcripts and lists every prompt-cache rebuild with its reason and cost, including subagents, with a live `watch` mode. It goes further than `tokflame trace --latest`, which covers the main conversation only.
- **Claude Code itself**: `/usage` shows the session's cache hit ratio and the likely cause of the last miss (2.1.260 and later), and tool search defers MCP tool schemas by default on supported models, so a large MCP server costs Claude Code less up front than its schema size. The scan shows how much of Claude Code's cold start is such schemas (`May Defer`). GitHub Copilot reads `.mcp.json` too and is counted as loading it up front, so `TF001` keeps full level there and notes that Claude Code defers the server; for a config only Claude Code reads, it is one level lower.

`tokflame` is for the repository side: what a checkout puts into every agent's context before the first message, a CI gate on that number, and a diff per pull request.

## Built-In Diagnostic Rules (`TF001`–`TF008`)

| Rule | Default Severity | What It Catches |
| :--- | :---: | :--- |
| **`TF001`** | `WARNING` / `ERROR` | **Eager MCP Schema Explosion:** Single MCP server injects `>=2,500` / `>=5,000` tokens of eager JSON Schema before Turn 1. For a server only agents with tool search read (today Claude Code alone; `.mcp.json` is also read by Copilot), it is one level lower (`INFO` / `WARNING`) and reclaims nothing, because Claude Code's tool search loads MCP schemas only when a tool is used, by default on supported models. |
| **`TF002`** | `WARNING` / `INFO` | **Duplicate Cross-Agent Instructions:** `>=40%` 4-gram Jaccard overlap across instruction files (`AGENTS.md`, `CLAUDE.md`, `GEMINI.md`, `.cursorrules`, ...). A `WARNING` with wasted tokens when one agent loads both files; an `INFO` with no token cost when each file goes to a different agent (the copies only risk drifting apart). |
| **`TF003`** | `WARNING` | **Cache-Busting Dynamic Prefix:** Live timestamps (`2026-...T...`), `{{NOW}}` macros, or `$(date)` / `$(git rev-parse)` inside static rules/schemas. |
| **`TF004`** | `INFO` | **Unbounded Tool Output Contract:** Search/list/log MCP tools missing `limit`, `maxResults`, `maxChars`, or `cursor` bounds. |
| **`TF005`** | `WARNING` | **Skill Frontmatter Bloat:** `SKILL.md` YAML `description` exceeds `180` tokens (defeating progressive disclosure). |
| **`TF006`** | `ERROR` / `WARNING` | **Tool-Poisoning & Hidden Unicode:** Bidi controls, or zero-width characters between ASCII text (`U+200B..U+2060`), or covert prompt-injection / secret-read directives. Emoji joiners and the ZWNJ used in Persian and Indic scripts are not flagged. In rule files and skill bodies, a directive inside a code block, quote, or warning sentence is a `WARNING` (it usually documents an attack); in MCP tool schemas it is always an `ERROR`. |
| **`TF007`** | `INFO` | **Per-Session MCP Process Duplication:** stdio MCP servers that point at a shared backend (`--cdp-endpoint`, `localhost` URLs, DB URLs) or start via `npx`/`uvx`/`bunx`/`pnpm dlx`, and configs with `>=5` stdio servers; every agent session spawns its own copy. |
| **`TF008`** | `INFO` | **MCP Server Not Measured:** A configured server has no tool snapshot, so its schema cost is unknown and the cold start is a lower bound. Fix with `tokflame snapshot` or `--probe-mcp`. |

To turn off a rule, a path, or one finding, add a `.tokflame.toml` (or `[tool.tokflame]` in `pyproject.toml`):

```toml
[ignore]
rules = ["TF007"]
paths = ["docs/security/**"]
finding = [{ rule = "TF006", path = "SECURITY.md" }]
```

Suppressed findings are counted in the report so they never disappear silently. See [docs/usage.md](docs/usage.md#ignoring-findings-tokflametoml).

---

## FAQ

<details>
<summary><strong>Does tokflame send any repository code or transcripts over the network?</strong></summary>

**Never.** `tokflame` runs 100% locally with zero network calls, zero analytics, and zero external CDN links in generated `.html` or `.svg` flamegraphs.
</details>

<details>
<summary><strong>Why zero mandatory dependencies? How accurate is the token count?</strong></summary>

Zero mandatory dependencies means nothing else to download: tokflame runs offline in CI containers and on laptops, and starts in about 0.1–0.15 s once installed (measured on Linux).

Without extra packages it **estimates** tokens: it splits text the way OpenAI's `o200k_base` tokenizer does before encoding, then prices each piece by what it is. Measured against tiktoken's `o200k_base` in CI, it is within about ±5% for rule files, `SKILL.md`, MCP tool schemas, Python, CJK text, hex ids and base64 taken together per type, and 5% to 8% low for this repository's Markdown docs, mostly because they repeat the name `tokflame`. Samples the estimator was not tuned on are reported separately, and CI fails if the total drifts past ±3% or a content type past ±10% (Markdown ±9%, Python ±4%) ([details and how to rerun](docs/architecture.md#how-close-the-estimate-is)). For exact `o200k_base` counts, install `tiktoken` (`pip install "tokflame[exact] @ git+https://github.com/zz0813/tokflame"`, or `tokflame[exact]` from PyPI once released) and tokflame switches automatically. Claude and Gemini tokenizers are not public, so counts for those models are estimates either way.
</details>

<details>
<summary><strong>Does `tokflame scan` execute MCP servers in `.mcp.json`?</strong></summary>

**Not by default.** Static scans never spawn child processes. To measure a server, run `tokflame snapshot` once on your own machine (it starts each stdio server, sends only `initialize` + `tools/list`, and writes `.tokflame/mcp/<server>.tools.json`), then commit the files so CI scans stay execution-free. Or pass `--probe-mcp` on trusted configs. Servers that are neither probed nor snapshotted are reported as `TF008` and the cold start is marked as a lower bound.
</details>

---

## Roadmap

- [x] **v0.1 (built, not on PyPI yet):** Workspace cold-start profiler, `TF001`–`TF006` diagnostics, LCP prefix-cache simulator, zero-CDN HTML & SVG flamegraphs, SARIF 2.1.0, GitHub Action, stdio MCP server.
- [x] **Done since v0.1 (not released yet):** `TF007` per-session MCP duplication rule and `tokflame mcp-ps`; `TF008` unmeasured MCP servers, `tokflame snapshot` and `probe`; per-agent cold-start counting for Claude Code, Codex, Gemini CLI, OpenCode, Cursor, Copilot, Windsurf and Cline; `.tokflame.toml` ignores; `tokflame trace --latest` / `--list` session totals from `~/.claude/projects/` and `~/.codex/sessions/`; request-by-request cache-rebuild list for real Claude Code sessions.
- [ ] **Next:** First PyPI release with tags and a container image; cache-rebuild list for Codex sessions (their logs report cached reads but no cache writes); Cursor session store.
- [x] **Done since v0.1 (not released yet):** `tokflame fix --dry-run` / `--write`: `AGENTS.md` canonicalization for duplicated `CLAUDE.md`, `GEMINI.md`, `.cursorrules` and Copilot instructions.
- [ ] **Later:** lazy MCP router wrapper generator (`tokflame fix` lists the heaviest tools for now).
- [ ] **Later:** VS Code / Cursor status-bar extension showing live workspace cold-start token badge.

---

## Documentation & Contributing

- 📖 **[Usage Guide](docs/usage.md)** — Full CLI flags, CI workflows, SARIF upload, and MCP client configs.
- 🏗️ **[Architecture Deep Dive](docs/architecture.md)** — Tokenizer calibration, eager/lazy accounting, and LCP cache simulation math.
- 🤝 **[Contributing Guide](CONTRIBUTING.md)** · **[Security Policy](SECURITY.md)** · **[Code of Conduct](CODE_OF_CONDUCT.md)**

Licensed under the [MIT License](LICENSE).

---
## Community

本项目在 [LINUX DO](https://linux.do) 社区分享与推广，感谢佬友们的反馈。
