"""Measure pinned MCP servers and generate leaderboard JSON and Markdown artifacts."""

from __future__ import annotations

import argparse
import json
import os
import platform
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import tokflame
from tokflame.probe import ProbeResult, probe_server
from tokflame.tokenizer import DEFAULT_MODEL, get_model_profile

_REQUIRED_STR_KEYS: tuple[str, ...] = ("name", "package", "version", "ecosystem")
_VALID_ECOSYSTEMS: frozenset[str] = frozenset({"npm", "pypi", "local"})
_FINDING_RULES: tuple[str, ...] = ("TF001", "TF004", "TF006")


def load_servers(path: Path | str) -> list[dict[str, Any]]:
    """Load the server definitions list from a leaderboard JSON manifest."""
    raw_text = Path(path).read_text(encoding="utf-8-sig")
    payload: Any = json.loads(raw_text)
    if not isinstance(payload, dict) or not isinstance(payload.get("servers"), list):
        raise ValueError(f"Invalid servers manifest '{path}': expected an object with 'servers'")
    entries: list[dict[str, Any]] = []
    for idx, item in enumerate(payload["servers"]):
        if not isinstance(item, dict):
            raise ValueError(f"Invalid server entry at index {idx}: expected an object")
        entries.append(item)
    return entries


def validate_entry(entry: dict[str, Any]) -> str | None:
    """Validate required fields and version-pinning rules for one server entry."""
    for key in _REQUIRED_STR_KEYS:
        val = entry.get(key)
        if not isinstance(val, str) or not val.strip():
            return f"missing or invalid '{key}' (expected non-empty string)"

    cmd = entry.get("command")
    if not isinstance(cmd, list) or not cmd or not all(isinstance(arg, str) and arg for arg in cmd):
        return "missing or invalid 'command' (expected non-empty list of strings)"

    env = entry.get("env")
    if env is not None:
        if not isinstance(env, dict) or not all(
            isinstance(k, str) and isinstance(v, str) for k, v in env.items()
        ):
            return "invalid 'env' (expected object mapping strings to strings)"

    ecosystem = str(entry["ecosystem"])
    if ecosystem not in _VALID_ECOSYSTEMS:
        valid = ", ".join(sorted(_VALID_ECOSYSTEMS))
        return f"invalid ecosystem '{ecosystem}' (expected one of: {valid})"

    package = str(entry["package"])
    version = str(entry["version"])
    args = cmd[1:]
    if ecosystem == "npm":
        pinned = f"{package}@{version}"
        if pinned not in args:
            return f"npm command must include pinned package argument '{pinned}'"
    elif ecosystem == "pypi":
        pinned = f"{package}=={version}"
        if pinned not in args:
            return f"pypi command must include pinned package argument '{pinned}'"

    return None


def _row_sort_key(row: dict[str, Any]) -> tuple[int, int, str]:
    ok = bool(row.get("ok"))
    tokens = int(row.get("schema_tokens", 0)) if ok else 0
    return (0 if ok else 1, -tokens, str(row.get("name", "")))


def _build_server_row(entry: dict[str, Any], result: ProbeResult) -> dict[str, Any]:
    tokens_per_tool = (
        round(result.schema_tokens / result.tool_count) if result.tool_count > 0 else 0
    )
    counts = {rule: 0 for rule in _FINDING_RULES}
    for diag in result.diagnostics:
        if diag.rule_id in counts:
            counts[diag.rule_id] += 1

    return {
        "name": str(entry["name"]),
        "package": str(entry["package"]),
        "version": str(entry["version"]),
        "ecosystem": str(entry["ecosystem"]),
        "command": list(entry["command"]),
        "notes": str(entry.get("notes") or ""),
        "ok": result.ok,
        "error": result.error,
        "tool_count": result.tool_count,
        "schema_tokens": result.schema_tokens,
        "tokens_per_tool": tokens_per_tool,
        "top_tools": [
            {"name": tool_name, "tokens": tokens} for tool_name, tokens in result.tools[:5]
        ],
        "findings": counts,
    }


def _md_cell(value: object) -> str:
    # Error text comes from third-party stderr: keep it short and inert in Markdown
    text = " ".join(str(value).split())
    if len(text) > 160:
        text = text[:157] + "..."
    for ch in "\\|[]<>`*_":
        text = text.replace(ch, "\\" + ch)
    return text


def render_markdown(data: dict[str, Any]) -> str:
    """Render the leaderboard Markdown document from measured JSON data."""
    generated_at = str(data.get("generated_at", ""))
    version = str(data.get("tokflame_version", ""))
    model = str(data.get("model", ""))
    raw_servers = data.get("servers", [])
    servers = sorted(
        [s for s in raw_servers if isinstance(s, dict)],
        key=_row_sort_key,
    )

    lines: list[str] = [
        "# MCP Server Schema Leaderboard",
        "",
        (
            "This leaderboard measures the eager `tools/list` schema token footprint that an AI "
            "coding agent loads into its context window before turn 1 for each listed MCP server. "
            "It is a factual size and schema-diagnostic measurement, not a quality ranking."
        ),
        "",
        f"Generated: `{generated_at}` | tokflame `v{version}` | Model: `{model}`",
        "",
        (
            "| # | Server | Package@version | Tools | Schema tokens "
            "| Tokens/tool | TF004 | TF006 | Status |"
        ),
        "| ---: | --- | --- | ---: | ---: | ---: | ---: | ---: | --- |",
    ]

    rank = 0
    for row in servers:
        name_cell = _md_cell(row.get("name", ""))
        pkg_cell = _md_cell(f"{row.get('package', '')}@{row.get('version', '')}")
        if row.get("ok"):
            rank += 1
            findings = row.get("findings") or {}
            tf004 = int(findings.get("TF004", 0)) if isinstance(findings, dict) else 0
            tf006 = int(findings.get("TF006", 0)) if isinstance(findings, dict) else 0
            lines.append(
                f"| {rank} | {name_cell} | {pkg_cell} | {int(row.get('tool_count', 0))} "
                f"| {int(row.get('schema_tokens', 0)):,} | {int(row.get('tokens_per_tool', 0)):,} "
                f"| {tf004} | {tf006} | ok |"
            )
        else:
            status_cell = _md_cell(row.get("error") or "failed")
            lines.append(
                f"| — | {name_cell} | {pkg_cell} | — | — | — | — | — | {status_cell} |"
            )

    lines.extend(
        [
            "",
            "## Methodology",
            "",
            "- Runs on an isolated GitHub-hosted runner with read-only permissions and no secrets.",
            "- Each server receives only `initialize`, `notifications/initialized`, and "
            "`tools/list`; no tools are ever called.",
            "- Package versions are pinned explicitly in `scripts/leaderboard/servers.json`.",
            "- Token counts come from `tokflame`'s offline token estimator (estimates, not vendor "
            "tokenizer counts).",
            "- Diagnostic rule meanings:",
            "  - `TF001`: Eager MCP server schema footprint exceeds size thresholds "
            "(warning >= 2,500 tokens, error >= 5,000 tokens).",
            "  - `TF004`: Collection or search tool exposes no pagination/truncation parameter "
            "(e.g. `limit`, `maxChars`, `cursor`).",
            "  - `TF006`: Hidden Unicode/bidi control characters or suspected prompt-injection "
            "directives in tool schemas.",
            "",
            "## Reproduce",
            "",
            "Install `tokflame` and probe any pinned package directly:",
            "",
            "```bash",
            "pip install tokflame",
            "tokflame probe -- npx -y <package>@<version>",
            "```",
            "",
            "Automated measurements are driven by `.github/workflows/leaderboard.yml`.",
            "",
            "## Corrections & opt-out",
            "",
            "Maintainers can open an issue or submit a PR editing "
            "`scripts/leaderboard/servers.json` to bump to a newer version, fix a launch command "
            "or environment variable, or ask to be removed. Removal requests are honored without "
            "discussion.",
            "",
        ]
    )
    return "\n".join(lines)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Probe pinned MCP servers and write leaderboard JSON and Markdown reports."
    )
    parser.add_argument(
        "--servers",
        default="scripts/leaderboard/servers.json",
        help="Path to servers.json manifest.",
    )
    parser.add_argument(
        "--out-json",
        default="docs/leaderboard.json",
        help="Output path for leaderboard JSON.",
    )
    parser.add_argument(
        "--out-md",
        default="docs/leaderboard.md",
        help="Output path for leaderboard Markdown.",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=120.0,
        help="Per-server probe timeout in seconds (default: 120).",
    )
    parser.add_argument(
        "--model",
        default=DEFAULT_MODEL,
        help=f"tokflame model profile (default: {DEFAULT_MODEL}).",
    )
    parser.add_argument(
        "--allow-local",
        action="store_true",
        help="Allow running outside GitHub Actions (intended only for tokflame's own server).",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint for the leaderboard measurement runner."""
    parser = _build_parser()
    args = parser.parse_args(argv)

    if os.environ.get("GITHUB_ACTIONS") != "true" and not args.allow_local:
        print(
            "error: refusing to run outside GitHub Actions (set GITHUB_ACTIONS=true or pass "
            "--allow-local for local verification).",
            file=sys.stderr,
        )
        return 2

    try:
        model_profile = get_model_profile(args.model)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    try:
        entries = load_servers(args.servers)
    except (OSError, json.JSONDecodeError, ValueError) as exc:
        print(f"error loading servers manifest: {exc}", file=sys.stderr)
        return 2

    validation_errors: list[str] = []
    for idx, entry in enumerate(entries):
        err = validate_entry(entry)
        if err is not None:
            label = entry.get("name", f"index {idx}")
            validation_errors.append(f"entry '{label}': {err}")
    if validation_errors:
        for msg in validation_errors:
            print(f"error: {msg}", file=sys.stderr)
        return 2

    rows: list[dict[str, Any]] = []
    for entry in entries:
        result = probe_server(
            entry["command"],
            name=entry["name"],
            env=entry.get("env"),
            timeout_sec=args.timeout,
            model_name=model_profile.name,
        )
        rows.append(_build_server_row(entry, result))

    rows.sort(key=_row_sort_key)

    payload: dict[str, Any] = {
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z"),
        "tokflame_version": tokflame.__version__,
        "model": model_profile.name,
        "runner": {
            "os": platform.platform(),
            "python": platform.python_version(),
        },
        "servers": rows,
    }

    out_json = Path(args.out_json)
    out_md = Path(args.out_md)
    out_json.parent.mkdir(parents=True, exist_ok=True)
    out_md.parent.mkdir(parents=True, exist_ok=True)

    out_json.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    out_md.write_text(render_markdown(payload), encoding="utf-8")

    ok_count = sum(1 for row in rows if row["ok"])
    fail_count = len(rows) - ok_count
    print(f"Probed {len(rows)} server(s): {ok_count} ok, {fail_count} failed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
