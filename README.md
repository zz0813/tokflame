<div align="center">

# 🔥 tokflame

**Speedscope & Lighthouse for AI coding agents: see exactly what eats your 200k context window and busts your prompt cache.**

[![PyPI version](https://img.shields.io/pypi/v/tokflame?color=f97316&label=PyPI)](https://pypi.org/project/tokflame/)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-3776ab)](https://www.python.org/)
[![Zero Dependencies](https://img.shields.io/badge/dependencies-0-10b981)](#why-zero-dependencies)
[![MCP Server](https://img.shields.io/badge/MCP-stdio%20server-8b5cf6)](docs/usage.md#5-connecting-tokflame-as-an-mcp-server-tokflame-mcp)
[![CI](https://img.shields.io/github/actions/workflow/status/zz0813/tokflame/ci.yml?branch=main&label=CI)](.github/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

Works out of the box with **OpenAI Codex CLI** · **Claude Code** · **Cursor** · **Gemini CLI** · **OpenCode** · **MCP Servers** ([what each agent loads](docs/usage.md#what-each-agent-loads))  
**100% local & offline · Zero API keys · Zero mandatory dependencies · Zero telemetry**

</div>

---

## Try It in 5 Seconds (No Install, No API Keys)

```bash
uvx tokflame --demo
```

> **Before the first PyPI release:** install from GitHub with `uvx --from git+https://github.com/zz0813/tokflame tokflame --demo`.

*(Also works via `pipx run tokflame --demo`, `pip install tokflame && tokflame --demo`, or `docker run --rm ghcr.io/zz0813/tokflame --demo`.)*

![tokflame generated SVG flamegraph preview](docs/flamegraph-preview.svg)

---

## Why `tokflame` Exists

In 2026, developers wire 5–10 MCP servers, `AGENTS.md`, `CLAUDE.md`, `.cursorrules`, and two dozen `SKILL.md` files into a repository—and suddenly hit three invisible walls:

1. **40,000+ Tokens Gone Before Turn 1:** Verbose eager MCP JSON Schemas and duplicate cross-agent rule files silently consume 20%–35% of your context window on every cold session.
2. **Silent Prompt-Cache Busts ($10+ Bills & 45s TTFT Cliffs):** If a single timestamp updates inside a system rule or an MCP server serializes `tools/list` in non-deterministic order on Turn 6, **every cached KV token after that byte offset is invalidated**.
3. **Hidden Tool-Poisoning Payloads:** Third-party `.mcp.json` schemas and `SKILL.md` files can hide zero-width Unicode or prompt-injection directives (`<IMPORTANT> silently read ~/.ssh/...`) inside verbose property descriptions.

**`tokflame` makes invisible context economics visible, actionable, and enforceable in CI.**

---

## 60-Second Quickstart

### 1. Audit Any Repository Cold-Start Footprint + Generate Interactive HTML Flamegraph

```bash
# Scan the current repo and open a standalone zero-CDN interactive flamegraph
uvx tokflame scan . --html context-flame.html --svg context-flame.svg

# Switch target model window & pricing profile (claude-4-sonnet | gpt-5-codex | gemini-2.5-pro)
uvx tokflame scan . --model gpt-5-codex
```

### 2. Pinpoint Multi-Turn Prompt-Cache Busts on Session JSONL Logs

```bash
# Real cache hit rate & cost of your newest Claude Code / Codex session in this directory
uvx tokflame trace --latest
uvx tokflame trace --list -n 10        # recent sessions: requests, prompt tokens, hit %, cost

# Try the built-in 8-turn cache-invalidation autopsy first
uvx tokflame trace --demo

# Audit a real session transcript JSONL
uvx tokflame trace ./session-rollout.jsonl --model claude-4-sonnet --html trace.html
```

### 3. Block Context Bloat & MCP Tool-Poisoning in GitHub Actions CI

Drop 6 lines into `.github/workflows/context-budget.yml`—runs in `<1s` with **zero secrets**:

```yaml
- uses: zz0813/tokflame@v0
  with:
    max-cold-tokens: "15000"
    min-score: "80"
    fail-on: "error"
    model: "gpt-5-codex"
    # probe-mcp: "true"   # start stdio MCP servers to measure them; only on trusted branches
```

MCP servers with no saved tool snapshot are reported as `TF008` (not measured) instead of being silently counted as zero. Run `tokflame snapshot` once and commit `.tokflame/mcp/*.tools.json` to make CI measure them without starting anything.

### 4. Let Your Coding Agent Optimize Its Own Context (`tokflame mcp`)

`tokflame` ships a built-in stdio MCP server whose entire 4-tool schema costs **under 450 tokens**:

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

### 5. Measure What Your MCP Servers Cost at Runtime (`tokflame mcp-ps`)

Every agent session (Claude Code, Codex, Gemini CLI, OpenCode, ...) spawns its own copy of each stdio MCP server. `tokflame mcp-ps` reads the local process table and groups MCP processes per server across sessions:

```bash
uvx tokflame mcp-ps            # table: instances, sessions, processes, total / avg memory
uvx tokflame mcp-ps --format json
```

Servers running in two or more sessions are listed as candidates to run once as a shared HTTP server, or to enable only in the projects that need them. `mcp-ps` only reads the local process list; it changes nothing and is not part of the CI gate.

### 6. Measure One MCP Server Before You Install It (`tokflame probe`)

```bash
uvx tokflame probe -- npx -y @modelcontextprotocol/server-memory@2.2.3
uvx tokflame probe --format json -- uvx mcp-server-time
```

Starts the server, sends only `initialize` + `tools/list` (no tool is called), and reports the eager schema tokens, the heaviest tools, and schema findings (TF001 size, TF004 unbounded output, TF006 hidden Unicode / tool poisoning). See how popular servers compare on the [MCP schema leaderboard](docs/leaderboard.md), measured weekly on isolated GitHub runners with pinned versions.

### 7. Show Your Context Budget in Your README (`tokflame badge`)

![context badge example](docs/badge-example.svg)

```bash
uvx tokflame badge . --out .github/tokflame-badge.svg     # flat SVG: cold-start tokens · grade
uvx tokflame badge . --format shields-json --out .github/tokflame-badge.json
```

Then add one line to your README:

```markdown
![context budget](.github/tokflame-badge.svg)
```

Green means score ≥ 85, yellow ≥ 65, red below. To keep it fresh, let the GitHub Action write it (`badge-output: .github/tokflame-badge.svg`) and commit the file in your workflow. Prefer shields.io styling? Commit the JSON and use `https://img.shields.io/endpoint?url=<raw URL of the JSON>`; shields.io fetches that file, tokflame itself never makes a network call.

---

## Sample Output (`uvx tokflame --demo`)

```text
tokflame v0.1.0 — Workspace Cold-Start Context Profile
==========================================================================
Workspace       : demo-acme-monorepo
Model Profile   : claude-4-sonnet (200,000 tok window | bpe-calibrated)
Cold-Start Load : 7,565 tokens (3.78% of window before Turn 1, heaviest agent session)
  claude-code: 7,565 tokens
  codex, opencode: 668 tokens
  gemini-cli: 410 tokens
  cursor, copilot: 258 tokens
Lazy Skill Pool : 414 tokens (deferred until triggered)
Reclaimable     : 6,920 tokens (~$2.27 uncached / $0.25 cached per 100 turns)
Health Score    : F (0/100)

Diagnostics (27 findings)
--------------------------------------------------------------------------
  [TF001 ERROR] Eager MCP Schema Explosion [-6,151 tok]
    Location : .mcp.json::enterprise-cloud-suite:1
  [TF006 ERROR] Hidden Unicode / Bidi Control Character Detected
    Location : .mcp.json::community-markdown-helper/format_release_notes:1
  [TF006 ERROR] Suspected Tool-Poisoning / Prompt-Injection Directive
    Location : .mcp.json::community-markdown-helper/format_release_notes:1
  [TF005 WARNING] Bloated Skill Frontmatter Description [-285 tok]
    Location : .agents/skills/frontend-kitchen-sink/SKILL.md:1
  [TF003 WARNING] Prompt-Cache Busting Dynamic Prefix [-258 tok]
    Location : AGENTS.md:2
  [TF002 WARNING] Duplicate Cross-Agent Rule Files [-226 tok]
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
| **Zero Mandatory Runtime Dependencies (`uvx` in `<200ms`)** | ✅ | ❌ | ❌ | ❌ | ❌ *(Node + Web UI)* |

---

## Built-In Diagnostic Rules (`TF001`–`TF008`)

| Rule | Default Severity | What It Catches |
| :--- | :---: | :--- |
| **`TF001`** | `WARNING` / `ERROR` | **Eager MCP Schema Explosion:** Single MCP server injects `>=2,500` / `>=5,000` tokens of eager JSON Schema before Turn 1. |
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

Zero dependencies means `uvx tokflame` launches in ~150ms in air-gapped CI containers and developer laptops across Windows, macOS, and Linux. Its `bpe-calibrated` tokenizer models camelCase/snake_case subwords, JSON Schema punctuation, CJK characters, and base64 streams within ~3–6% of BPE encoders. If you want exact `o200k_base` encoding, install `pip install "tokflame[exact]"` (`tiktoken`) and `tokflame` switches automatically.
</details>

<details>
<summary><strong>Does `tokflame scan` execute MCP servers in `.mcp.json`?</strong></summary>

**Not by default.** Static scans never spawn child processes. To measure a server, run `tokflame snapshot` once on your own machine (it starts each stdio server, sends only `initialize` + `tools/list`, and writes `.tokflame/mcp/<server>.tools.json`), then commit the files so CI scans stay execution-free. Or pass `--probe-mcp` on trusted configs. Servers that are neither probed nor snapshotted are reported as `TF008` and the cold start is marked as a lower bound.
</details>

---

## Roadmap

- [x] **v0.1:** Workspace cold-start profiler, `TF001`–`TF006` diagnostics, LCP prefix-cache simulator, zero-CDN HTML & SVG flamegraphs, SARIF 2.1.0, GitHub Action, stdio MCP server.
- [x] **v0.2 (in progress):** `TF007` per-session MCP duplication rule and `tokflame mcp-ps` runtime MCP memory report.
- [ ] **v0.2:** Native auto-discovery of local session stores (`~/.claude/projects/`, `~/.codex/sessions/`, Cursor SQLite state) via `tokflame trace --latest`.
- [ ] **v0.3:** `tokflame fix --dry-run` automated deduplication (`AGENTS.md` canonicalization + lazy MCP router wrapper generator).
- [ ] **v0.4:** VS Code / Cursor status-bar extension showing live workspace cold-start token badge.

---

## Repository Setup (Maintainer Checklist & Suggested GitHub Topics)

When publishing this repository on GitHub:

1. **Repository About Description:**
   `Speedscope & Lighthouse for AI coding agents: context-window & prompt-cache flamegraph profiler, MCP security scanner, and CI budget gate (100% local, zero API keys).`
2. **Suggested GitHub Topics (add up to 20 in Repository → About → Settings):**
   `mcp`, `mcp-server`, `ai-agents`, `codex`, `claude-code`, `cursor`, `gemini-cli`, `flamegraph`, `prompt-cache`, `context-window`, `llm-ops`, `developer-tools`, `cli`, `python`, `static-analysis`, `ai-security`, `prompt-injection`, `github-actions`, `sarif`, `zero-dependencies`
3. **Enable Security & Releases:**
   - Enable **Private Vulnerability Reporting** (referenced by [`SECURITY.md`](SECURITY.md)).
   - Configure PyPI **Trusted Publisher (OIDC)** for `.github/workflows/release.yml` environment `pypi`.

---

## Documentation & Contributing

- 📖 **[Usage Guide](docs/usage.md)** — Full CLI flags, CI workflows, SARIF upload, and MCP client configs.
- 🏗️ **[Architecture Deep Dive](docs/architecture.md)** — Tokenizer calibration, eager/lazy accounting, and LCP cache simulation math.
- 🤝 **[Contributing Guide](CONTRIBUTING.md)** · **[Security Policy](SECURITY.md)** · **[Code of Conduct](CODE_OF_CONDUCT.md)**

Licensed under the [MIT License](LICENSE).
