# AGENTS.md — tokflame Maintainer & Coding-Agent Contract

## Core Invariants
- Keep `[project].dependencies = []` in `pyproject.toml` so `uvx tokflame` starts offline with zero mandatory dependencies.
- Never add outbound network requests, analytics, or external CDN links in HTML/SVG renderers.
- Keep `src/tokflame/` strictly typed (`from __future__ import annotations`, PEP 561 `py.typed`).

## Verification Commands
- Unit & integration tests: `python -m unittest discover -s tests -v`
- Lint & strict types: `ruff check src tests && mypy src/tokflame`
- Self-dogfooding context budget gate: `tokflame check . --max-cold-tokens 8000 --min-score 90`
