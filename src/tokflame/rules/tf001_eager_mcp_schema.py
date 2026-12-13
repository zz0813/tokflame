"""TF001: an MCP server whose tool schemas take thousands of tokens before turn 1."""

from __future__ import annotations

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
            tool_count = len(server_node.children)
            if tok >= ERROR_TOKENS:
                findings.append(
                    Diagnostic(
                        rule_id="TF001",
                        severity=Severity.ERROR,
                        title="Eager MCP Schema Explosion",
                        message=(
                            f"MCP server '{server_node.name}' injects {tok:,} eager schema tokens "
                            f"across {tool_count} tools on every cold turn."
                        ),
                        location=server_node.path or server_node.name,
                        wasted_tokens=round(tok * ERROR_RECLAIM_SHARE),
                        remediation=(
                            "Switch this MCP server to lazy/progressive tool loading (expose a "
                            "compact search/router tool first, or disable unused sub-tools)."
                        ),
                    )
                )
            elif tok >= WARNING_TOKENS:
                findings.append(
                    Diagnostic(
                        rule_id="TF001",
                        severity=Severity.WARNING,
                        title="Heavy Eager MCP Schema Footprint",
                        message=(
                            f"MCP server '{server_node.name}' consumes {tok:,} eager schema tokens "
                            f"({tool_count} tools) before turn 1."
                        ),
                        location=server_node.path or server_node.name,
                        wasted_tokens=round(tok * WARNING_RECLAIM_SHARE),
                        remediation=(
                            "Trim verbose property descriptions/examples or enable lazy MCP tool loading."
                        ),
                    )
                )
    return findings


RULE = Rule("TF001", "MCP server tool schemas too large for the cold start", check)
