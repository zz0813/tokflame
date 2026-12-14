# Contributing to tokflame

Thank you for helping make AI coding agents faster, leaner, and safer!

`tokflame` is intentionally engineered around three core principles:

1. **Zero mandatory runtime dependencies (`dependencies = []`)**: `uvx tokflame` and `pipx run tokflame` must start in `<200ms` anywhere on Windows, macOS, and Linux without pulling transitive wheels.
2. **100% offline & zero telemetry**: Never add outbound network requests, analytics beacons, or cloud API calls.
3. **Strict typing & deterministic outputs**: Every public function and dataclass in `src/tokflame/` must pass `mypy --strict` and produce byte-reproducible reports on identical fixtures.

---

## Local Development Setup

```bash
git clone https://github.com/zz0813/tokflame.git
cd tokflame
python -m venv .venv
# Linux / macOS:
source .venv/bin/activate
# Windows PowerShell:
# .\.venv\Scripts\Activate.ps1

python -m pip install -e ".[dev]"
```

## Running Tests & Quality Gates

```bash
# Run full unit & integration test suite (stdlib unittest or pytest)
python -m unittest discover -s tests -v

# Lint and strict typecheck
ruff check src tests
mypy src/tokflame

# Dogfood tokflame against its own repository
tokflame check . --max-cold-tokens 8000 --min-score 90
```

---

## High-Impact Contribution Areas

### 1. Adding a New Diagnostic Rule (`TF00X`)
1. Copy the smallest rule module, `src/tokflame/rules/tf005_bloated_skill_frontmatter.py`, to `src/tokflame/rules/tf009_<what_it_finds>.py`. Each rule is one file with its thresholds as constants at the top and a `check(root, targets)` function that returns `Diagnostic`s.
2. Give it the next stable `rule_id`, a clear `Severity`, a `wasted_tokens` estimate you can explain, and a concrete one-sentence `remediation`.
3. Add its `RULE` to `RULES` in `src/tokflame/rules/__init__.py`.
4. Add positive and negative unit tests in `tests/test_scanner_and_diagnostics.py`.
5. Document the rule in `docs/usage.md` and `README.md`.

### 1b. Adding a Model Price or an Agent's File Path
No Python needed:
- Prices and context windows: `src/tokflame/data/models.toml`. Link the provider's pricing page in the PR.
- Which agent reads which file (rule files, skill folders, MCP configs): `src/tokflame/data/agents.toml`. Link the agent's documentation for the path, and add a case to `tests/test_agent_coverage.py`.

### 2. Adding a New Agent Transcript Format
1. Extend `_normalize_records_to_turns` in `src/tokflame/cache_sim.py` to normalize the agent's JSONL log into ordered `PromptBlock` items (`system`, `tools`, `user`, `assistant`, `tool_result`, `image`).
2. Add synthetic (non-private!) fixture lines in `tests/test_cache_simulator.py`.

### 3. Submitting a Pull Request
- Keep each PR focused on a single rule, parser, or renderer improvement.
- Follow Conventional Commit prefixes (`feat:`, `fix:`, `docs:`, `test:`, `ci:`).
