# MCP Server Schema Leaderboard

This leaderboard measures the eager `tools/list` schema token footprint that an AI coding agent loads into its context window before turn 1 for each listed MCP server. It is a factual size and schema-diagnostic measurement, not a quality ranking.

Generated: `2026-12-14T19:26:14Z` | tokflame `v0.1.0` | Model: `claude-4-sonnet`

| # | Server | Package@version | Tools | Schema tokens | Tokens/tool | TF004 | TF006 | Status |
| ---: | --- | --- | ---: | ---: | ---: | ---: | ---: | --- |
| 1 | firecrawl | firecrawl-mcp@3.43.0 | 34 | 21,041 | 619 | 11 | 0 | ok |
| 2 | chrome-devtools | chrome-devtools-mcp@1.16.0 | 37 | 7,536 | 204 | 5 | 0 | ok |
| 3 | notion | @notionhq/notion-mcp-server@2.6.1 | 24 | 4,741 | 198 | 0 | 0 | ok |
| 4 | playwright | @playwright/mcp@0.0.86 | 25 | 3,860 | 154 | 3 | 0 | ok |
| 5 | aws-documentation | awslabs.aws-documentation-mcp-server@1.2.8 | 5 | 3,684 | 737 | 2 | 0 | ok |
| 6 | supabase | @supabase/mcp-server-supabase@0.21.0 | 23 | 3,497 | 152 | 12 | 0 | ok |
| 7 | filesystem | @modelcontextprotocol/server-filesystem@2.4.2 | 16 | 2,912 | 182 | 4 | 0 | ok |
| 8 | tavily | tavily-mcp@0.2.22 | 5 | 2,015 | 403 | 1 | 0 | ok |
| 9 | git | mcp-server-git@2026.12.5 | 14 | 1,941 | 139 | 2 | 0 | ok |
| 10 | memory | @modelcontextprotocol/server-memory@2.2.3 | 9 | 1,807 | 201 | 0 | 0 | ok |
| 11 | everything | @modelcontextprotocol/server-everything@2.4.1 | 16 | 1,489 | 93 | 1 | 0 | ok |
| 12 | context7 | @upstash/context7-mcp@4.9.8 | 2 | 1,220 | 610 | 1 | 0 | ok |
| 13 | time | mcp-server-time@2026.12.5 | 3 | 537 | 179 | 0 | 0 | ok |
| 14 | sequential-thinking | @modelcontextprotocol/server-sequential-thinking@2.2.1 | 1 | 523 | 523 | 0 | 0 | ok |
| 15 | fetch | mcp-server-fetch@2026.12.5 | 1 | 357 | 357 | 1 | 0 | ok |
| 16 | tokflame | tokflame@checkout | 4 | 356 | 89 | 0 | 0 | ok |

## Methodology

- Measurements run on an isolated GitHub-hosted runner with read-only permissions.
- Servers run with a minimal environment allowlist and an empty temporary working directory; the published table is re-rendered from validated JSON by a separate job.
- Each server receives only `initialize`, `notifications/initialized`, and `tools/list`; no tools are ever called.
- Package versions are pinned explicitly in `scripts/leaderboard/servers.json`.
- Token counts come from `tokflame`'s offline token estimator (estimates, not vendor tokenizer counts).
- Diagnostic rule meanings:
  - `TF001`: Eager MCP server schema footprint exceeds size thresholds (warning >= 2,500 tokens, error >= 5,000 tokens).
  - `TF004`: Collection or search tool exposes no pagination/truncation parameter (e.g. `limit`, `maxChars`, `cursor`).
  - `TF006`: Hidden Unicode/bidi control characters or suspected prompt-injection directives in tool schemas.

## Reproduce

Install `tokflame` and probe any pinned package directly:

```bash
pip install tokflame
tokflame probe -- npx -y <package>@<version>
```

Automated measurements are driven by `.github/workflows/leaderboard.yml`; to run it in a fork, enable *Settings > Actions > General > Allow GitHub Actions to create and approve pull requests*. Locally, `run.py measure --only-local` measures only tokflame itself.

## Corrections & opt-out

Maintainers can open an issue or submit a PR editing `scripts/leaderboard/servers.json` to bump to a newer version, fix a launch command or environment variable, or ask to be removed. Removal requests are honored without discussion.
