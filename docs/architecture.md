# tokflame Architecture

`tokflame` is structured as a deterministic, zero-dependency static & trace analysis pipeline written in strictly typed Python 3.11+.

```mermaid
flowchart LR
    subgraph Inputs["Local Inputs (Zero Credentials)"]
        WS["Workspace Files<br/>AGENTS.md / CLAUDE.md<br/>SKILL.md / .mcp.json"]
        TR["Session Transcripts<br/>Codex / Claude Code /<br/>Messages JSONL"]
        PT["Local Process Table<br/>ps / Win32_Process"]
    end

    subgraph Core["tokflame Core Engine (Stdlib-Only)"]
        SC["scanner.py<br/>Surface & Schema Dissector"]
        TK["tokenizer.py<br/>BPE-Calibrated / tiktoken"]
        DG["diagnostics.py + rules/<br/>Rules TF001..TF008 + Grade"]
        CS["cache_sim.py<br/>LCP Prefix KV-Cache Simulator"]
        DF["diffing.py<br/>Base vs Head Snapshot Delta"]
        PS["procs.py<br/>MCP Process Grouping"]
    end

    subgraph Outputs["Outputs & Integrations"]
        CLI["Terminal Scorecard<br/>& Exit-Code CI Gate"]
        VIS["Standalone HTML App<br/>& Vector SVG Flamegraph"]
        SAR["SARIF 2.1.0 &<br/>GitHub Step Summary"]
        MCP["mcp_server.py<br/>Stdio JSON-RPC 2.0 Server"]
    end

    WS --> SC --> TK
    SC --> DG
    TR --> CS --> TK
    DG --> CLI
    DG --> VIS
    DG --> SAR
    DG --> DF
    CS --> CLI
    CS --> VIS
    SC --> MCP
    PT --> PS --> CLI
    CS --> MCP
```

---

## 1. Dual-Mode Tokenizer (`src/tokflame/tokenizer.py`)

- **Zero-Dependency Default (`bpe-calibrated`):** Splits text with a Python `re` copy of `o200k_base`'s pre-tokenizer pattern (words with an optional leading space or mark, camelCase parts, digit groups of up to three, punctuation runs, newline and space runs), then prices each piece: common words and identifier parts one token up to a length, letter runs that do not look like words about 2.4 letters per token, punctuation runs about 2 characters per token, Chinese characters 0.88 tokens each (0.62 in text detected as Simplified Chinese), kana 0.62, Hangul 0.75, and base64-looking runs of 32+ characters 1.47 characters per token. No native extension or vocabulary file is needed, so it runs offline; the CLI starts in about 0.1–0.15 s once installed (measured on Linux).
- **Optional Exact Backend (`tiktoken:o200k_base`):** When `tiktoken` is installed (`pip install "tokflame[exact]"`), `tokenizer.py` detects it and counts with `o200k_base`. For Claude profiles the count is multiplied by 1.04; Anthropic and Google do not publish their tokenizers, so that factor is not measured.

### How close the estimate is

`scripts/tokenizer_accuracy.py` compares the default estimator with `o200k_base` on this repository's docs and Python source, the demo workspace's rule files, `SKILL.md` files and MCP tool schemas, and fixed CJK, hex and base64 samples. The estimator's constants were chosen on part of these samples; the rest (`tests/*.py`, four of the CJK passages, the hex ids) were not used for tuning and appear in their own "(held out)" rows. CI runs it on every pull request, writes the table to the job summary (`Token Estimate Accuracy`) and fails if the total passes ±3% or any row passes ±10%, with tighter limits for Markdown (±9%), Python (±4%) and MCP schemas (±6%), held-out rows included. `--breakdown CATEGORY` adds exact vs estimated tokens per piece kind and word or punctuation shape, which is how the constants are chosen. Result on 2026-12-13 (positive = tokflame counts more than `o200k_base`):

| Content | Tuned on | Held out |
| :--- | ---: | ---: |
| Agent rule files and `SKILL.md` | −0.7% | |
| MCP tool schemas (JSON) | +3.5% | |
| Markdown docs | −7.5% | −4.8% |
| Python source | −0.3% | −1.3% |
| CJK text (zh-Hant, zh-Hans, Japanese, Korean) | +3.1% | −4.3% |
| Hex hashes and UUIDs | | −3.3% |
| Base64 blobs | −0.1% | |
| All samples together | −1.4% | |

Single samples vary more: the worst held-out one is a Simplified Chinese passage at −11%. Markdown still runs low mostly because these docs repeat the name `tokflame` about 400 times, which `o200k_base` splits into three tokens and the estimator, which has no vocabulary, prices as one or two; that name alone is about 2.5 points of the −7.5%. Held-out Markdown is `CONTRIBUTING.md` and the design notes under `docs/superpowers/`. Words are priced by position and letter case: `o200k_base` splits ALL-CAPS words and identifier parts glued to a mark (`_usd`, `/docs`) sooner than ordinary words after a space. Before this calibration (estimator in v0.1.0 as first committed), the same comparison gave MCP schemas +32%, rule files and Python +17%, CJK +63% and base64 −44%. This compares with OpenAI's encoding only; Claude and Gemini counts are not checked (Claude profiles multiply by an unmeasured 1.04).

## 2. Eager vs. Lazy Progressive-Disclosure Accounting (`src/tokflame/scanner.py`)

Most naive token counters simply sum every `.md` file in a repository, producing misleading numbers. `tokflame` models how modern 2026 coding-agent harnesses actually assemble turn-1 prompts:

- **Always-Eager Surfaces (`self_tokens`):**
  - Root instruction files (`AGENTS.md`, `CLAUDE.md`, `GEMINI.md`, `.cursorrules`, `.github/copilot-instructions.md`, `.codex/instructions.md`), dissected down to `# / ## / ###` Markdown heading sections.
  - `SKILL.md` **YAML frontmatter** (`name` and `description`), which agents inject into every turn's skill router block.
  - Standard **eager MCP servers**, dissected hierarchically: `Server → Tool → Envelope/Description → JSON Schema Property`.
- **Deferred / On-Demand Surfaces (`lazy_tokens`):**
  - `SKILL.md` **Markdown bodies** below the closing `---` frontmatter fence.
  - MCP servers marked `"lazy": true` or `"defer_loading": true` in config.

## 3. Longest-Common-Prefix (LCP) KV-Cache Simulator (`src/tokflame/cache_sim.py`)

LLM inference providers cache KV tensors strictly across **byte-identical token prefixes** (typically paged in 128-token blocks). If token `#1,200` mutates on Turn 6, **every cached token after `#1,200` (`#1,201 .. #48,000`) is invalidated**, causing both a 4x–10x input-token cost spike and a dramatic Time-To-First-Token (TTFT) latency cliff.

`cache_sim.py` normalizes heterogeneous transcripts into an ordered list of `PromptBlock` records per turn (`system`, `tools`, `user`, `assistant`, `tool_result`, `image`), hashes each block with SHA-256, and walks turn `T_{k-1}` vs `T_k` from index `0`:

1. Identical block digests accumulate `cached_prefix_tokens`.
2. On the first diverging block inside the prior prefix, `_shared_prefix_tokens` computes 128-token-aligned intra-block prefix overlap and emits a `CacheBustEvent` classifying:
   - `MCP_TOOL_ORDER_DRIFT` (identical tool set serialized in non-deterministic order)
   - `TOOL_SCHEMA_MUTATION` (mid-session MCP tool toggling or schema mutation)
   - `DYNAMIC_SYSTEM_PREFIX` (live clocks, `git rev-parse`, or cwd shifts in system prompts)
   - `HISTORY_PREFIX_REWRITE` / `HISTORY_COMPACTION_RESET`
3. In addition, single-turn additions `>= 22,000` tokens emit `RAW_IMAGE_OR_BINARY_CLIFF` or `UNTRUNCATED_TOOL_OUTPUT_SPILL`.

## 4. Diagnostic & Security Rules (`src/tokflame/rules/`, one file per rule)

`diagnostics.py` runs every rule listed in `rules/__init__.py`, removes duplicate findings, sorts them and computes the score. Model prices live in `data/models.toml` and agent file paths in `data/agents.toml`.

| Rule | Severity | Detection Mechanism |
| :--- | :--- | :--- |
| `TF001` | `WARNING` / `ERROR` (`INFO` / `WARNING` when only Claude Code reads the config) | MCP server schema footprint `>= 2,500` / `>= 5,000` tokens. One level lower, with no reclaimable tokens, when only agents with MCP tool search read the config (`[mcp_tool_search]` in `data/agents.toml`). |
| `TF002` | `WARNING` / `INFO` | 4-gram word-shingle Jaccard similarity `>= 0.40` across instruction files (`AGENTS.md` vs `CLAUDE.md`, etc.). `WARNING` with wasted tokens only when one agent loads both files; otherwise `INFO` with zero wasted tokens. |
| `TF003` | `WARNING` | Regex match for ISO-8601 timestamps, `{{NOW}}`/`{{TIMESTAMP}}` macros, or `$(date ...)` substitutions inside static prefixes. |
| `TF004` | `INFO` | Collection/search/log MCP tools missing `limit` / `maxResults` / `maxChars` / `cursor` schema bounds. |
| `TF005` | `WARNING` | `SKILL.md` eager YAML frontmatter exceeding `180` tokens. |
| `TF006` | `ERROR` / `WARNING` | Invisible or bidirectional Unicode (zero-width and soft-hyphen characters, bidi controls, `U+2060..U+206F`, `U+FEFF` past the first character, Unicode Tags, variation selectors `U+E0100..U+E01EF`) or tool-poisoning prompt-injection / secret-exfiltration directives in schemas & skills. Joiners used the way Persian, Indic, Thai and emoji text use them are not flagged. In rule files and skill bodies a directive inside a code block, quote or warning sentence is a `WARNING`. |
| `TF007` | `INFO` | stdio MCP server whose args point at a shared backend (`--cdp-endpoint`, `http://localhost`, `http://127.0.0.1`, `postgres://`, `mysql://`, `mongodb://`, `redis://`) or that starts via `npx` / `uvx` / `bunx` / `pnpm dlx`; plus one finding per config file with `>= 5` stdio servers. Every agent session spawns its own copy. |
| `TF008` | `INFO` | MCP server with no saved tool snapshot: its schema cost is unknown, so the cold start is a lower bound. Fix with `tokflame snapshot` or `--probe-mcp`. |

## 5. Ultra-Compact Stdio MCP Server (`src/tokflame/mcp_server.py`)

`tokflame mcp` implements JSON-RPC 2.0 over stdio supporting both newline-delimited messages (MCP `2024-11-05`+ stdio transport) and `Content-Length` framing. Its entire 4-tool schema footprint is kept under **500 tokens**, ensuring `tokflame` never contributes to the schema bloat it diagnoses.

## 6. MCP Runtime Cost (`src/tokflame/procs.py`, `tokflame mcp-ps`)

`list_processes()` reads the local process table with no dependencies: `ps -axo pid=,ppid=,rss=,comm=,args=` on POSIX, PowerShell `Get-CimInstance Win32_Process` on Windows. Agent hosts are matched by process name (`claude`, `codex`, `gemini`, `opencode`, `opencode-cli`, `cursor`, `copilot`, `windsurf`, `agy`, or a `node` process running one of them). Every direct non-host, non-shell child of a host is one MCP server instance; its whole descendant tree is summed. Instances are grouped by a label derived from the command line (`npx <pkg>`, `x.cmd`, `python -m mod`, executable stem) into instances, sessions, processes and memory. Interactive shells used for tool calls (`bash`, `pwsh`, ...) and the Windows console host (`conhost`) are excluded; `cmd /c` shims are unwrapped, including caret escapes.
