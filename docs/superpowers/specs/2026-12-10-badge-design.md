# Context Badge: `tokflame badge`

Status: approved 2026-12-10.

## Why

A README badge is the cheapest way for tokflame to spread: every repo that shows
`context | 3.2k tok · A+` advertises the tool to each visitor and gives maintainers a reason to keep
their agent context lean. It must work without any service, so the badge is a static SVG written
by tokflame itself (or a shields.io endpoint JSON the user hosts).

## Goals

1. `tokflame badge [PATH]` scans a workspace and writes a shields.io "flat" style SVG:
   left `context` (grey), right `<cold tokens> tok · <grade>` colored by score.
2. `--format shields-json` writes a shields.io endpoint JSON instead (file only, no network).
3. GitHub Action input `badge-output` generates the SVG in CI.

## Non-goals

- No badge hosting, no upload, no network call. shields.io fetching a user-hosted JSON is the
  user's choice and happens outside tokflame.
- Not exposed as an MCP tool (keeps the schema budget, same reasoning as `mcp-ps`).
- No other badge styles (flat-square, for-the-badge) for now.

## Design

New standalone module `src/tokflame/badge.py` (no imports from other tokflame modules; it takes
primitives so it stays trivially testable):

| Function | Behavior |
| :--- | :--- |
| `format_tokens(n: int) -> str` | `850` → `850`, `3_240` → `3.2k`, `3_000` → `3k`, `12_345` → `12.3k`, `123_456` → `123k`, `1_250_000` → `1.3M`. One decimal below 100 of a unit, `.0` dropped; never prints `1000k`/`1000` of a unit (promote to next unit). Negative → treated as 0. |
| `badge_message(cold_tokens: int, grade: str) -> str` | `f"{format_tokens(cold_tokens)} tok · {grade}"` (U+00B7 middle dot). |
| `badge_color(score: int) -> str` | `>= 85` `#4c1`, `>= 65` `#dfb317`, else `#e05d44` (same cut-offs as `render.py`; color comes from score, not the letter grade). |
| `shields_color(score: int) -> str` | Same cut-offs: `brightgreen` / `yellow` / `red`. |
| `text_width(text: str) -> float` | Width in px of Verdana 11px, from a per-character table (printable ASCII + `·`), fallback width for other characters. |
| `render_badge_svg(label: str, message: str, color: str) -> str` | shields.io flat badge: 20 px high, `rx=3`, gradient overlay, shadow text, `font-size=110` with `transform="scale(.1)"` and `textLength`, `role="img"`, `aria-label` and `<title>` = `"label: message"`. Each half = text width + 10 px padding. Label/message XML-escaped everywhere they appear. |
| `render_shields_json(label: str, message: str, color: str) -> str` | `{"schemaVersion": 1, "label": ..., "message": ..., "color": ...}` |

CLI (`cli.py`): `tokflame badge [PATH] [--out FILE] [--model M] [--label TEXT] [--demo]
[--format svg|shields-json]`. Scans like `scan` (`--demo` uses the demo fixture), writes to `--out`
or stdout. Missing path → exit 2. `badge` is added to `_SUBCOMMANDS`; `--model` uses
`argparse.SUPPRESS` like other subcommands.

`action.yml`: optional input `badge-output`; a step before the CI gate (the gate may exit 1) runs
`tokflame badge "$TF_PATH" --model "$TF_MODEL" --out "$TF_BADGE_OUTPUT"`, inputs passed via `env:`.

## Testing

- SVG parses with `xml.etree.ElementTree`; contains grade and token string.
- Color boundaries 85/84/65/64 for both color functions.
- Escaping: label `a<b&"c'` survives a parse round-trip and appears escaped in title/aria/text.
- `format_tokens` boundaries: 0, 999, 1000, 99_950, 999_499, 999_500, 1_000_000.
- CLI: `badge --demo --out` writes a parseable SVG; `--format shields-json` writes valid JSON.

## Left to the builder

The exact Verdana width table values (approximate is fine), fallback width.
