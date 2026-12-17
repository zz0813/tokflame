"""Command-line interface for tokflame."""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import sys
from collections.abc import Sequence
from pathlib import Path

from tokflame import __version__
from tokflame.badge import (
    badge_color,
    badge_message,
    render_badge_svg,
    render_shields_json,
    shields_color,
)
from tokflame.cache_sim import analyze_trace_file, analyze_trace_lines
from tokflame.config import ConfigError, load_config
from tokflame.diagnostics import snapshot_filename
from tokflame.diffing import diff_snapshot_files
from tokflame.fix import (
    apply_edits,
    mcp_notes,
    plan_agents_md_fixes,
    render_plan_text,
    traverses_link,
)
from tokflame.fixtures import build_demo_trace_lines, build_demo_workspace_files
from tokflame.mcp_server import serve_stdio
from tokflame.models import ScanReport, Severity, TraceReport
from tokflame.probe import probe_server, render_probe_text
from tokflame.procs import group_mcp_processes, list_processes
from tokflame.rebuilds import (
    RebuildTimeline,
    find_rebuilds,
    read_claude_requests,
    render_rebuilds_text,
)
from tokflame.render import (
    render_diff_markdown,
    render_diff_text,
    render_flamegraph_svg,
    render_interactive_html,
    render_mcp_usage_text,
    render_scan_markdown,
    render_scan_sarif,
    render_scan_text,
    render_trace_text,
)
from tokflame.rules.tf001_eager_mcp_schema import WARNING_TOKENS as TF001_WARNING_TOKENS
from tokflame.scanner import (
    analyze_workspace_files,
    collect_workspace_files,
    list_mcp_servers,
    scan_workspace,
)
from tokflame.sessions import (
    SessionPricing,
    SessionUsage,
    build_codex_index,
    find_sessions,
    load_session,
    price_session,
    render_session_list_text,
    render_session_text,
    searched_locations,
)
from tokflame.tokenizer import (
    _MODEL_ALIASES,
    DEFAULT_MODEL,
    MODEL_PROFILES,
    get_model_profile,
    resolve_pricing_profile,
)

_SUBCOMMANDS = frozenset(
    {"demo", "scan", "trace", "check", "diff", "mcp", "mcp-ps", "badge", "probe", "snapshot", "fix"}
)


def _configure_utf8_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        reconf = getattr(stream, "reconfigure", None)
        if callable(reconf):
            with contextlib.suppress(Exception):
                reconf(encoding="utf-8", errors="replace")


def _should_use_color(no_color_flag: bool) -> bool:
    if no_color_flag or os.environ.get("NO_COLOR"):
        return False
    return bool(getattr(sys.stdout, "isatty", lambda: False)())


def _model_arg(value: str) -> str:
    try:
        return get_model_profile(value).name
    except ValueError as exc:
        aliases = ", ".join(sorted(_MODEL_ALIASES))
        raise argparse.ArgumentTypeError(f"{exc} (aliases: {aliases})") from exc


def _build_parser() -> argparse.ArgumentParser:
    model_choices = ", ".join(sorted(MODEL_PROFILES))
    model_aliases = ", ".join(sorted(_MODEL_ALIASES))
    sub_model_help = f"Target model profile or alias ({model_choices}; aliases: {model_aliases})."
    parser = argparse.ArgumentParser(
        prog="tokflame",
        description=(
            "Context-window & prompt-cache flamegraph profiler, MCP security scanner, "
            "and CI budget gate for AI coding agents (100% local, zero API keys)."
        ),
    )
    parser.add_argument("--version", action="version", version=f"tokflame {__version__}")
    parser.add_argument(
        "--demo",
        action="store_true",
        help="Run instant offline showcase with built-in multi-agent & prompt-cache fixtures.",
    )
    parser.add_argument(
        "--html",
        metavar="FILE",
        help="Write standalone interactive HTML flamegraph when used with --demo.",
    )
    parser.add_argument(
        "--svg",
        metavar="FILE",
        help="Write GitHub-embeddable vector SVG flamegraph when used with --demo.",
    )
    parser.add_argument(
        "--model",
        default=DEFAULT_MODEL,
        type=_model_arg,
        metavar="MODEL",
        help=(
            f"Target model context & pricing profile (default: {DEFAULT_MODEL}; "
            f"profiles: {model_choices}; aliases: {model_aliases})."
        ),
    )
    parser.add_argument("--no-color", action="store_true", help="Disable ANSI terminal colors.")

    # Subcommand copies of global flags use SUPPRESS defaults so `tokflame --model X scan`
    # keeps X instead of being overwritten by the subparser's own default.
    sub = parser.add_subparsers(dest="command")

    # tokflame demo
    p_demo = sub.add_parser("demo", help="Run full offline cold-start + prompt-cache demo.")
    p_demo.add_argument(
        "--model",
        default=argparse.SUPPRESS,
        type=_model_arg,
        metavar="MODEL",
        help=sub_model_help,
    )
    p_demo.add_argument("--format", default="text", choices=["text", "json", "markdown"])
    p_demo.add_argument("--html", metavar="FILE", default=argparse.SUPPRESS, help="Export interactive HTML flamegraph.")
    p_demo.add_argument("--svg", metavar="FILE", default=argparse.SUPPRESS, help="Export vector SVG flamegraph.")
    p_demo.add_argument("--out", metavar="FILE", help="Write formatted report output to file.")
    p_demo.add_argument("--no-color", action="store_true", default=argparse.SUPPRESS)

    # tokflame scan [PATH]
    p_scan = sub.add_parser("scan", help="Profile workspace rules, skills, and MCP tool schemas.")
    p_scan.add_argument("path", nargs="?", default=".", help="Workspace directory (default: .)")
    p_scan.add_argument("--demo", action="store_true", help="Scan built-in demo workspace fixture.")
    p_scan.add_argument(
        "--model",
        default=argparse.SUPPRESS,
        type=_model_arg,
        metavar="MODEL",
        help=sub_model_help,
    )
    p_scan.add_argument(
        "--probe-mcp",
        action="store_true",
        help="Spawn configured stdio MCP servers to query live `tools/list` schemas.",
    )
    p_scan.add_argument("--format", default="text", choices=["text", "json", "markdown", "sarif"])
    p_scan.add_argument("--out", metavar="FILE", help="Write formatted report output to file.")
    p_scan.add_argument("--html", metavar="FILE", default=argparse.SUPPRESS, help="Export interactive HTML flamegraph.")
    p_scan.add_argument("--svg", metavar="FILE", default=argparse.SUPPRESS, help="Export vector SVG flamegraph.")
    p_scan.add_argument("--no-color", action="store_true", default=argparse.SUPPRESS)

    # tokflame trace [TRACE.jsonl]
    p_trace = sub.add_parser(
        "trace",
        help="Simulate prefix KV-cache hit rate and locate cache busts on a JSONL transcript.",
    )
    p_trace.add_argument("trace_path", nargs="?", help="Path to session JSONL transcript.")
    p_trace.add_argument("--demo", action="store_true", help="Analyze built-in 8-turn demo trace.")
    p_trace.add_argument(
        "--latest",
        action="store_true",
        help="Real usage of the newest Claude Code / Codex session for the current directory.",
    )
    p_trace.add_argument(
        "--list", action="store_true", help="Real usage of recent sessions for this directory."
    )
    p_trace.add_argument("-n", "--limit", type=int, default=10, help="Sessions for --list (default: 10).")
    p_trace.add_argument("--agent", default="auto", choices=["auto", "claude-code", "codex"])
    p_trace.add_argument(
        "--model",
        default=argparse.SUPPRESS,
        type=_model_arg,
        metavar="MODEL",
        help=sub_model_help,
    )
    p_trace.add_argument("--format", default="text", choices=["text", "json"])
    p_trace.add_argument("--out", metavar="FILE", help="Write report output to file.")
    p_trace.add_argument("--html", metavar="FILE", default=argparse.SUPPRESS, help="Export interactive HTML report.")
    p_trace.add_argument("--no-color", action="store_true", default=argparse.SUPPRESS)

    # tokflame check [PATH] (CI budget & security gate)
    p_check = sub.add_parser("check", help="Enforce context token budget, score, and security rules in CI.")
    p_check.add_argument("path", nargs="?", default=".", help="Workspace directory (default: .)")
    p_check.add_argument("--demo", action="store_true", help="Run CI gate against demo fixture.")
    p_check.add_argument(
        "--clean-demo",
        action="store_true",
        help="Run CI gate against a clean, well-optimized demo fixture (passes gate).",
    )
    p_check.add_argument(
        "--model",
        default=argparse.SUPPRESS,
        type=_model_arg,
        metavar="MODEL",
        help=sub_model_help,
    )
    p_check.add_argument("--probe-mcp", action="store_true")
    p_check.add_argument(
        "--max-cold-tokens",
        type=int,
        default=15_000,
        help="Maximum allowed eager cold-start tokens (default: 15000).",
    )
    p_check.add_argument(
        "--min-score",
        type=int,
        default=80,
        help="Minimum passing health score 0-100 (default: 80).",
    )
    p_check.add_argument(
        "--fail-on",
        default="error",
        choices=["error", "warning", "none"],
        help="Fail when diagnostics at or above this severity exist (default: error).",
    )
    p_check.add_argument("--format", default="text", choices=["text", "json", "markdown", "sarif"])
    p_check.add_argument("--out", metavar="FILE", help="Write report output to file.")
    p_check.add_argument(
        "--github-summary",
        action="store_true",
        help="Append Markdown report to $GITHUB_STEP_SUMMARY if set.",
    )
    p_check.add_argument("--no-color", action="store_true", default=argparse.SUPPRESS)

    # tokflame diff BASE.json HEAD.json
    p_diff = sub.add_parser("diff", help="Compare two saved tokflame scan JSON snapshots.")
    p_diff.add_argument("base", help="Base scan JSON path.")
    p_diff.add_argument("head", help="Head scan JSON path.")
    p_diff.add_argument(
        "--max-delta-tokens",
        type=int,
        default=None,
        help="Fail with exit code 1 if cold-start tokens increased by more than this amount.",
    )
    p_diff.add_argument("--format", default="text", choices=["text", "json", "markdown"])

    # tokflame mcp
    sub.add_parser("mcp", help="Start stdio JSON-RPC 2.0 MCP server for coding agents.")

    # tokflame badge [PATH]
    p_badge = sub.add_parser("badge", help="Write a README badge (SVG or shields.io endpoint JSON).")
    p_badge.add_argument("path", nargs="?", default=".", help="Workspace directory (default: .)")
    p_badge.add_argument("--demo", action="store_true", help="Badge for the built-in demo workspace.")
    p_badge.add_argument(
        "--model",
        default=argparse.SUPPRESS,
        type=_model_arg,
        metavar="MODEL",
        help=sub_model_help,
    )
    p_badge.add_argument(
        "--probe-mcp",
        action="store_true",
        help="Spawn configured stdio MCP servers to query live `tools/list` schemas.",
    )
    p_badge.add_argument("--label", default="context", help="Left-hand label (default: context).")
    p_badge.add_argument("--format", default="svg", choices=["svg", "shields-json"])
    p_badge.add_argument("--out", metavar="FILE", help="Write badge to file (default: stdout).")

    # tokflame probe -- <cmd...>
    p_probe = sub.add_parser(
        "probe",
        help="Start one stdio MCP server, read tools/list, report schema tokens and findings.",
    )
    p_probe.add_argument("--name", help="Server label (default: derived from the command).")
    p_probe.add_argument("--timeout", type=float, default=30.0, help="Seconds (default: 30).")
    p_probe.add_argument(
        "--model",
        default=argparse.SUPPRESS,
        type=_model_arg,
        metavar="MODEL",
        help=sub_model_help,
    )
    p_probe.add_argument("--format", default="text", choices=["text", "json"])
    p_probe.add_argument("server_cmd", nargs=argparse.REMAINDER, help="-- <command> [args...]")

    # tokflame mcp-ps (local runtime cost of MCP servers across agent sessions)
    p_ps = sub.add_parser(
        "mcp-ps",
        help="Measure running MCP server processes per agent session (memory, instances).",
    )
    p_ps.add_argument("--format", default="text", choices=["text", "json"])
    p_ps.add_argument("--top", type=int, default=20, help="Rows to show in text output (default: 20).")

    for workspace_parser in (p_scan, p_check, p_badge):
        workspace_parser.add_argument(
            "--probe-timeout",
            type=float,
            default=30.0,
            metavar="SEC",
            help="Seconds to wait for each server with --probe-mcp (default: 30).",
        )
        workspace_parser.add_argument(
            "--config",
            metavar="FILE",
            help="Config file (default: .tokflame.toml, else [tool.tokflame] in pyproject.toml).",
        )

    # tokflame snapshot [PATH]
    p_snap = sub.add_parser(
        "snapshot",
        help="Start configured stdio MCP servers and save their tools/list under .tokflame/mcp/.",
    )
    p_snap.add_argument("path", nargs="?", default=".", help="Workspace directory (default: .)")
    p_snap.add_argument(
        "--server",
        action="append",
        metavar="NAME",
        help="Only this server (repeatable). Default: every stdio server in the workspace configs.",
    )
    p_snap.add_argument(
        "--out-dir",
        default=".tokflame/mcp",
        help="Folder for snapshots, relative to the workspace (default: .tokflame/mcp).",
    )
    p_snap.add_argument("--timeout", type=float, default=30.0, help="Seconds per server (default: 30).")

    # tokflame fix [PATH]
    p_fix = sub.add_parser(
        "fix",
        help="Show (or apply) edits that make AGENTS.md the single source of agent instructions.",
    )
    p_fix.add_argument("path", nargs="?", default=".", help="Workspace directory (default: .)")
    p_fix.add_argument("--demo", action="store_true", help="Show the edits for the demo workspace.")
    fix_mode = p_fix.add_mutually_exclusive_group()
    fix_mode.add_argument(
        "--dry-run", action="store_true", help="Print the edits as a diff (the default)."
    )
    fix_mode.add_argument("--write", action="store_true", help="Apply the edits to the files.")
    p_fix.add_argument("--out", metavar="FILE", help="Write the diff to a file.")

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entrypoint returning process exit status."""
    _configure_utf8_stdio()
    raw_args = list(sys.argv[1:] if argv is None else argv)

    # Ergonomic default: `tokflame` with zero args or path arg defaults to `scan`
    if not raw_args:
        raw_args = ["scan", "."]
    else:
        pos = _first_positional_index(raw_args)
        if pos is not None and raw_args[pos] not in _SUBCOMMANDS:
            raw_args = [*raw_args[:pos], "scan", *raw_args[pos:]]

    parser = _build_parser()
    args = parser.parse_args(raw_args)
    args.model_explicit = any(t == "--model" or t.startswith("--model=") for t in raw_args)

    if args.command == "mcp":
        return serve_stdio()

    if args.command == "demo" or (getattr(args, "demo", False) and args.command is None):
        return _cmd_demo(args)

    if args.command == "scan":
        return _cmd_scan(args)

    if args.command == "trace":
        return _cmd_trace(args)

    if args.command == "check":
        return _cmd_check(args)

    if args.command == "diff":
        return _cmd_diff(args)

    if args.command == "mcp-ps":
        return _cmd_mcp_ps(args)

    if args.command == "badge":
        return _cmd_badge(args)

    if args.command == "probe":
        return _cmd_probe(args)

    if args.command == "snapshot":
        return _cmd_snapshot(args)
    if args.command == "fix":
        return _cmd_fix(args)

    # Top-level `tokflame --demo`
    if getattr(args, "demo", False):
        return _cmd_demo(args)

    parser.print_help()
    return 0


_GLOBAL_VALUE_OPTIONS = frozenset({"--html", "--svg", "--model"})


def _first_positional_index(args: list[str]) -> int | None:
    """Index of the first non-option token, skipping values of global value-taking options."""
    skip_next = False
    for idx, tok in enumerate(args):
        if skip_next:
            skip_next = False
            continue
        if tok.startswith("-"):
            skip_next = tok in _GLOBAL_VALUE_OPTIONS
            continue
        return idx
    return None


def _run_demo_reports(model_name: str) -> tuple[ScanReport, TraceReport]:
    profile = get_model_profile(model_name)
    scan_rep = analyze_workspace_files(
        workspace_label="demo-acme-monorepo",
        files_map=build_demo_workspace_files(),
        model=profile,
    )
    trace_rep = analyze_trace_lines(
        build_demo_trace_lines(),
        source_label="demo-agent-session.jsonl",
        model=profile,
    )
    return scan_rep, trace_rep


def _write_optional_exports(
    *,
    html_path: str | None,
    svg_path: str | None,
    scan: ScanReport | None,
    trace: TraceReport | None,
) -> list[str]:
    notes: list[str] = []
    if html_path:
        hp = Path(html_path)
        hp.parent.mkdir(parents=True, exist_ok=True)
        hp.write_text(render_interactive_html(scan=scan, trace=trace), encoding="utf-8")
        notes.append(f"Interactive HTML flamegraph written to: {hp}")
    if svg_path and scan is not None:
        sp = Path(svg_path)
        sp.parent.mkdir(parents=True, exist_ok=True)
        sp.write_text(render_flamegraph_svg(scan=scan, trace=trace), encoding="utf-8")
        notes.append(f"Vector SVG flamegraph written to: {sp}")
    return notes


def _emit_output(text: str, out_file: str | None) -> None:
    if out_file:
        op = Path(out_file)
        op.parent.mkdir(parents=True, exist_ok=True)
        op.write_text(text, encoding="utf-8")
    else:
        print(text)


def _cmd_demo(args: argparse.Namespace) -> int:
    color = _should_use_color(bool(getattr(args, "no_color", False)))
    fmt = str(getattr(args, "format", "text"))
    scan_rep, trace_rep = _run_demo_reports(str(args.model))

    if fmt == "json":
        out = json.dumps(
            {"scan": scan_rep.to_dict(), "trace": trace_rep.to_dict()},
            indent=2,
            ensure_ascii=False,
        )
    elif fmt == "markdown":
        out = render_scan_markdown(scan_rep)
    else:
        out = (
            render_scan_text(scan_rep, color=color)
            + "\n\n"
            + render_trace_text(trace_rep, color=color)
        )

    _emit_output(out, getattr(args, "out", None))
    for note in _write_optional_exports(
        html_path=getattr(args, "html", None),
        svg_path=getattr(args, "svg", None),
        scan=scan_rep,
        trace=trace_rep,
    ):
        print(note, file=sys.stderr)
    return 0


def _cmd_scan(args: argparse.Namespace) -> int:
    color = _should_use_color(bool(args.no_color))
    if args.demo:
        report = analyze_workspace_files(
            workspace_label="demo-acme-monorepo",
            files_map=build_demo_workspace_files(),
            model=get_model_profile(args.model),
        )
    else:
        scanned = _scan_path(args)
        if isinstance(scanned, int):
            return scanned
        report = scanned

    out = _format_scan_report(report, fmt=args.format, color=color)
    _emit_output(out, args.out)
    for note in _write_optional_exports(
        html_path=args.html,
        svg_path=args.svg,
        scan=report,
        trace=None,
    ):
        print(note, file=sys.stderr)
    return 0


def _scan_path(args: argparse.Namespace) -> ScanReport | int:
    """Scan `args.path` with its config; an int is the exit code after an error was printed."""
    try:
        root = Path(args.path).resolve()
        config = load_config(root, Path(args.config) if args.config else None)
        return scan_workspace(
            root,
            model_name=args.model,
            probe_mcp=bool(args.probe_mcp),
            probe_timeout_sec=float(args.probe_timeout),
            config=config,
        )
    except (FileNotFoundError, ConfigError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


def _cmd_fix(args: argparse.Namespace) -> int:
    if args.demo:
        if args.write:
            print("error: --write can't be used with --demo", file=sys.stderr)
            return 2
        files = build_demo_workspace_files()
        root_dir: Path | None = None
    else:
        root_dir = Path(args.path).resolve()
        if not root_dir.is_dir():
            print(f"error: Workspace path does not exist: {root_dir}", file=sys.stderr)
            return 2
        try:
            files = collect_workspace_files(root_dir, load_config(root_dir))
        except ConfigError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
    plan = plan_agents_md_fixes(files)
    if root_dir is not None:
        # A rule file that is already a symlink (the setup TF002 recommends) is shared, not duplicated.
        linked = [e.path for e in plan.edits if traverses_link(root_dir, e.path)]
        plan.edits = [e for e in plan.edits if e.path not in linked]
        plan.notes.extend(f"{p} is a symlink; left as it is." for p in linked)
    report = analyze_workspace_files(
        workspace_label="fix",
        files_map=files,
        model=get_model_profile(str(args.model)),
    )
    plan.notes.extend(mcp_notes(report.root, min_tokens=TF001_WARNING_TOKENS))
    if args.write and root_dir is not None and plan.edits:
        try:
            apply_edits(root_dir, plan.edits)
        except (OSError, RuntimeError) as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
    _emit_output(render_plan_text(plan, write=bool(args.write)), args.out)
    return 0


def _cmd_snapshot(args: argparse.Namespace) -> int:
    root = Path(args.path).resolve()
    if not root.is_dir():
        print(f"error: Workspace path does not exist: {root}", file=sys.stderr)
        return 2
    try:
        config = load_config(root)
    except ConfigError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    entries = list_mcp_servers(collect_workspace_files(root, config))
    wanted = set(args.server or [])
    if wanted:
        missing = sorted(wanted - {e.name for e in entries})
        if missing:
            print(f"error: no MCP server named {', '.join(missing)} in this workspace's configs", file=sys.stderr)
            return 2
        entries = [e for e in entries if e.name in wanted]
    if not entries:
        print("No MCP servers configured in this workspace.", file=sys.stderr)
        return 0

    out_dir = root / args.out_dir
    failed = 0
    done: set[str] = set()
    for entry in entries:
        if entry.name in done:
            continue
        cmd = entry.launch_command()
        if cmd is None:
            target = f"{args.out_dir.rstrip('/')}/{snapshot_filename(entry.name)}"
            print(
                f"skipped {entry.name} ({entry.location}): remote or no command; save its tools/list "
                f"to {target} by hand",
                file=sys.stderr,
            )
            continue
        print(f"probing {entry.name} ({entry.location}) ...", file=sys.stderr)
        result = probe_server(
            cmd,
            name=entry.name,
            model_name=args.model,
            timeout_sec=args.timeout,
            env=entry.launch_env(),
            cwd=root,
        )
        if not result.ok:
            failed += 1
            print(f"error: {entry.name}: {result.error}", file=sys.stderr)
            continue
        done.add(entry.name)
        out_dir.mkdir(parents=True, exist_ok=True)
        path = out_dir / snapshot_filename(entry.name)
        # Only the tool list is written; launch args and env can hold secrets
        payload = {"server": entry.name, "tools": result.raw_tools}
        path.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        try:
            rel = path.resolve().relative_to(root).as_posix()
        except ValueError:
            rel = str(path)
        print(f"wrote {rel}: {result.tool_count} tools, {result.schema_tokens:,} eager tokens")
    return 1 if failed else 0


def _cmd_trace(args: argparse.Namespace) -> int:
    if args.latest or args.list:
        return _cmd_trace_sessions(args)
    color = _should_use_color(bool(args.no_color))
    if args.demo or args.trace_path in {None, "demo"}:
        if not args.demo and args.trace_path is None:
            print("error: provide a JSONL transcript path or pass --demo", file=sys.stderr)
            return 2
        report = analyze_trace_lines(
            build_demo_trace_lines(),
            source_label="demo-agent-session.jsonl",
            model=get_model_profile(args.model),
        )
    else:
        tp = Path(args.trace_path)
        if not tp.is_file():
            print(f"error: transcript file not found: {tp}", file=sys.stderr)
            return 2
        try:
            report = analyze_trace_file(tp, model_name=args.model)
        except (OSError, ValueError, TypeError) as exc:
            print(f"error reading transcript {tp}: {exc}", file=sys.stderr)
            return 2

    if args.format == "json":
        out = json.dumps(report.to_dict(), indent=2, ensure_ascii=False)
    else:
        out = render_trace_text(report, color=color)

    _emit_output(out, args.out)
    for note in _write_optional_exports(
        html_path=args.html,
        svg_path=None,
        scan=None,
        trace=report,
    ):
        print(note, file=sys.stderr)
    return 0


def _price_session_for_args(args: argparse.Namespace, usage: SessionUsage) -> SessionPricing:
    # Without an explicit --model, price each bucket by the model recorded in its log.
    explicit = get_model_profile(args.model) if getattr(args, "model_explicit", False) else None
    fallback = "gpt-5-codex" if usage.agent == "codex" else "claude-4-sonnet"
    return price_session(
        usage,
        explicit=explicit,
        resolve=lambda m: resolve_pricing_profile(m, fallback=fallback),
    )


def _rebuild_timeline_for_args(args: argparse.Namespace, usage: SessionUsage) -> RebuildTimeline | None:
    # Only Claude Code logs report cache writes per request; Codex logs report cached reads only.
    if usage.agent != "claude-code":
        return None
    try:
        requests = read_claude_requests(Path(usage.path))
    except OSError:
        return None
    explicit = get_model_profile(args.model) if getattr(args, "model_explicit", False) else None
    return find_rebuilds(
        requests,
        lambda m: explicit or resolve_pricing_profile(m, fallback="claude-4-sonnet")[0],
    )


def _cmd_trace_sessions(args: argparse.Namespace) -> int:
    cwd = os.getcwd()
    cwd_path = Path(cwd)
    home = Path.home()
    home_stop = {home, *home.parents}
    limit = 1 if args.latest else max(1, args.limit)

    codex_index: list[tuple[float, Path, str | None]] | None = None
    if args.agent in ("auto", "codex") and (home / ".codex" / "sessions").is_dir():
        codex_index = build_codex_index(home)

    found: list[tuple[str, Path]] = []
    matched_dir: Path | None = None
    # Sessions are keyed by the directory the agent started in; also match from a subdirectory
    for base in (cwd_path, *cwd_path.parents):
        if base != cwd_path and base in home_stop:
            break
        found = find_sessions(
            str(base), home=home, agent=args.agent, limit=limit, codex_index=codex_index
        )
        if found:
            matched_dir = base
            break
        if (base / ".git").exists():
            break

    if not found:
        where = "\n  ".join(searched_locations(cwd, home=home, agent=args.agent))
        print(f"error: no agent session logs found for {cwd}\nSearched:\n  {where}", file=sys.stderr)
        return 2
    try:
        usages = [load_session(agent, path) for agent, path in found]
    except OSError as exc:
        print(f"error reading session log: {exc}", file=sys.stderr)
        return 2

    if matched_dir is not None and matched_dir != cwd_path:
        print(f"note: using sessions started in {matched_dir}", file=sys.stderr)

    priced: list[tuple[SessionUsage, SessionPricing]] = [
        (u, _price_session_for_args(args, u)) for u in usages
    ]

    if args.list:
        for warning in dict.fromkeys(w for _, pricing in priced for w in pricing.warnings):
            print(warning, file=sys.stderr)
        if args.format == "json":
            payload = {"sessions": [u.to_dict_priced(p) for u, p in priced]}
            out = json.dumps(payload, indent=2, ensure_ascii=False)
        else:
            out = render_session_list_text(priced)
        _emit_output(out, args.out)
        return 0

    usage, pricing = priced[0]
    if usage.requests == 0:
        # No provider usage recorded: fall back to the prefix-cache simulation of the same log
        print(f"note: no usage records in {usage.path}; showing simulated cache analysis", file=sys.stderr)
        args.trace_path = usage.path
        args.latest = False
        return _cmd_trace(args)
    for warning in pricing.warnings:
        print(warning, file=sys.stderr)
    timeline = _rebuild_timeline_for_args(args, usage)
    if args.format == "json":
        data = usage.to_dict_priced(pricing)
        if timeline is not None:
            data["cache_rebuilds"] = timeline.to_dict()
        out = json.dumps(data, indent=2, ensure_ascii=False)
    else:
        out = render_session_text(usage, pricing)
        if timeline is not None:
            out = out.rstrip("\n") + "\n\n" + render_rebuilds_text(
                timeline, session_cost_usd=pricing.cost_usd
            )
    _emit_output(out, args.out)
    return 0


def _cmd_check(args: argparse.Namespace) -> int:
    color = _should_use_color(bool(args.no_color))
    if args.clean_demo:
        report = analyze_workspace_files(
            workspace_label="clean-reference-repo",
            files_map={
                "AGENTS.md": "# AGENTS.md\n\n- Run `pytest` and `mypy` before opening PRs.\n",
                ".agents/skills/release/SKILL.md": (
                    "---\nname: release\ndescription: Tag semantic versions and verify wheel.\n---\n"
                    "# Release Steps\n1. Bump version.\n2. Tag release.\n"
                ),
            },
            model=get_model_profile(args.model),
        )
    elif args.demo:
        report = analyze_workspace_files(
            workspace_label="demo-acme-monorepo",
            files_map=build_demo_workspace_files(),
            model=get_model_profile(args.model),
        )
    else:
        scanned = _scan_path(args)
        if isinstance(scanned, int):
            return scanned
        report = scanned

    failures: list[str] = []
    if report.cold_start_tokens > args.max_cold_tokens:
        failures.append(
            f"cold-start tokens {report.cold_start_tokens:,} exceeded budget {args.max_cold_tokens:,}"
        )
    if report.score < args.min_score:
        failures.append(f"health score {report.score}/100 below minimum {args.min_score}/100")

    if args.fail_on == "error":
        err_count = sum(1 for d in report.diagnostics if d.severity == Severity.ERROR)
        if err_count:
            failures.append(f"{err_count} error-severity diagnostic(s) triggered")
    elif args.fail_on == "warning":
        warn_or_err = sum(
            1 for d in report.diagnostics if d.severity in {Severity.ERROR, Severity.WARNING}
        )
        if warn_or_err:
            failures.append(f"{warn_or_err} warning/error diagnostic(s) triggered")

    out = _format_scan_report(report, fmt=args.format, color=color)
    if args.format == "text":
        gate_line = (
            "\nCI GATE: PASSED"
            if not failures
            else "\nCI GATE: FAILED — " + "; ".join(failures)
        )
        out = out + "\n" + gate_line

    _emit_output(out, args.out)

    if args.github_summary and os.environ.get("GITHUB_STEP_SUMMARY"):
        summary_path = Path(os.environ["GITHUB_STEP_SUMMARY"])
        with summary_path.open("a", encoding="utf-8") as fh:
            fh.write(render_scan_markdown(report) + "\n")

    return 1 if failures else 0


def _cmd_badge(args: argparse.Namespace) -> int:
    if args.demo:
        report = analyze_workspace_files(
            workspace_label="demo-acme-monorepo",
            files_map=build_demo_workspace_files(),
            model=get_model_profile(args.model),
        )
    else:
        scanned = _scan_path(args)
        if isinstance(scanned, int):
            return scanned
        report = scanned
    message = badge_message(report.cold_start_tokens, report.grade)
    if args.format == "shields-json":
        out = render_shields_json(args.label, message, shields_color(report.score))
    else:
        out = render_badge_svg(args.label, message, badge_color(report.score))
    _emit_output(out, args.out)
    return 0


def _cmd_probe(args: argparse.Namespace) -> int:
    cmd = list(args.server_cmd)
    if cmd and cmd[0] == "--":
        cmd = cmd[1:]
    if not cmd:
        print("error: give the server command after --, e.g. tokflame probe -- npx -y <pkg>", file=sys.stderr)
        return 2
    result = probe_server(cmd, name=args.name, model_name=args.model, timeout_sec=args.timeout)
    if args.format == "json":
        print(json.dumps(result.to_dict(), indent=2, ensure_ascii=False))
    else:
        print(render_probe_text(result))
    if not result.ok:
        print(f"error: probe failed: {result.error}", file=sys.stderr)
        return 2
    return 0


def _cmd_mcp_ps(args: argparse.Namespace) -> int:
    try:
        procs = list_processes()
    except RuntimeError as exc:
        print(f"error: cannot read the process list: {exc}", file=sys.stderr)
        return 2
    report = group_mcp_processes(procs, platform=sys.platform)
    if args.format == "json":
        print(json.dumps(report.to_dict(), indent=2, ensure_ascii=False))
    else:
        print(render_mcp_usage_text(report, top=args.top))
    return 0


def _cmd_diff(args: argparse.Namespace) -> int:
    try:
        diff_rep = diff_snapshot_files(args.base, args.head)
    except (OSError, ValueError, TypeError) as exc:
        print(f"error reading snapshots: {exc}", file=sys.stderr)
        return 2

    if args.format == "json":
        print(json.dumps(diff_rep.to_dict(), indent=2, ensure_ascii=False))
    elif args.format == "markdown":
        print(render_diff_markdown(diff_rep))
    else:
        print(render_diff_text(diff_rep))

    if args.max_delta_tokens is not None and diff_rep.delta_cold_tokens > args.max_delta_tokens:
        print(
            f"CI DIFF GATE: FAILED (+{diff_rep.delta_cold_tokens:,} tok > +{args.max_delta_tokens:,} allowed)",
            file=sys.stderr,
        )
        return 1
    return 0


def _format_scan_report(report: ScanReport, *, fmt: str, color: bool) -> str:
    if fmt == "json":
        return json.dumps(report.to_dict(), indent=2, ensure_ascii=False)
    if fmt == "markdown":
        return render_scan_markdown(report)
    if fmt == "sarif":
        return render_scan_sarif(report)
    return render_scan_text(report, color=color)
