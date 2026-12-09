# Security Policy

## Threat Model & Safety Guarantees

`tokflame` is designed to inspect untrusted repositories, third-party `SKILL.md` bundles, and `.mcp.json` configurations safely:

1. **Zero Outbound Network Calls:** `tokflame` makes no HTTP, DNS, or telemetry requests. Interactive HTML and SVG flamegraphs embed all styles and scripts inline with zero external CDN dependencies.
2. **Safe Static Parsing by Default:** `tokflame scan` and `tokflame check` parse Markdown, YAML frontmatter, and JSON schemas strictly as inert text—they **never** execute configured MCP server commands unless the user explicitly opts into `--probe-mcp`.
3. **Warning on `--probe-mcp`:** Passing `--probe-mcp` spawns the `command` and `args` declared in a workspace's MCP configuration file over stdio to query `tools/list`. Only pass `--probe-mcp` on MCP configurations you trust, or run inside an isolated container (`docker run --rm ...`).
4. **HTML/SVG Script Escaping:** Embedded report JSON and labels escape HTML entities and `</script>` sequences to prevent stored XSS when viewing flamegraphs generated from adversarial tool descriptions.

## Supported Versions

| Version | Supported |
| :--- | :--- |
| `0.1.x` | Yes |

## Reporting a Vulnerability

Please **do not** open a public GitHub issue for security vulnerabilities (such as XSS in generated HTML/SVG reports, path traversal, or `TF006` prompt-injection / bidi-Unicode detection bypasses).

Instead, report vulnerabilities privately via **[GitHub Security Advisories](https://github.com/zz0813/tokflame/security/advisories/new)**.

- **Initial acknowledgment:** within 48 hours.
- **Triage & reproduction assessment:** within 5 business days.
- **Patch & coordinated advisory release:** typically within 14 days, with full credit in release notes unless anonymity is requested.
