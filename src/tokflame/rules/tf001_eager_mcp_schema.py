"""TF001: an MCP server whose tool schemas take thousands of tokens before turn 1."""

from __future__ import annotations

from tokflame.agents import MCP_TOOL_SEARCH_AGENTS, defers_mcp_tools
from tokflame.models import Diagnostic, FlameNode, Severity
from tokflame.rules.base import Rule, RuleTargetText

# Token totals are real (o200k_base or the calibrated estimate), not characters.
ERROR_TOKENS = 5_000
WARNING_TOKENS = 2_500
# Share of the schema that lazy loading typically removes from the cold start.
ERROR_RECLAIM_SHARE = 0.85
WARNING_RECLAIM_SHARE = 0.75


def check(root: FlameNode, targets: list[RuleTargetText]) -> list[Diagnostic]:
    findings: list[Diagnostic] = []
    for surface in root.children:
        if surface.meta.get("surface") != "mcp":
            continue
        for server_node in surface.children:
            tok = server_node.total_tokens
            if tok < WARNING_TOKENS:
                continue
            agents = server_node.meta.get("agents") or []
            if isinstance(agents, list) and defers_mcp_tools(agents):
                findings.append(_may_load(server_node, tok, ", ".join(agents)))
            else:
                deferring = sorted(a for a in agents if a in MCP_TOOL_SEARCH_AGENTS) if isinstance(agents, list) else []
                findings.append(_loads_up_front(server_node, tok, deferring))
    return findings


def _loads_up_front(server_node: FlameNode, tok: int, deferring: list[str]) -> Diagnostic:
    tool_count = len(server_node.children)
    location = server_node.path or server_node.name
    # e.g. `.mcp.json`: Copilot loads it up front, Claude Code defers it with tool search
    note = (
        f" ({', '.join(deferring)} defers these until a tool is used, by default on supported models.)"
        if deferring
        else ""
    )
    if tok >= ERROR_TOKENS:
        return Diagnostic(
            rule_id="TF001",
            severity=Severity.ERROR,
            title="Eager MCP Schema Explosion",
            message=(
                f"MCP server '{server_node.name}' injects {tok:,} eager schema tokens "
                f"across {tool_count} tools on every cold turn.{note}"
            ),
            location=location,
            wasted_tokens=round(tok * ERROR_RECLAIM_SHARE),
            remediation=(
                "Switch this MCP server to lazy/progressive tool loading (expose a "
                "compact search/router tool first, or disable unused sub-tools)."
            ),
        )
    return Diagnostic(
        rule_id="TF001",
        severity=Severity.WARNING,
        title="Heavy Eager MCP Schema Footprint",
        message=(
            f"MCP server '{server_node.name}' consumes {tok:,} eager schema tokens "
            f"({tool_count} tools) before turn 1.{note}"
        ),
        location=location,
        wasted_tokens=round(tok * WARNING_RECLAIM_SHARE),
        remediation="Trim verbose property descriptions/examples or enable lazy MCP tool loading.",
    )


def _may_load(server_node: FlameNode, tok: int, agents: str) -> Diagnostic:
    """A server only agents with MCP tool search read: its schemas load up front only when that is off.

    One level lower than an eagerly loaded server, and no reclaimable tokens, because on the
    default setup the agent already loads these schemas on demand.
    """
    tool_count = len(server_node.children)
    return Diagnostic(
        rule_id="TF001",
        severity=Severity.WARNING if tok >= ERROR_TOKENS else Severity.INFO,
        title="Large MCP Schema May Load Up Front",
        message=(
            f"MCP server '{server_node.name}' has {tok:,} schema tokens across {tool_count} tools. "
            f"{agents} defers MCP tool schemas until they are used (tool search) by default on "
            f"supported models, so they may not load at session start; they do when tool search "
            f"is off or unavailable."
        ),
        location=server_node.path or server_node.name,
        wasted_tokens=0,
        remediation=(
            "If tool search is off in your setup, trim verbose property descriptions or disable "
            "unused tools; either way, smaller schemas cost less each time a tool is loaded."
        ),
    )


RULE = Rule("TF001", "MCP server tool schemas too large for the cold start", check)
