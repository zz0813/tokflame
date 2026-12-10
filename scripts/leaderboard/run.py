"""Measure pinned MCP servers and generate leaderboard JSON and Markdown artifacts."""

from __future__ import annotations

import argparse
import json
import os
import platform
import sys
import tempfile
import unicodedata
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import tokflame
from tokflame.probe import ProbeResult, probe_server
from tokflame.tokenizer import DEFAULT_MODEL, get_model_profile

_REQUIRED_STR_KEYS: tuple[str, ...] = ("name", "package", "version", "ecosystem")
_VALID_ECOSYSTEMS: frozenset[str] = frozenset({"npm", "pypi", "local"})
_FINDING_RULES: tuple[str, ...] = ("TF001", "TF004", "TF006")
_TOP_LEVEL_KEYS: frozenset[str] = frozenset(
    {"generated_at", "tokflame_version", "model", "runner", "servers"}
)
_RUNNER_KEYS: frozenset[str] = frozenset({"os", "python"})
_SERVER_ROW_KEYS: frozenset[str] = frozenset(
    {
        "name",
        "package",
        "version",
        "ecosystem",
        "command",
        "notes",
        "ok",
        "error",
        "tool_count",
        "schema_tokens",
        "tokens_per_tool",
        "top_tools",
        "findings",
    }
)
_TOP_TOOL_KEYS: frozenset[str] = frozenset({"name", "tokens"})
_FINDING_KEYS: frozenset[str] = frozenset(_FINDING_RULES)
_ROW_STR_FIELDS: tuple[str, ...] = ("name", "package", "version", "ecosystem", "notes")
_ROW_INT_FIELDS: tuple[str, ...] = ("tool_count", "schema_tokens", "tokens_per_tool")
_MAX_SERVERS = 200
_MAX_COMMAND_ARGS = 30
_MAX_TOP_TOOLS = 5
_MAX_TOKEN_METRIC = 10**8
_MAX_FINDING_COUNT = 10**6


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
    if ecosystem == "npm":
        expected = ["npx", "-y", f"{package}@{version}"]
        if cmd[:3] != expected:
            return f"npm command must start with {expected!r}"
    elif ecosystem == "pypi":
        expected = ["uvx", "--from", f"{package}=={version}"]
        if cmd[:3] != expected:
            return f"pypi command must start with {expected!r}"
    elif ecosystem == "local":
        if package != "tokflame" or cmd[1:3] != ["-m", "tokflame"]:
            return (
                "local entry must use package 'tokflame' with command "
                "[<python>, '-m', 'tokflame', ...]"
            )

    return None


def _is_bounded_str(value: Any, *, max_len: int) -> bool:
    return isinstance(value, str) and len(value) <= max_len


def _is_bounded_int(value: Any, *, max_val: int) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= max_val


def _check_exact_keys(
    obj: dict[str, Any],
    expected: frozenset[str],
    prefix: str,
    errors: list[str],
) -> None:
    actual = set(obj.keys())
    missing = sorted(expected - actual)
    extra = sorted(actual - expected)
    if missing:
        errors.append(f"{prefix}: missing required key(s): {', '.join(missing)}")
    if extra:
        errors.append(f"{prefix}: unknown key(s): {', '.join(extra)}")


def _validate_server_row(
    row: Any,
    idx: int,
    manifest_by_name: dict[str, dict[str, Any]],
    seen_names: set[str],
    errors: list[str],
) -> None:
    prefix = f"servers[{idx}]"
    if not isinstance(row, dict):
        errors.append(f"{prefix}: expected an object")
        return

    _check_exact_keys(row, _SERVER_ROW_KEYS, prefix, errors)

    for key in _ROW_STR_FIELDS:
        if key in row and not _is_bounded_str(row[key], max_len=500):
            errors.append(f"{prefix}.{key}: expected string of at most 500 characters")

    if "command" in row:
        cmd = row["command"]
        if (
            not isinstance(cmd, list)
            or len(cmd) > _MAX_COMMAND_ARGS
            or not all(_is_bounded_str(arg, max_len=300) for arg in cmd)
        ):
            errors.append(
                f"{prefix}.command: expected list of at most {_MAX_COMMAND_ARGS} strings "
                "(each at most 300 characters)"
            )

    if "ok" in row and not isinstance(row["ok"], bool):
        errors.append(f"{prefix}.ok: expected boolean")

    if "error" in row and not _is_bounded_str(row["error"], max_len=4000):
        errors.append(f"{prefix}.error: expected string of at most 4000 characters")

    for key in _ROW_INT_FIELDS:
        if key in row and not _is_bounded_int(row[key], max_val=_MAX_TOKEN_METRIC):
            errors.append(f"{prefix}.{key}: expected integer in 0..{_MAX_TOKEN_METRIC}")

    if "top_tools" in row:
        top_tools = row["top_tools"]
        if not isinstance(top_tools, list) or len(top_tools) > _MAX_TOP_TOOLS:
            errors.append(f"{prefix}.top_tools: expected list of at most {_MAX_TOP_TOOLS} items")
        else:
            for t_idx, tool in enumerate(top_tools):
                t_prefix = f"{prefix}.top_tools[{t_idx}]"
                if not isinstance(tool, dict):
                    errors.append(f"{t_prefix}: expected an object")
                    continue
                _check_exact_keys(tool, _TOP_TOOL_KEYS, t_prefix, errors)
                if "name" in tool and not _is_bounded_str(tool["name"], max_len=300):
                    errors.append(f"{t_prefix}.name: expected string of at most 300 characters")
                if "tokens" in tool and not _is_bounded_int(
                    tool["tokens"], max_val=_MAX_TOKEN_METRIC
                ):
                    errors.append(
                        f"{t_prefix}.tokens: expected integer in 0..{_MAX_TOKEN_METRIC}"
                    )

    if "findings" in row:
        findings = row["findings"]
        if not isinstance(findings, dict):
            errors.append(f"{prefix}.findings: expected an object")
        else:
            _check_exact_keys(findings, _FINDING_KEYS, f"{prefix}.findings", errors)
            for rule in _FINDING_RULES:
                if rule in findings and not _is_bounded_int(
                    findings[rule], max_val=_MAX_FINDING_COUNT
                ):
                    errors.append(
                        f"{prefix}.findings.{rule}: expected integer in 0..{_MAX_FINDING_COUNT}"
                    )

    row_name = row.get("name")
    if isinstance(row_name, str):
        if row_name in seen_names:
            errors.append(f"{prefix}: duplicate server name '{row_name}'")
        else:
            seen_names.add(row_name)

        manifest_entry = manifest_by_name.get(row_name)
        if manifest_entry is None:
            errors.append(f"{prefix}: server '{row_name}' is not in servers manifest")
        else:
            for field in ("package", "version", "ecosystem", "command"):
                if row.get(field) != manifest_entry.get(field):
                    errors.append(
                        f"{prefix}.{field}: does not match manifest entry for '{row_name}'"
                    )


def validate_payload(data: Any, servers: list[dict[str, Any]]) -> list[str]:
    """Validate a measured leaderboard JSON payload against schema and manifest rules."""
    errors: list[str] = []
    if not isinstance(data, dict):
        return ["payload must be a JSON object"]

    _check_exact_keys(data, _TOP_LEVEL_KEYS, "payload", errors)

    if "generated_at" in data and not _is_bounded_str(data["generated_at"], max_len=40):
        errors.append("payload.generated_at: expected string of at most 40 characters")
    if "tokflame_version" in data and not _is_bounded_str(data["tokflame_version"], max_len=40):
        errors.append("payload.tokflame_version: expected string of at most 40 characters")
    if "model" in data and not _is_bounded_str(data["model"], max_len=80):
        errors.append("payload.model: expected string of at most 80 characters")

    if "runner" in data:
        runner = data["runner"]
        if not isinstance(runner, dict):
            errors.append("payload.runner: expected an object")
        else:
            _check_exact_keys(runner, _RUNNER_KEYS, "payload.runner", errors)
            if "os" in runner and not _is_bounded_str(runner["os"], max_len=200):
                errors.append("payload.runner.os: expected string of at most 200 characters")
            if "python" in runner and not _is_bounded_str(runner["python"], max_len=40):
                errors.append("payload.runner.python: expected string of at most 40 characters")

    manifest_by_name: dict[str, dict[str, Any]] = {
        entry["name"]: entry for entry in servers if isinstance(entry.get("name"), str)
    }

    if "servers" in data:
        raw_servers = data["servers"]
        if not isinstance(raw_servers, list) or len(raw_servers) > _MAX_SERVERS:
            errors.append(f"payload.servers: expected list of at most {_MAX_SERVERS} items")
        else:
            seen_names: set[str] = set()
            for idx, row in enumerate(raw_servers):
                _validate_server_row(row, idx, manifest_by_name, seen_names, errors)

    return errors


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


def _rebuild_payload(data: dict[str, Any]) -> dict[str, Any]:
    rows: list[dict[str, Any]] = []
    for row in data["servers"]:
        rows.append(
            {
                "name": str(row["name"]),
                "package": str(row["package"]),
                "version": str(row["version"]),
                "ecosystem": str(row["ecosystem"]),
                "command": [str(arg) for arg in row["command"]],
                "notes": str(row["notes"]),
                "ok": bool(row["ok"]),
                "error": str(row["error"]),
                "tool_count": int(row["tool_count"]),
                "schema_tokens": int(row["schema_tokens"]),
                "tokens_per_tool": int(row["tokens_per_tool"]),
                "top_tools": [
                    {"name": str(tool["name"]), "tokens": int(tool["tokens"])}
                    for tool in row["top_tools"]
                ],
                "findings": {rule: int(row["findings"][rule]) for rule in _FINDING_RULES},
            }
        )
    rows.sort(key=_row_sort_key)
    return {
        "generated_at": str(data["generated_at"]),
        "tokflame_version": str(data["tokflame_version"]),
        "model": str(data["model"]),
        "runner": {
            "os": str(data["runner"]["os"]),
            "python": str(data["runner"]["python"]),
        },
        "servers": rows,
    }


def _strip_controls(text: str) -> str:
    # Keep common ASCII whitespace as word separators while dropping all Cc/Cf control characters
    cleaned = "".join(
        " " if ch in "\r\n\t" else ch
        for ch in text
        if ch in "\r\n\t" or unicodedata.category(ch) not in ("Cc", "Cf")
    )
    return " ".join(cleaned.split())


def _md_cell(value: object) -> str:
    text = _strip_controls(str(value))
    if len(text) > 160:
        text = text[:157] + "..."
    for ch in "\\|[]<>`*_":
        text = text.replace(ch, "\\" + ch)
    return text


def _md_error_cell(value: object) -> str:
    # Code spans prevent autolinks, @mentions, math, and raw HTML in untrusted error text
    text = _strip_controls(str(value)) or "failed"
    if len(text) > 160:
        text = text[:157] + "..."
    text = text.replace("`", "'").replace("|", r"\|")
    return f"`{text}`"


def render_markdown(data: dict[str, Any]) -> str:
    """Render the leaderboard Markdown document from measured JSON data."""
    generated_at = _strip_controls(str(data.get("generated_at", ""))).replace("`", "'")
    version = _strip_controls(str(data.get("tokflame_version", ""))).replace("`", "'")
    model = _strip_controls(str(data.get("model", ""))).replace("`", "'")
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
            status_cell = _md_error_cell(row.get("error") or "failed")
            lines.append(
                f"| — | {name_cell} | {pkg_cell} | — | — | — | — | — | {status_cell} |"
            )

    lines.extend(
        [
            "",
            "## Methodology",
            "",
            "- Measurements run on an isolated GitHub-hosted runner with read-only permissions.",
            "- Servers run with a minimal environment allowlist and an empty temporary working "
            "directory; the published table is re-rendered from validated JSON by a separate job.",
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
            "Automated measurements are driven by `.github/workflows/leaderboard.yml`; "
            "to run it in a fork, enable *Settings > Actions > General > Allow GitHub "
            "Actions to create and approve pull requests*. Locally, "
            "`run.py measure --only-local` measures only tokflame itself.",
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


def _comparable_payload(data: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in data.items() if k not in ("generated_at", "runner")}


def _load_existing_json(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    try:
        loaded: Any = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError):
        return None
    return loaded if isinstance(loaded, dict) else None


def _write_github_output(*, changed: bool) -> None:
    gh_output = os.environ.get("GITHUB_OUTPUT")
    if not gh_output:
        return
    with Path(gh_output).open("a", encoding="utf-8") as fh:
        fh.write(f"changed={'true' if changed else 'false'}\n")


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Probe pinned MCP servers and publish leaderboard JSON and Markdown reports."
    )
    subparsers = parser.add_subparsers(dest="subcommand", required=True)

    measure_p = subparsers.add_parser(
        "measure",
        help="Probe pinned MCP servers and write leaderboard JSON.",
    )
    measure_p.add_argument(
        "--servers",
        default="scripts/leaderboard/servers.json",
        help="Path to servers.json manifest.",
    )
    measure_p.add_argument(
        "--out-json",
        default="docs/leaderboard.json",
        help="Output path for leaderboard JSON.",
    )
    measure_p.add_argument(
        "--timeout",
        type=float,
        default=120.0,
        help="Per-server probe timeout in seconds (default: 120).",
    )
    measure_p.add_argument(
        "--model",
        default=DEFAULT_MODEL,
        help=f"tokflame model profile (default: {DEFAULT_MODEL}).",
    )
    measure_p.add_argument(
        "--only-local",
        action="store_true",
        help="Probe only ecosystem='local' entries (required outside GitHub Actions).",
    )

    publish_p = subparsers.add_parser(
        "publish",
        help="Validate a measured JSON artifact and render leaderboard outputs.",
    )
    publish_p.add_argument(
        "--in",
        dest="in_json",
        required=True,
        help="Input leaderboard JSON artifact produced by 'measure'.",
    )
    publish_p.add_argument(
        "--servers",
        default="scripts/leaderboard/servers.json",
        help="Path to servers.json manifest.",
    )
    publish_p.add_argument(
        "--out-json",
        default="docs/leaderboard.json",
        help="Output path for leaderboard JSON.",
    )
    publish_p.add_argument(
        "--out-md",
        default="docs/leaderboard.md",
        help="Output path for leaderboard Markdown.",
    )
    return parser


def _cmd_measure(args: argparse.Namespace) -> int:
    if os.environ.get("GITHUB_ACTIONS") != "true" and not args.only_local:
        print(
            "error: refusing to run outside GitHub Actions (set GITHUB_ACTIONS=true or pass "
            "--only-local for local verification).",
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
    seen_names: set[str] = set()
    for idx, entry in enumerate(entries):
        err = validate_entry(entry)
        if err is not None:
            label = entry.get("name", f"index {idx}")
            validation_errors.append(f"entry '{label}': {err}")
            continue
        name = str(entry["name"])
        if name in seen_names:
            validation_errors.append(f"entry '{name}': duplicate server name")
        seen_names.add(name)
    if validation_errors:
        for msg in validation_errors:
            print(f"error: {msg}", file=sys.stderr)
        return 2

    selected = [e for e in entries if e["ecosystem"] == "local"] if args.only_local else entries
    rows: list[dict[str, Any]] = []
    for entry in selected:
        # Third-party servers get a minimal env and an empty cwd; tokflame itself may need
        # PYTHONPATH or a virtualenv to import, so the local entry keeps the caller's environment
        third_party = entry["ecosystem"] != "local"
        with tempfile.TemporaryDirectory() as tmp_cwd:
            result = probe_server(
                entry["command"],
                name=entry["name"],
                env=entry.get("env"),
                timeout_sec=args.timeout,
                model_name=model_profile.name,
                inherit_env=not third_party,
                cwd=Path(tmp_cwd) if third_party else None,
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
    out_json.parent.mkdir(parents=True, exist_ok=True)
    out_json.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    ok_count = sum(1 for row in rows if row["ok"])
    fail_count = len(rows) - ok_count
    if ok_count == 0:
        print("error: no server probed successfully", file=sys.stderr)
        return 3

    print(f"Probed {len(rows)} server(s): {ok_count} ok, {fail_count} failed.")
    return 0


def _cmd_publish(args: argparse.Namespace) -> int:
    try:
        servers = load_servers(args.servers)
    except (OSError, json.JSONDecodeError, ValueError) as exc:
        print(f"error loading servers manifest: {exc}", file=sys.stderr)
        return 2

    try:
        raw_data: Any = json.loads(Path(args.in_json).read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError) as exc:
        print(f"error loading input artifact: {exc}", file=sys.stderr)
        return 2

    errors = validate_payload(raw_data, servers)
    if errors:
        for msg in errors:
            print(f"error: {msg}", file=sys.stderr)
        return 2

    assert isinstance(raw_data, dict)
    rebuilt = _rebuild_payload(raw_data)

    ok_count = sum(1 for row in rebuilt["servers"] if row["ok"])
    if ok_count == 0:
        print("error: no server probed successfully", file=sys.stderr)
        return 3

    out_json = Path(args.out_json)
    out_md = Path(args.out_md)
    existing = _load_existing_json(out_json)
    changed = existing is None or _comparable_payload(existing) != _comparable_payload(rebuilt)

    if not changed:
        print("Leaderboard unchanged.")
        _write_github_output(changed=False)
        return 0

    out_json.parent.mkdir(parents=True, exist_ok=True)
    out_md.parent.mkdir(parents=True, exist_ok=True)
    out_json.write_text(json.dumps(rebuilt, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    out_md.write_text(render_markdown(rebuilt), encoding="utf-8")
    _write_github_output(changed=True)

    fail_count = len(rebuilt["servers"]) - ok_count
    print(f"Published leaderboard: {ok_count} ok, {fail_count} failed.")
    return 0


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint for the leaderboard measurement and publish runner."""
    parser = _build_parser()
    args = parser.parse_args(argv)
    if args.subcommand == "measure":
        return _cmd_measure(args)
    if args.subcommand == "publish":
        return _cmd_publish(args)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
