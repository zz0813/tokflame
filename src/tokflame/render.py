"""Terminal, Markdown, SARIF 2.1.0, vector SVG, and zero-CDN interactive HTML renderers."""

from __future__ import annotations

import html
import json
from typing import Any

from tokflame import __version__
from tokflame.models import (
    Diagnostic,
    DiffReport,
    FlameNode,
    ScanReport,
    Severity,
    TraceReport,
)
from tokflame.procs import McpUsageReport


def render_scan_text(report: ScanReport, *, color: bool = True) -> str:
    """Render a crisp terminal scorecard, icicle bar breakdown, and diagnostic list."""
    c_bold = "\033[1m" if color else ""
    c_dim = "\033[2m" if color else ""
    c_red = "\033[31m" if color else ""
    c_yel = "\033[33m" if color else ""
    c_grn = "\033[32m" if color else ""
    c_cyn = "\033[36m" if color else ""
    c_rst = "\033[0m" if color else ""

    grade_color = c_grn if report.score >= 85 else (c_yel if report.score >= 65 else c_red)

    lines: list[str] = [
        f"{c_bold}tokflame v{__version__} — Workspace Cold-Start Context Profile{c_rst}",
        "=" * 74,
        f"Workspace       : {c_bold}{report.workspace}{c_rst}",
        f"Model Profile   : {report.model.name} ({report.model.context_window:,} tok window | {report.tokenizer_backend})",
        f"Cold-Start Load : {c_bold}{report.cold_start_tokens:,} tokens{c_rst} ({report.context_utilization_pct:.2f}% of window before Turn 1{_heaviest_agent_note(report)})",
    ]
    lines.extend(f"  {row}" for row in _agent_rows(report))
    if report.deferrable_mcp_tokens:
        lines.append(f"May Defer       : {_deferrable_note(report)}")
    lines.extend(
        [
            f"Lazy Skill Pool : {report.lazy_pool_tokens:,} tokens (deferred until triggered)",
            f"Prefix Cost     : ~${report.cold_cost_per_100_turns_usd:.2f} uncached / ${report.cached_cost_per_100_turns_usd:.2f} cached per 100 turns",
            f"Reclaimable     : {c_yel}{report.reclaimable_tokens:,} tokens{c_rst} (~${report.reclaimable_uncached_100_turn_usd:.2f} uncached / ${report.reclaimable_cached_100_turn_usd:.2f} cached per 100 turns)",
            f"Health Score    : {grade_color}{c_bold}{report.grade} ({report.score}/100){c_rst}",
        ]
    )
    if report.unmeasured_mcp_servers:
        lines.append(f"Not Measured    : {c_yel}{_unmeasured_note(report)}{c_rst}")
    if report.suppressed_count:
        lines.append(f"Suppressed      : {_suppressed_note(report)}")
    lines.extend(
        [
            "",
            f"{c_bold}Context Flame Breakdown (Eager Cold-Start Tokens, all agents){c_rst}",
            "-" * 74,
        ]
    )

    total = max(1, report.workspace_total_tokens)
    if not report.root.children:
        lines.append("  (No agent rule files, skills, or MCP configurations detected)")
    else:
        for surface in report.root.children:
            _append_text_tree(lines, surface, total=total, indent=0, max_depth=2, c_cyn=c_cyn, c_dim=c_dim, c_rst=c_rst)

    lines.append("")
    lines.append(f"{c_bold}Diagnostics ({len(report.diagnostics)} finding{'s' if len(report.diagnostics) != 1 else ''}){c_rst}")
    lines.append("-" * 74)
    if not report.diagnostics:
        lines.append(f"  {c_grn}OK{c_rst} Zero context-bloat or tool-poisoning issues found.")
    else:
        for d in report.diagnostics:
            sev_col = c_red if d.severity == Severity.ERROR else (c_yel if d.severity == Severity.WARNING else c_cyn)
            waste_tag = f" [-{d.wasted_tokens:,} tok]" if d.wasted_tokens > 0 else ""
            lines.append(f"  {sev_col}[{d.rule_id} {d.severity.value.upper()}]{c_rst} {c_bold}{d.title}{c_rst}{waste_tag}")
            lines.append(f"    Location : {d.location}:{d.line}")
            lines.append(f"    Detail   : {d.message}")
            if d.remediation:
                lines.append(f"    Fix      : {c_dim}{d.remediation}{c_rst}")

    return "\n".join(lines)


def _heaviest_agent_note(report: ScanReport) -> str:
    if len(report.agent_cold_start) < 2:
        only = next(iter(report.agent_cold_start), "")
        return f", {only}" if only else ""
    return ", heaviest agent session"


def _agent_groups(report: ScanReport) -> list[tuple[str, int]]:
    """Agents that load exactly the same number of tokens share one row, heaviest first."""
    if len(report.agent_cold_start) < 2:
        return []
    groups: dict[int, list[str]] = {}
    for agent, tokens in report.agent_cold_start.items():
        groups.setdefault(tokens, []).append(agent)
    return [(", ".join(agents), tokens) for tokens, agents in sorted(groups.items(), key=lambda kv: -kv[0])]


def _agent_rows(report: ScanReport) -> list[str]:
    return [f"{agents}: {tokens:,} tokens" for agents, tokens in _agent_groups(report)]


def _deferrable_note(report: ScanReport) -> str:
    parts = ", ".join(f"{tokens:,} of {agent}'s" for agent, tokens in report.deferrable_mcp_tokens.items())
    return f"{parts} tokens are MCP schemas that tool search may load only when a tool is used"


def _unmeasured_note(report: ScanReport) -> str:
    count = len(report.unmeasured_mcp_servers)
    names = ", ".join(loc.split("::", 1)[-1] for loc in report.unmeasured_mcp_servers[:4])
    more = ", ..." if count > 4 else ""
    plural = "server" if count == 1 else "servers"
    return (
        f"{count} MCP {plural} ({names}{more}) not counted; cold start is a lower bound. "
        f"Run `tokflame snapshot`."
    )


def _suppressed_note(report: ScanReport) -> str:
    plural = "finding" if report.suppressed_count == 1 else "findings"
    source = report.config_source or "config"
    return f"{report.suppressed_count} {plural} suppressed by {source}"


def _append_text_tree(
    lines: list[str],
    node: FlameNode,
    *,
    total: int,
    indent: int,
    max_depth: int,
    c_cyn: str,
    c_dim: str,
    c_rst: str,
) -> None:
    tok = node.total_tokens
    pct = (tok / total) * 100.0 if total > 0 else 0.0
    filled = min(22, round((pct / 100.0) * 22))
    bar = "#" * filled + "." * (22 - filled)
    pad = "  " * indent
    lazy_note = f" (+{node.total_lazy_tokens:,} lazy)" if node.total_lazy_tokens > 0 else ""
    label = node.name[:34]
    lines.append(f"{pad}{c_cyn}[{bar}]{c_rst} {tok:>7,} tok ({pct:>5.1f}%)  {label}{c_dim}{lazy_note}{c_rst}")

    if indent < max_depth:
        shown = node.children[:6]
        for child in shown:
            if child.total_tokens > 0 or child.total_lazy_tokens > 0:
                _append_text_tree(
                    lines,
                    child,
                    total=total,
                    indent=indent + 1,
                    max_depth=max_depth,
                    c_cyn=c_cyn,
                    c_dim=c_dim,
                    c_rst=c_rst,
                )
        hidden = len(node.children) - len(shown)
        if hidden > 0:
            hidden_tok = sum(c.total_tokens for c in node.children[6:])
            lines.append(f"{pad}  {c_dim}... +{hidden} more items ({hidden_tok:,} tok){c_rst}")


def render_trace_text(report: TraceReport, *, color: bool = True) -> str:
    """Render turn-by-turn prefix KV-cache simulation table and bust root causes."""
    c_bold = "\033[1m" if color else ""
    c_red = "\033[31m" if color else ""
    c_yel = "\033[33m" if color else ""
    c_grn = "\033[32m" if color else ""
    c_dim = "\033[2m" if color else ""
    c_rst = "\033[0m" if color else ""

    grade_col = c_grn if report.score >= 85 else (c_yel if report.score >= 65 else c_red)
    lines: list[str] = [
        f"{c_bold}tokflame v{__version__} — Session Transcript & Prompt-Cache Autopsy{c_rst}",
        "=" * 78,
        f"Transcript      : {c_bold}{report.source}{c_rst} ({len(report.turns)} turns)",
        f"Model Profile   : {report.model.name} ({report.model.context_window:,} tok window)",
        f"Peak Context    : {report.peak_context_tokens:,} tokens ({(report.peak_context_tokens / max(1, report.model.context_window)) * 100:.1f}%)",
        f"Prefix Hit Rate : {c_bold}{report.overall_cache_hit_pct:.1f}%{c_rst} across turns 2..{max(1, len(report.turns))}",
        f"Session Cost    : ${report.total_cost_usd:.4f} (Avoidable Bust/Cliff Waste: {c_yel}${report.avoidable_bust_cost_usd:.4f}{c_rst})",
        f"Cache Grade     : {grade_col}{c_bold}{report.grade} ({report.score}/100){c_rst}",
        "",
        f"{c_bold}Turn-by-Turn Prefix KV-Cache Timeline{c_rst}",
        "-" * 78,
        f"  {'Turn':<4} {'Total Tok':>10} {'Cached':>10} {'Uncached':>10} {'Hit %':>7} {'Cost':>9}  Label",
    ]

    bust_turns = {b.turn_index for b in report.busts}
    for t in report.turns:
        flag = f"{c_red}!{c_rst}" if t.turn_index in bust_turns else " "
        lines.append(
            f" {flag}T{t.turn_index:<3} {t.total_prompt_tokens:>10,} {t.cached_prefix_tokens:>10,} "
            f"{t.uncached_prompt_tokens:>10,} {t.cache_hit_pct:>6.1f}% ${t.turn_cost_usd:>8.4f}  {t.label[:32]}"
        )

    lines.append("")
    lines.append(f"{c_bold}Prompt-Cache Invalidations & Context Cliffs ({len(report.busts)}){c_rst}")
    lines.append("-" * 78)
    if not report.busts:
        lines.append(f"  {c_grn}OK{c_rst} Prefix KV cache stayed monotonic across all turns.")
    else:
        for b in report.busts:
            lines.append(
                f"  {c_red}[Turn {b.turn_index} | {b.reason_code}]{c_rst} "
                f"offset @{b.bust_offset_tokens:,} tok -> {c_yel}{b.invalidated_tokens:,} tok wasted "
                f"(${b.avoidable_cost_usd:.4f}){c_rst}"
            )
            lines.append(f"    Detail : {b.summary}")
            lines.append(f"    Fix    : {c_dim}{b.remediation}{c_rst}")

    return "\n".join(lines)


def render_diff_text(report: DiffReport) -> str:
    """Render before/after token delta table for pull requests."""
    sign = "+" if report.delta_cold_tokens > 0 else ""
    s_sign = "+" if report.delta_score > 0 else ""
    lines = [
        f"tokflame v{__version__} — Snapshot Budget Diff ({report.base_label} -> {report.head_label})",
        "=" * 74,
        f"Cold-Start Tokens : {report.before_cold_tokens:,} -> {report.after_cold_tokens:,} ({sign}{report.delta_cold_tokens:,} tok)",
        f"Health Score      : {report.before_score}/100 -> {report.after_score}/100 ({s_sign}{report.delta_score})",
        "-" * 74,
    ]
    if not report.entries:
        lines.append("  No cold-start token changes detected.")
    else:
        for e in report.entries:
            d_sign = "+" if e.delta_tokens > 0 else ""
            lines.append(
                f"  {d_sign}{e.delta_tokens:>8,} tok  ({e.before_tokens:>7,} -> {e.after_tokens:>7,})  [{e.kind}] {e.key}"
            )
    return "\n".join(lines)


def render_scan_markdown(report: ScanReport) -> str:
    """Render GitHub Actions Step Summary / PR comment Markdown."""
    lines = [
        f"## 🔥 tokflame Context Report — `{report.workspace}` (**{report.grade} · {report.score}/100**)",
        "",
        "| Metric | Value |",
        "| :--- | ---: |",
        f"| **Cold-Start Context Load** | **{report.cold_start_tokens:,} tokens** ({report.context_utilization_pct:.2f}% of `{report.model.name}`) |",
        *(f"| ↳ {agents} | {tokens:,} tokens |" for agents, tokens in _agent_groups(report)),
        *(
            [f"| ↳ may defer (MCP tool search) | {_deferrable_note(report)} |"]
            if report.deferrable_mcp_tokens
            else []
        ),
        f"| **Lazy Skill Body Pool** | {report.lazy_pool_tokens:,} tokens |",
        f"| **100-Turn Prefix Cost (Uncached / Cached)** | `${report.cold_cost_per_100_turns_usd:.2f}` / `${report.cached_cost_per_100_turns_usd:.2f}` |",
        f"| **Reclaimable Bloat** | **{report.reclaimable_tokens:,} tokens** (`${report.reclaimable_uncached_100_turn_usd:.2f}` / `${report.reclaimable_cached_100_turn_usd:.2f}` per 100 turns) |",
        "",
    ]
    if report.unmeasured_mcp_servers:
        lines.extend([f"> ⚠️ {_unmeasured_note(report)}", ""])
    if report.suppressed_count:
        lines.extend([f"_{_suppressed_note(report)}._", ""])
    if report.diagnostics:
        lines.extend(
            [
                "### Findings",
                "",
                "| Rule | Severity | Location | Reclaimable | Summary |",
                "| :--- | :--- | :--- | ---: | :--- |",
            ]
        )
        for d in report.diagnostics:
            lines.append(
                f"| `{d.rule_id}` | **{d.severity.value.upper()}** | `{d.location}` | "
                f"{d.wasted_tokens:,} tok | {d.message} |"
            )
    else:
        lines.append("✅ **Zero context-bloat or MCP tool-poisoning issues detected.**")
    return "\n".join(lines)


def render_diff_markdown(report: DiffReport) -> str:
    """Render GitHub PR Markdown diff table."""
    sign = "+" if report.delta_cold_tokens > 0 else ""
    lines = [
        f"## 🔥 tokflame PR Context Diff (`{report.base_label}` → `{report.head_label}`)",
        "",
        f"- **Cold-Start Delta:** `{report.before_cold_tokens:,}` → `{report.after_cold_tokens:,}` (**`{sign}{report.delta_cold_tokens:,} tokens`**)",
        f"- **Health Score:** `{report.before_score}/100` → `{report.after_score}/100`",
        "",
    ]
    if report.entries:
        lines.extend(
            [
                "| Artifact | Kind | Before | After | Delta |",
                "| :--- | :--- | ---: | ---: | ---: |",
            ]
        )
        for e in report.entries:
            es = "+" if e.delta_tokens > 0 else ""
            lines.append(
                f"| `{e.key}` | `{e.kind}` | {e.before_tokens:,} | {e.after_tokens:,} | **{es}{e.delta_tokens:,}** |"
            )
    return "\n".join(lines)


def render_scan_sarif(report: ScanReport) -> str:
    """Export findings in SARIF 2.1.0 format for GitHub Code Scanning integration."""
    rules_index: dict[str, Diagnostic] = {}
    for d in report.diagnostics:
        rules_index.setdefault(d.rule_id, d)

    sarif_level = {
        Severity.ERROR: "error",
        Severity.WARNING: "warning",
        Severity.INFO: "note",
    }
    sarif: dict[str, Any] = {
        "$schema": "https://json.schemastore.org/sarif-2.1.0.json",
        "version": "2.1.0",
        "runs": [
            {
                "tool": {
                    "driver": {
                        "name": "tokflame",
                        "version": __version__,
                        "informationUri": "https://github.com/zz0813/tokflame",
                        "rules": [
                            {
                                "id": rid,
                                "shortDescription": {"text": sample.title},
                                "help": {"text": sample.remediation or sample.title},
                            }
                            for rid, sample in sorted(rules_index.items())
                        ],
                    }
                },
                "results": [
                    {
                        "ruleId": d.rule_id,
                        "level": sarif_level[d.severity],
                        "message": {"text": f"{d.message} (Fix: {d.remediation})"},
                        "locations": [
                            {
                                "physicalLocation": {
                                    "artifactLocation": {
                                        "uri": d.location.split("::")[0].split(" <-> ")[0]
                                    },
                                    "region": {"startLine": max(1, d.line)},
                                }
                            }
                        ],
                    }
                    for d in report.diagnostics
                ],
            }
        ],
    }
    return json.dumps(sarif, indent=2, ensure_ascii=False)


_FLAME_COLORS: dict[str, str] = {
    "workspace": "#334155",
    "trace": "#334155",
    "surface": "#ea580c",
    "mcp_server": "#dc2626",
    "mcp_tool": "#f97316",
    "schema_prop": "#fb923c",
    "rule_file": "#d97706",
    "section": "#f59e0b",
    "skill": "#0d9488",
    "system": "#d97706",
    "tools": "#dc2626",
    "tool_result": "#ea580c",
    "image": "#e11d48",
    "user": "#0284c7",
    "assistant": "#7c3aed",
}


def render_flamegraph_svg(
    scan: ScanReport,
    trace: TraceReport | None = None,
) -> str:
    """Render a standalone, GitHub-README-compatible vector SVG icicle flamegraph."""
    width = 1080
    pad = 24
    chart_w = width - pad * 2
    row_h = 34
    max_depth = 4
    header_h = 112
    chart_h = (max_depth + 1) * (row_h + 4)

    diag_rows = scan.diagnostics[:4]
    diag_h = 36 + len(diag_rows) * 24 if diag_rows else 36
    trace_h = 118 if trace and trace.turns else 0
    total_h = header_h + chart_h + diag_h + trace_h + 28

    grade_fill = "#10b981" if scan.score >= 85 else ("#f59e0b" if scan.score >= 65 else "#ef4444")
    rects: list[str] = []
    total_tok = max(1, scan.root.total_tokens)

    def draw_node(node: FlameNode, depth: int, x0: float, w: float) -> None:
        if depth > max_depth or w < 3.0:
            return
        y = header_h + depth * (row_h + 4)
        fill = _FLAME_COLORS.get(node.kind, "#f97316")
        pct = (node.total_tokens / total_tok) * 100.0
        tip = html.escape(f"{node.name} — {node.total_tokens:,} eager tokens ({pct:.1f}%)")
        rects.append(
            f'<g><title>{tip}</title>'
            f'<rect x="{x0:.1f}" y="{y}" width="{max(1.5, w - 2):.1f}" height="{row_h}" '
            f'rx="5" fill="{fill}" fill-opacity="0.90" stroke="#0f172a" stroke-width="1"/>'
        )
        if w >= 54:
            max_chars = max(4, int((w - 14) / 7.1))
            raw_lbl = f"{node.name} ({node.total_tokens:,})"
            clipped = raw_lbl if len(raw_lbl) <= max_chars else raw_lbl[: max_chars - 1] + "…"
            rects.append(
                f'<text x="{x0 + 8:.1f}" y="{y + 21}" fill="#f8fafc" '
                f'font-family="ui-monospace,SFMono-Regular,Consolas,monospace" font-size="12" font-weight="600">'
                f"{html.escape(clipped)}</text>"
            )
        rects.append("</g>")

        cx = x0
        for child in node.children:
            ctok = child.total_tokens
            if ctok <= 0:
                continue
            cw = (ctok / max(1, node.total_tokens)) * w
            draw_node(child, depth + 1, cx, cw)
            cx += cw

    draw_node(scan.root, 0, float(pad), float(chart_w))

    diag_svg: list[str] = []
    dy = header_h + chart_h + 24
    diag_svg.append(
        f'<text x="{pad}" y="{dy}" fill="#94a3b8" font-family="system-ui,sans-serif" '
        f'font-size="13" font-weight="700">TOP DIAGNOSTICS &amp; RECLAIMABLE CONTEXT</text>'
    )
    for idx, d in enumerate(diag_rows):
        ry = dy + 22 + idx * 23
        badge_col = "#ef4444" if d.severity == Severity.ERROR else ("#f59e0b" if d.severity == Severity.WARNING else "#38bdf8")
        summary = f"[{d.rule_id}] {d.title} — {d.location} ({d.message})"
        if len(summary) > 122:
            summary = summary[:121] + "…"
        diag_svg.append(
            f'<circle cx="{pad + 6}" cy="{ry - 4}" r="4.5" fill="{badge_col}"/>'
            f'<text x="{pad + 18}" y="{ry}" fill="#e2e8f0" '
            f'font-family="ui-monospace,SFMono-Regular,Consolas,monospace" font-size="12">'
            f"{html.escape(summary)}</text>"
        )

    trace_svg: list[str] = []
    if trace and trace.turns:
        ty = dy + diag_h + 12
        trace_svg.append(
            f'<text x="{pad}" y="{ty}" fill="#94a3b8" font-family="system-ui,sans-serif" '
            f'font-size="13" font-weight="700">'
            f"PROMPT-CACHE TIMELINE ({len(trace.turns)} TURNS · {trace.overall_cache_hit_pct:.1f}% HIT · "
            f"{len(trace.busts)} BUSTS / CLIFFS)</text>"
        )
        peak = max(1, trace.peak_context_tokens)
        bw = (chart_w - (len(trace.turns) - 1) * 10) / max(1, len(trace.turns))
        bust_set = {b.turn_index for b in trace.busts}
        for i, t in enumerate(trace.turns):
            bx = pad + i * (bw + 10)
            bar_max_h = 56.0
            tot_h = max(6.0, (t.total_prompt_tokens / peak) * bar_max_h)
            cached_h = (t.cached_prefix_tokens / max(1, t.total_prompt_tokens)) * tot_h
            uncached_h = tot_h - cached_h
            base_y = ty + 74
            u_col = "#ef4444" if t.turn_index in bust_set else "#f59e0b"
            trace_svg.append(
                f'<rect x="{bx:.1f}" y="{base_y - cached_h:.1f}" width="{bw:.1f}" height="{cached_h:.1f}" rx="3" fill="#10b981"/>'
                f'<rect x="{bx:.1f}" y="{base_y - tot_h:.1f}" width="{bw:.1f}" height="{max(2.0, uncached_h):.1f}" rx="3" fill="{u_col}"/>'
                f'<text x="{bx + bw / 2:.1f}" y="{base_y + 16}" text-anchor="middle" fill="#cbd5e1" '
                f'font-family="ui-monospace,Consolas,monospace" font-size="11">T{t.turn_index}</text>'
            )

    return "\n".join(
        [
            f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {total_h}" width="{width}" height="{total_h}">',
            f'  <rect width="{width}" height="{total_h}" rx="14" fill="#0f172a"/>',
            f'  <rect x="1" y="1" width="{width - 2}" height="{total_h - 2}" rx="13" fill="none" stroke="#1e293b" stroke-width="2"/>',
            f'  <text x="{pad}" y="38" fill="#f8fafc" font-family="system-ui,-apple-system,sans-serif" font-size="20" font-weight="800">'
            f"🔥 tokflame Context Flamegraph — {html.escape(scan.workspace)}</text>",
            f'  <text x="{pad}" y="62" fill="#94a3b8" font-family="ui-monospace,SFMono-Regular,Consolas,monospace" font-size="13">'
            f"Cold Start: {scan.cold_start_tokens:,} tok ({scan.context_utilization_pct:.1f}% of {scan.model.name})  |  "
            f"Lazy Skills: {scan.lazy_pool_tokens:,} tok  |  Reclaimable: {scan.reclaimable_tokens:,} tok</text>",
            f'  <rect x="{width - pad - 134}" y="22" width="134" height="44" rx="10" fill="{grade_fill}" fill-opacity="0.18" stroke="{grade_fill}" stroke-width="1.5"/>',
            f'  <text x="{width - pad - 67}" y="50" text-anchor="middle" fill="{grade_fill}" font-family="system-ui,sans-serif" font-size="20" font-weight="800">'
            f"{html.escape(scan.grade)} · {scan.score}</text>",
            f'  <text x="{pad}" y="94" fill="#64748b" font-family="system-ui,sans-serif" font-size="12" font-weight="600">'
            "ICICLE HIERARCHY (Workspace → Surface → Server / Rule File → MCP Tool / Section → Schema Property)</text>",
            *rects,
            *diag_svg,
            *trace_svg,
            "</svg>",
        ]
    )


def render_interactive_html(
    scan: ScanReport | None = None,
    trace: TraceReport | None = None,
) -> str:
    """Render a zero-CDN, single-file interactive HTML flamegraph & cache-autopsy dashboard."""
    payload = {
        "version": __version__,
        "scan": scan.to_dict() if scan else None,
        "trace": trace.to_dict() if trace else None,
    }
    # Escape every `<` so embedded JSON can neither close `<script>` nor enter `<!--` escape states
    safe_json = json.dumps(payload, ensure_ascii=False).replace("<", "\\u003c")
    title = (scan.workspace if scan else (trace.source if trace else "tokflame"))

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>tokflame — {html.escape(title)}</title>
<style>
  :root {{
    --bg: #0b1120; --panel: #111827; --border: #1f2937; --text: #f8fafc;
    --muted: #94a3b8; --accent: #f97316; --ok: #10b981; --warn: #f59e0b; --err: #ef4444;
  }}
  * {{ box-sizing: border-box; }}
  body {{
    margin: 0; padding: 24px; background: var(--bg); color: var(--text);
    font-family: system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
  }}
  .wrap {{ max-width: 1240px; margin: 0 auto; }}
  header {{
    display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center;
    gap: 16px; padding: 20px 24px; background: var(--panel); border: 1px solid var(--border);
    border-radius: 14px; margin-bottom: 18px;
  }}
  h1 {{ margin: 0; font-size: 1.35rem; }}
  .sub {{ color: var(--muted); font-size: 0.9rem; margin-top: 4px; font-family: ui-monospace, Consolas, monospace; }}
  .kpis {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(210px, 1fr)); gap: 12px; margin-bottom: 18px; }}
  .kpi {{ background: var(--panel); border: 1px solid var(--border); border-radius: 12px; padding: 16px; }}
  .kpi .lbl {{ color: var(--muted); font-size: 0.78rem; text-transform: uppercase; letter-spacing: 0.05em; }}
  .kpi .val {{ font-size: 1.45rem; font-weight: 800; margin-top: 6px; font-family: ui-monospace, Consolas, monospace; }}
  .card {{ background: var(--panel); border: 1px solid var(--border); border-radius: 14px; padding: 20px; margin-bottom: 18px; }}
  .toolbar {{ display: flex; flex-wrap: wrap; gap: 10px; justify-content: space-between; align-items: center; margin-bottom: 12px; }}
  input[type="search"] {{
    background: #0f172a; border: 1px solid #334155; color: var(--text); border-radius: 8px;
    padding: 8px 12px; min-width: 260px; font-family: ui-monospace, Consolas, monospace;
  }}
  button {{
    background: #1e293b; color: var(--text); border: 1px solid #334155; border-radius: 8px;
    padding: 7px 12px; cursor: pointer; font-weight: 600;
  }}
  button:hover {{ border-color: var(--accent); }}
  #crumbs {{ font-family: ui-monospace, Consolas, monospace; font-size: 0.85rem; color: var(--muted); margin-bottom: 10px; }}
  #flame {{ position: relative; width: 100%; overflow: hidden; }}
  .row {{ position: relative; height: 34px; margin-bottom: 4px; width: 100%; }}
  .bar {{
    position: absolute; top: 0; height: 34px; border-radius: 5px; padding: 0 8px;
    line-height: 34px; font-size: 12px; font-family: ui-monospace, Consolas, monospace;
    font-weight: 600; color: #fff; overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
    cursor: pointer; border: 1px solid rgba(15,23,42,0.75); transition: filter 0.12s;
  }}
  .bar:hover {{ filter: brightness(1.16); }}
  .bar.dim {{ opacity: 0.25; }}
  .diag {{ border-left: 4px solid var(--warn); background: #0f172a; padding: 12px 14px; border-radius: 8px; margin-bottom: 10px; }}
  .diag.error {{ border-left-color: var(--err); }}
  .diag.info {{ border-left-color: #38bdf8; }}
  .diag-head {{ font-weight: 700; display: flex; justify-content: space-between; gap: 8px; }}
  .mono {{ font-family: ui-monospace, Consolas, monospace; font-size: 0.84rem; color: var(--muted); }}
  table {{ width: 100%; border-collapse: collapse; font-family: ui-monospace, Consolas, monospace; font-size: 0.86rem; }}
  th, td {{ text-align: left; padding: 8px 10px; border-bottom: 1px solid var(--border); }}
  th {{ color: var(--muted); }}
</style>
</head>
<body>
<div class="wrap">
  <header>
    <div>
      <h1>🔥 tokflame Context &amp; Prompt-Cache Flamegraph</h1>
      <div class="sub" id="subtitle">100% local offline profile · zero telemetry</div>
    </div>
    <div id="gradeBadge" style="font-size:1.5rem;font-weight:800;padding:8px 16px;border-radius:10px;border:1px solid #334155;"></div>
  </header>

  <div class="kpis" id="kpis"></div>

  <div class="card">
    <div class="toolbar">
      <strong>Interactive Icicle Flamegraph (click any block to zoom)</strong>
      <div>
        <input type="search" id="searchBox" placeholder="Filter tool, MCP server, rule...">
        <button id="resetBtn" type="button">Reset Zoom</button>
      </div>
    </div>
    <div id="crumbs"></div>
    <div id="flame"></div>
  </div>

  <div class="card" id="diagCard" style="display:none;">
    <h3 style="margin-top:0;">Actionable Context &amp; Security Diagnostics</h3>
    <div id="diagList"></div>
  </div>

  <div class="card" id="traceCard" style="display:none;">
    <h3 style="margin-top:0;">Turn-by-Turn Prefix KV-Cache Autopsy</h3>
    <div id="bustList" style="margin-bottom:14px;"></div>
    <table>
      <thead><tr><th>Turn</th><th>Label</th><th>Total</th><th>Cached</th><th>Uncached</th><th>Hit %</th><th>USD</th></tr></thead>
      <tbody id="turnRows"></tbody>
    </table>
  </div>
</div>
<script>
const DATA = {safe_json};
const COLORS = {{
  workspace:"#334155", trace:"#334155", surface:"#ea580c", mcp_server:"#dc2626",
  mcp_tool:"#f97316", schema_prop:"#fb923c", rule_file:"#d97706", section:"#f59e0b",
  skill:"#0d9488", system:"#d97706", tools:"#dc2626", tool_result:"#ea580c",
  image:"#e11d48", user:"#0284c7", assistant:"#7c3aed"
}};

const activeTree = (DATA.scan && DATA.scan.tree) ? DATA.scan.tree : (DATA.trace ? DATA.trace.tree : null);
let zoomStack = activeTree ? [activeTree] : [];
let query = "";

function fmt(n) {{ return Number(n || 0).toLocaleString("en-US"); }}

function initHeader() {{
  const s = DATA.scan ? DATA.scan.summary : null;
  const t = DATA.trace ? DATA.trace.summary : null;
  const score = s ? s.score : (t ? t.score : 100);
  const grade = s ? s.grade : (t ? t.grade : "A+");
  const badge = document.getElementById("gradeBadge");
  const col = score >= 85 ? "#10b981" : (score >= 65 ? "#f59e0b" : "#ef4444");
  badge.style.color = col; badge.style.borderColor = col;
  badge.textContent = grade + " · " + score + "/100";

  const kpis = [];
  if (s) {{
    document.getElementById("subtitle").textContent =
      "Workspace: " + DATA.scan.workspace + " · Model: " + DATA.scan.model.name + " (" + fmt(DATA.scan.model.context_window) + " window)";
    kpis.push(["Cold-Start Tokens", fmt(s.cold_start_tokens) + " (" + s.context_utilization_pct + "%)"]);
    kpis.push(["Reclaimable Bloat", fmt(s.reclaimable_tokens) + " tok ($" + s.reclaimable_uncached_100_turn_usd + " / 100 turns)"]);
    kpis.push(["Lazy Skill Pool", fmt(s.lazy_pool_tokens) + " tok"]);
    kpis.push(["100-Turn Prefix Cost", "$" + s.uncached_100_turn_usd + " / $" + s.cached_100_turn_usd]);
  }}
  if (t) {{
    kpis.push(["Session Cache Hit Rate", t.overall_cache_hit_pct + "%"]);
    kpis.push(["Avoidable Bust Waste", "$" + t.avoidable_bust_cost_usd + " (" + t.bust_count + " events)"]);
  }}
  const kpiEl = document.getElementById("kpis");
  kpiEl.innerHTML = "";
  for (const [lbl, val] of kpis) {{
    const d = document.createElement("div"); d.className = "kpi";
    const l = document.createElement("div"); l.className = "lbl"; l.textContent = lbl;
    const v = document.createElement("div"); v.className = "val"; v.textContent = val;
    d.append(l, v); kpiEl.appendChild(d);
  }}
}}

function renderFlame() {{
  const container = document.getElementById("flame");
  const crumbs = document.getElementById("crumbs");
  container.innerHTML = "";
  if (!zoomStack.length) return;
  const root = zoomStack[zoomStack.length - 1];
  const baseTokens = Math.max(1, root.tokens);

  crumbs.textContent = zoomStack.map(n => n.name).join("  ›  ");
  const rows = [];
  function walk(node, depth, leftPct, widthPct) {{
    if (depth > 6 || widthPct < 0.35) return;
    if (!rows[depth]) rows[depth] = [];
    rows[depth].push({{ node, leftPct, widthPct }});
    let cur = leftPct;
    const denom = Math.max(1, node.tokens);
    for (const ch of (node.children || [])) {{
      if (!ch.tokens) continue;
      const w = (ch.tokens / denom) * widthPct;
      walk(ch, depth + 1, cur, w);
      cur += w;
    }}
  }}
  walk(root, 0, 0, 100);

  for (const rItems of rows) {{
    if (!rItems) continue;
    const rowDiv = document.createElement("div");
    rowDiv.className = "row";
    for (const item of rItems) {{
      const b = document.createElement("div");
      b.className = "bar";
      if (query && !item.node.name.toLowerCase().includes(query) && !(item.node.path || "").toLowerCase().includes(query)) {{
        b.classList.add("dim");
      }}
      b.style.left = item.leftPct.toFixed(3) + "%";
      b.style.width = Math.max(0.25, item.widthPct - 0.15).toFixed(3) + "%";
      b.style.background = COLORS[item.node.kind] || "#f97316";
      const pct = ((item.node.tokens / baseTokens) * 100).toFixed(1);
      b.title = item.node.name + " — " + fmt(item.node.tokens) + " eager tokens (" + pct + "%)" +
        (item.node.lazy_tokens ? " | +" + fmt(item.node.lazy_tokens) + " lazy" : "");
      b.textContent = item.widthPct > 4.5 ? (item.node.name + " (" + fmt(item.node.tokens) + ")") : "";
      b.addEventListener("click", () => {{
        zoomStack.push(item.node);
        renderFlame();
      }});
      rowDiv.appendChild(b);
    }}
    container.appendChild(rowDiv);
  }}
}}

function renderDiagnostics() {{
  if (!DATA.scan || !DATA.scan.diagnostics || !DATA.scan.diagnostics.length) return;
  document.getElementById("diagCard").style.display = "block";
  const list = document.getElementById("diagList");
  for (const d of DATA.scan.diagnostics) {{
    const card = document.createElement("div");
    card.className = "diag " + d.severity;
    const head = document.createElement("div"); head.className = "diag-head";
    const left = document.createElement("span");
    left.textContent = "[" + d.rule_id + " · " + d.severity.toUpperCase() + "] " + d.title;
    const right = document.createElement("span"); right.className = "mono";
    right.textContent = d.wasted_tokens ? ("-" + fmt(d.wasted_tokens) + " tok") : "";
    head.append(left, right);
    const loc = document.createElement("div"); loc.className = "mono"; loc.textContent = d.location + ":" + d.line;
    const msg = document.createElement("div"); msg.style.margin = "6px 0"; msg.textContent = d.message;
    const fix = document.createElement("div"); fix.className = "mono"; fix.textContent = "Fix: " + d.remediation;
    card.append(head, loc, msg, fix);
    list.appendChild(card);
  }}
}}

function renderTrace() {{
  if (!DATA.trace) return;
  document.getElementById("traceCard").style.display = "block";
  const bustList = document.getElementById("bustList");
  for (const b of (DATA.trace.busts || [])) {{
    const card = document.createElement("div"); card.className = "diag error";
    const h = document.createElement("div"); h.className = "diag-head";
    h.textContent = "Turn " + b.turn_index + " · " + b.reason_code + " (" + fmt(b.invalidated_tokens) + " tok / $" + b.avoidable_cost_usd.toFixed(4) + ")";
    const m = document.createElement("div"); m.style.margin = "4px 0"; m.textContent = b.summary;
    const f = document.createElement("div"); f.className = "mono"; f.textContent = "Fix: " + b.remediation;
    card.append(h, m, f); bustList.appendChild(card);
  }}
  const tbody = document.getElementById("turnRows");
  for (const t of (DATA.trace.turns || [])) {{
    const tr = document.createElement("tr");
    for (const cell of ["T" + t.turn_index, t.label, fmt(t.total_prompt_tokens), fmt(t.cached_prefix_tokens), fmt(t.uncached_prompt_tokens), t.cache_hit_pct + "%", "$" + t.turn_cost_usd.toFixed(4)]) {{
      const td = document.createElement("td"); td.textContent = cell; tr.appendChild(td);
    }}
    tbody.appendChild(tr);
  }}
}}

document.getElementById("resetBtn").addEventListener("click", () => {{
  if (activeTree) {{ zoomStack = [activeTree]; renderFlame(); }}
}});
document.getElementById("searchBox").addEventListener("input", (e) => {{
  query = e.target.value.trim().toLowerCase();
  renderFlame();
}});

initHeader(); renderFlame(); renderDiagnostics(); renderTrace();
</script>
</body>
</html>
"""


def render_mcp_usage_text(report: McpUsageReport, *, top: int = 20) -> str:
    """Render per-server runtime cost of MCP processes spawned by agent sessions."""
    mib = 1024 * 1024
    lines = [
        f"tokflame v{__version__} — MCP Runtime Cost ({report.host_sessions} running agent process(es))",
        "=" * 78,
    ]
    if not report.servers:
        lines.append("  No MCP server processes found under running agent sessions.")
        return "\n".join(lines)

    lines.append(f"  {'Server':<34} {'Inst':>5} {'Sess':>5} {'Procs':>6} {'Total MB':>10} {'Avg MB':>8}")
    for s in report.servers[: max(1, top)]:
        lines.append(
            f"  {s.label[:34]:<34} {s.instances:>5} {s.sessions:>5} {s.processes:>6} "
            f"{s.total_rss_bytes / mib:>10,.0f} {s.avg_rss_bytes / mib:>8,.0f}"
        )
    hidden = len(report.servers) - max(1, top)
    if hidden > 0:
        lines.append(f"  ... +{hidden} more server(s)")
    lines.append("-" * 78)
    lines.append(
        f"  Total: {report.total_instances} instance(s), {report.total_processes} process(es), "
        f"{report.total_rss_bytes / mib:,.0f} MB"
    )
    dup = [s.label for s in report.servers if s.instances >= 2]
    if dup:
        lines.append("")
        lines.append(
            "Hint: " + ", ".join(dup[:5]) + (" ..." if len(dup) > 5 else "")
            + " start once per session. Run them once as a shared HTTP server, "
            "or enable them only in the projects that need them."
        )
    return "\n".join(lines)
