# 10-Day Global Launch & Codex-for-OSS Eligibility Playbook (`tokflame`)

> **Timezone Note for Solo Maintainer in Taiwan (`UTC+8`):**
> Global developer peaks cluster around US Morning / EU Afternoon (**08:30–10:30 US Eastern = 21:30–23:30 Taiwan `UTC+8`**). Every launch drop below is scheduled so you can publish right after dinner in Taiwan, engage live for 2.5 hours during the decisive first-hour HN/Reddit ranking window, and wake up to Europe + US West Coast momentum.

---

## 1. Day-by-Day 10-Day Execution Schedule

| Day | Focus | Concrete Deliverables & Actions | Timing (`UTC+8`) |
| :-: | :--- | :--- | :--- |
| **Day 1** | **Repo & PyPI Publishing** | Create public GitHub org/repo `tokflame/tokflame`; set About description + 20 topics; configure PyPI Trusted Publisher OIDC; push `v0.1.0` tag so `uvx tokflame --demo` works globally in `<1s`. | Afternoon |
| **Day 2** | **12-Second Hero GIF & Real-World Benchmarks** | Record `docs/demo.gif` (terminal `uvx tokflame --demo` → opening `flame.html` → zooming into a 7,200-token bloated MCP server); scan 5 famous public OSS agent repos and prepare anonymized "Before/After" flamegraph SVGs. | Afternoon |
| **Day 3** | **Soft Launch & Awesome-List PRs** | Open clean, single-entry PRs to `punkpeye/awesome-mcp-servers`, `appcypher/awesome-mcp-servers`, and Claude Code / Codex community tool directories; share early preview in MCP Discord `#showcase` for friendly feedback before HN. | 21:00–23:00 |
| **Day 4** | **Show HN Launch Day (Primary Catalyst)** | Submit **Show HN** post (draft below); stay active in thread answering every comment on tokenizer accuracy, KV-cache page math, and MCP lazy loading with technical humility; ship `v0.1.1` same night if any edge-case bug surfaces. | **21:45 `UTC+8`** *(08:45 US ET)* |
| **Day 5** | **X (Twitter) Visual Flamegraph Thread + `r/LocalLLaMA`** | Publish 4-post X thread leading with the SVG/HTML flamegraph comparison + reply hook (*"Drop a screenshot of `uvx tokflame .` on your repo"*); post technical prompt-cache invalidation breakdown to `r/LocalLLaMA`. | **22:00 `UTC+8`** |
| **Day 6** | **Agent Subreddits (`r/ClaudeAI`, `r/ChatGPTCoding`, `r/mcp`)** | Post tailored workflow guides showing how duplicate `CLAUDE.md` + `AGENTS.md` + eager MCP configs waste 15k–45k cold-start tokens and how to fix them in 2 minutes. | **21:30 `UTC+8`** |
| **Day 7** | **Ship `v0.2.0` (`--latest` Auto-Discovery)** | Release `v0.2.0` adding one top user-requested feature from Days 4–6 + credit early issue reporters in GitHub Release Notes (converts watchers into evangelists and triggers GitHub release notifications). | Afternoon |
| **Day 8** | **dev.to / Hashnode Deep-Dive Article + `r/Python`** | Publish *"How One Unsorted MCP Tool List Busts Your 200k Prompt Cache"* on dev.to & Hashnode; post zero-dependency typed Python architecture writeup to `r/Python`. | **21:00 `UTC+8`** |
| **Day 9** | **CI Action Adoption Seeding ("PR Evangelism")** | Adopt `uses: tokflame/tokflame@v0` in 3–5 friendly OSS MCP server / skill repos (with maintainer consent first—never spam unsolicited bot PRs!) so public PR summaries showcase the `tokflame` badge organically. | Afternoon |
| **Day 10** | **Metrics Review, `v0.2.1` Polish & Codex-for-OSS Preparation** | Tag `v0.2.1`; publish public `ROADMAP` issue board with 6 labeled `good first issue` tickets (`TF007`..`TF012`); prepare OpenAI **Codex for Open Source** application dossier once initial external users & CI runs are visible. | Evening |

---

## 2. Ready-to-Publish Launch Copy Drafts

### 2.1 Show HN Draft (`news.ycombinator.com/submit`)

**Title:**
`Show HN: Tokflame – Offline context-window and prompt-cache flamegraph for coding agents`

**Body:**
```text
Hi HN,

I built tokflame, a zero-dependency local CLI (and MCP server) that generates interactive icicle flamegraphs of what is actually consuming your coding agent's context window and invalidating your prompt cache across Claude Code, Codex CLI, Cursor, Gemini CLI, and MCP servers.

Try it offline with no API keys:

    uvx tokflame --demo --html flame.html

Repo: https://github.com/tokflame/tokflame (MIT, Python 3.11+, zero mandatory dependencies)

Why I built it:
After wiring half a dozen MCP servers, AGENTS.md, CLAUDE.md, and ~20 SKILL.md files into my daily repos, I noticed two recurring problems:
1. 25,000–45,000 tokens were disappearing on Turn 1 before I typed anything—mostly verbose eager JSON Schemas in MCP servers and duplicated instructions across CLAUDE.md and AGENTS.md.
2. Mid-session API bills and Time-To-First-Token (TTFT) occasionally spiked 5–10x. Digging into raw session JSONL logs showed why: LLM prefix KV caches only hit on byte-identical prefixes. A dynamic timestamp in a system rule or an MCP server returning `tools/list` in non-deterministic key order at token #1,200 invalidates 40,000+ cached tokens behind it.

What tokflame does:
- `tokflame scan . --html flame.html`: Dissects rules, SKILL.md files (separating always-loaded YAML frontmatter from lazy-loaded Markdown bodies), and MCP schemas down to individual JSON Schema properties.
- `tokflame trace session.jsonl`: Runs a deterministic Longest-Common-Prefix (LCP) KV-cache simulator turn-by-turn, pinpointing the exact token offset and root cause of cache busts plus avoidable USD waste.
- Six static checks (TF001–TF006), including hidden zero-width/bidi Unicode and prompt-injection payloads inside third-party MCP tool descriptions (with SARIF 2.1.0 output for GitHub Code Scanning).
- `tokflame check .`: Sub-second headless CI budget gate so PRs don't silently bloat a team's cold-start token budget.

By default it uses a zero-dependency BPE-calibrated lexical estimator so `uvx tokflame` starts in ~150ms anywhere offline, and automatically switches to `tiktoken` (`o200k_base`) if `tokflame[exact]` is installed.

Happy to answer questions or hear what weird context/cache cliffs you've run into!
```

---

### 2.2 X / Twitter Thread Draft (4 Posts — Visual Viral Loop)

**Post 1 (Attach `docs/flamegraph-preview.svg` + 10s zoom GIF):**
```text
Ever wonder why your 200k coding-agent context window is already 25% full on Turn 1—or why TTFT suddenly jumps from 2s to 45s?

Meet tokflame 🔥 — Speedscope & Lighthouse for AI coding agents (Codex, Claude Code, Cursor, Gemini CLI & MCP).

100% offline. Zero API keys. Zero dependencies:
`uvx tokflame --demo --html flame.html`

🧵👇
```

**Post 2:**
```text
Three silent killers we kept finding across real repos:

1️⃣ Eager MCP schemas injecting 7,000+ JSON Schema tokens before Turn 1
2️⃣ Non-deterministic MCP `tools/list` ordering busting 40k tokens of prefix KV cache mid-session
3️⃣ Bloated SKILL.md YAML frontmatter (loaded on EVERY turn, unlike the lazy Markdown body)
```

**Post 3:**
```text
tokflame also scans third-party `.mcp.json` schemas & skills for hidden zero-width/bidi Unicode (`U+200B..U+2069`) and covert tool-poisoning directives (`TF006`), exporting SARIF 2.1.0 straight into GitHub Code Scanning—plus a `<1s` GitHub Action PR budget gate.
```

**Post 4 (CTA + User-Generated Screenshot Hook):**
```text
Run it on your repo right now (takes 2 seconds, zero network calls):

`uvx tokflame scan . --html flame.html`

Reply with your repo's Cold-Start Token count & Health Grade (`A+` to `F`)—curious what the worst hidden MCP schema monster out there is 👇

GitHub (MIT): https://github.com/tokflame/tokflame
```

---

### 2.3 Reddit Draft (`r/ClaudeAI` / `r/ChatGPTCoding` / `r/LocalLLaMA`)

**Title:**
`I built an offline flamegraph profiler that shows which MCP schemas, SKILL.md frontmatters, and cache busts eat your context window (MIT, zero deps)`

**Body:**
```markdown
If you use multiple MCP servers + `AGENTS.md` / `CLAUDE.md` + `.agents/skills/`, it's surprisingly opaque where your cold-start tokens and prompt-cache misses actually come from.

I open-sourced **tokflame** (`MIT`, pure Python 3.11+, zero mandatory dependencies, zero telemetry) to visualize and gate it locally:

```bash
uvx tokflame --demo
uvx tokflame scan . --html flame.html
```

**What it catches automatically:**
- **`TF001` Eager MCP Schema Explosion:** Dissects MCP servers down to individual tool & JSON Schema property token weights and calculates how much lazy tool routing reclaims.
- **`TF002` Duplicate Rule Files:** 4-gram Jaccard overlap when both `CLAUDE.md` and `AGENTS.md` carry copy-pasted paragraphs.
- **`TF003` Prompt-Cache Busters:** Timestamps (`{{NOW}}`, ISO dates, `$(git rev-parse)`) inside static prefixes that invalidate prefix KV caches.
- **`TF005` Skill Frontmatter Bloat:** Separates *eager* YAML frontmatter cost from *lazy* Markdown body cost.
- **`TF006` Tool-Poisoning / Hidden Unicode:** Flags zero-width/bidi characters and covert prompt-injection strings in third-party MCP descriptions.
- **`tokflame trace session.jsonl`:** Simulates turn-by-turn Longest-Common-Prefix KV-cache hits and flags exact cache-bust turns (like unsorted MCP tool lists or raw 4K PNG base64 cliffs).

Repo & docs: https://github.com/tokflame/tokflame — feedback and false-positive reports very welcome!
```

---

### 2.4 dev.to / Hashnode Technical Article Outline & Intro

**Title:** `How One Unsorted MCP Tool List Busts Your 200k Prompt Cache (and How to Catch It Offline)`
**Tags:** `#ai`, `#mcp`, `#python`, `#opensource`

```markdown
Modern LLM APIs price cached prefix tokens 75%–90% cheaper than uncached input tokens—and skip prefill compute on cached KV pages.

There is just one catch: **KV caches are strict prefix trees.**

If your coding agent sends 42,000 tokens on Turn 6, and token #950 changes because an MCP server reconnected and emitted `tools/list` in hash-map iteration order instead of alphabetical order, tokens #951 through #42,000 become a 100% cache miss.

In this post, we'll walk through how prefix KV-cache invalidation works at the block level, dissect three real multi-turn failure modes (`MCP_TOOL_ORDER_DRIFT`, `DYNAMIC_SYSTEM_PREFIX`, and `RAW_IMAGE_OR_BINARY_CLIFF`), and audit any repository offline in two seconds using an open-source tool I built called `tokflame` (`uvx tokflame --demo`).
```

---

## 3. Target Communities & Discovery Channels

1. **Awesome Lists (High-Intent Long-Tail Star Engines):**
   - `punkpeye/awesome-mcp-servers` (Developer Tools / Security & Testing category)
   - `appcypher/awesome-mcp-servers`
   - `hesreallyhim/awesome-claude-code`
   - `sindresorhus/awesome` ecosystem sub-lists (`awesome-cli-apps`, `awesome-python` DevOps/AI tools)
2. **Ecosystem Forums & Discords:**
   - **OpenAI Developer Community Forum** (`community.openai.com` — Codex CLI & `AGENTS.md` tooling showcase)
   - **Model Context Protocol Discord / GitHub Discussions** (`github.com/modelcontextprotocol/specification/discussions`)
   - **Cursor Community Forum** (`.cursor/rules/*.mdc` & `.cursor/mcp.json` optimization guide)
3. **Newsletters & Aggregators:**
   - *Star History Monthly* (`star-history.com/blog`), *Python Weekly*, *PyCoder's Weekly*, *TLDR AI*, *Console.dev* (loves zero-dependency local developer CLIs!).

---

## 4. Metrics to Watch (Leading vs. Lagging Indicators)

| Metric | Target (Days 1–10) | Diagnostic Action If Below Target |
| :--- | :--- | :--- |
| **GitHub Visitor → Star Conversion** (`Stars / Unique Visitors`) | **`>= 8%–12%`** | Tighten top 20 lines of `README.md`; ensure `docs/demo.gif` loads fast (`<2.5 MB`) and shows the HTML flamegraph zoom within 3 seconds. |
| **Clone + PyPI `uvx` Trial Ratio** | **`>= 1,000` PyPI downloads in Week 1** | Emphasize `uvx tokflame --demo` (zero repo setup needed) in the first sentence of every social post. |
| **Downstream GitHub Action Runs (`uses: tokflame/tokflame@v0`)** | **`>= 15` public repos in Month 1** | Add a copy-paste "Context Budget: Passing" shields.io badge generator snippet to `tokflame check` output. |
| **External Issue / PR Engagement** | **`>= 10` external issues/PRs** | Keep 6–8 well-scoped `good first issue` tickets open (`TF007` duplicate MCP tool across servers, `.windsurfrules` glob support, etc.). |

---

## 5. Playbook for Responding to First Issues & PRs

1. **First-Response SLA (`< 4 hours` awake window during Launch Week):**
   - Early HN/GitHub visitors check the `Issues` tab before starring or adopting in CI. Fast, gracious, technical replies signal an actively maintained project.
2. **False-Positive / Tokenizer Drift Reports:**
   - Reply with appreciation, ask for a minimal redacted 10-line snippet, reproduce into `tests/`, and cut a patch release (`v0.1.1`) within 24 hours crediting the reporter in GitHub Release Notes.
3. **Feature Requests ("Can you support agent X / rule Y?"):**
   - Validate scope against the **Zero Mandatory Dependencies** invariant. If it fits stdlib Python, label `enhancement` + `good first issue`, link the exact function in `src/tokflame/scanner.py` or `diagnostics.py`, and invite the requester to open a 40-line PR (or ship it yourself within 48 hours if high-impact).

---

## 6. Sustaining Eligibility & Winning OpenAI's "Codex for Open Source"

Based on OpenAI's official criteria (`developers.openai.com/community/codex-for-oss` & `openai.com/form/codex-for-oss/`), maintain these five pillars continuously before and after applying:

1. **Public Identity & Maintainer Transparency:**
   - Ensure your personal GitHub profile is public, displays real maintainer bio/contact, and holds Lead Maintainer write/admin access on the public `tokflame` repository.
2. **Demonstrable Real Usage (Not Just Vanity Stars):**
   - Track PyPI download stats (`pypistats.org/packages/tokflame`) and public GitHub Code Search hits for `uses: tokflame/tokflame` and `"tokflame"` in `.mcp.json` / `config.toml`. Cite exact numbers in your application.
3. **Active Maintainer Cadence:**
   - Ship consistent semantic tags (`v0.1.0` → `v0.1.1` → `v0.2.0` → `v0.3.0`) via `.github/workflows/release.yml` with clear changelogs, triaged issues, Dependabot updates, and green cross-OS CI badges.
4. **Native Codex Ecosystem Synergy:**
   - `tokflame` natively supports OpenAI Codex CLI (`AGENTS.md`, `.codex/instructions.md`, `.codex/mcp.json`, `gpt-5-codex` context/pricing profile, and `~/.codex/config.toml` stdio MCP server integration). Use Codex itself to review community PRs and mention how API credits will power automated PR regression benchmarks across open-source MCP schemas.
5. **Compelling Case for Conditional "Codex Security" Access:**
   - Highlight `tokflame`'s defensive supply-chain security surface: `TF006` detects covert prompt-injection and zero-width/bidi Unicode steganography in third-party MCP schemas, exports **SARIF 2.1.0**, and parses untrusted repository configs & adversarial tool descriptions into HTML/SVG reports—making `tokflame` both a provider of ecosystem security and an ideal candidate for deeper **Codex Security** auditing.
