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
from tokflame.diffing import diff_snapshot_files
from tokflame.fixtures import build_demo_trace_lines, build_demo_workspace_files
from tokflame.mcp_server import serve_stdio
from tokflame.models import ScanReport, Severity, TraceReport
from tokflame.procs import group_mcp_processes, list_processes
from tokflame.render import (
    render_diff_markdown,
    render_diff_text,
    render_mcp_usage_text,
    render_flamegraph_svg,
    render_interactive_html,
    render_scan_markdown,
    render_scan_sarif,
    render_scan_text,
    render_trace_text,
)
from tokflame.scanner import analyze_workspace_files, scan_workspace
from tokflame.tokenizer import DEFAULT_MODEL, MODEL_PROFILES, get_model_profile

_SUBCOMMANDS = frozenset({"demo", "scan", "trace", "check", "diff", "mcp", "mcp-ps", "badge"})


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


def _build_parser() -> argparse.ArgumentParser:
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
        choices=sorted(MODEL_PROFILES),
        help=f"Target model context & pricing profile (default: {DEFAULT_MODEL}).",
    )
    parser.add_argument("--no-color", action="store_true", help="Disable ANSI terminal colors.")

    # Subcommand copies of global flags use SUPPRESS defaults so `tokflame --model X scan`
    # keeps X instead of being overwritten by the subparser's own default.
    sub = parser.add_subparsers(dest="command")

    # tokflame demo
    p_demo = sub.add_parser("demo", help="Run full offline cold-start + prompt-cache demo.")
    p_demo.add_argument("--model", default=argparse.SUPPRESS, choices=sorted(MODEL_PROFILES))
    p_demo.add_argument("--format", default="text", choices=["text", "json", "markdown"])
    p_demo.add_argument("--html", metavar="FILE", default=argparse.SUPPRESS, help="Export interactive HTML flamegraph.")
    p_demo.add_argument("--svg", metavar="FILE", default=argparse.SUPPRESS, help="Export vector SVG flamegraph.")
    p_demo.add_argument("--out", metavar="FILE", help="Write formatted report output to file.")
    p_demo.add_argument("--no-color", action="store_true", default=argparse.SUPPRESS)

    # tokflame scan [PATH]
    p_scan = sub.add_parser("scan", help="Profile workspace rules, skills, and MCP tool schemas.")
    p_scan.add_argument("path", nargs="?", default=".", help="Workspace directory (default: .)")
    p_scan.add_argument("--demo", action="store_true", help="Scan built-in demo workspace fixture.")
    p_scan.add_argument("--model", default=argparse.SUPPRESS, choices=sorted(MODEL_PROFILES))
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
    p_trace.add_argument("--model", default=argparse.SUPPRESS, choices=sorted(MODEL_PROFILES))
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
    p_check.add_argument("--model", default=argparse.SUPPRESS, choices=sorted(MODEL_PROFILES))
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
    p_badge.add_argument("--model", default=argparse.SUPPRESS, choices=sorted(MODEL_PROFILES))
    p_badge.add_argument("--label", default="context", help="Left-hand label (default: context).")
    p_badge.add_argument("--format", default="svg", choices=["svg", "shields-json"])
    p_badge.add_argument("--out", metavar="FILE", help="Write badge to file (default: stdout).")

    # tokflame mcp-ps (local runtime cost of MCP servers across agent sessions)
    p_ps = sub.add_parser(
        "mcp-ps",
        help="Measure running MCP server processes per agent session (memory, instances).",
    )
    p_ps.add_argument("--format", default="text", choices=["text", "json"])
    p_ps.add_argument("--top", type=int, default=20, help="Rows to show in text output (default: 20).")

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
        try:
            report = scan_workspace(args.path, model_name=args.model, probe_mcp=bool(args.probe_mcp))
        except FileNotFoundError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2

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


def _cmd_trace(args: argparse.Namespace) -> int:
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
        try:
            report = scan_workspace(args.path, model_name=args.model, probe_mcp=bool(args.probe_mcp))
        except FileNotFoundError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2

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
        try:
            report = scan_workspace(args.path, model_name=args.model)
        except FileNotFoundError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
    message = badge_message(report.cold_start_tokens, report.grade)
    if args.format == "shields-json":
        out = render_shields_json(args.label, message, shields_color(report.score))
    else:
        out = render_badge_svg(args.label, message, badge_color(report.score))
    _emit_output(out, args.out)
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
