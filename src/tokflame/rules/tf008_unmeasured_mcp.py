"""TF008: a configured MCP server whose tool schemas were never measured."""

from __future__ import annotations

from tokflame.models import Diagnostic, FlameNode, Severity
from tokflame.rules.base import Rule, RuleTargetText, snapshot_filename


def unmeasured_finding(target: RuleTargetText) -> Diagnostic:
    """TF008: a configured MCP server whose tool schemas were never measured."""
    name = str(target.meta.get("server_name", ""))
    snapshot = f".tokflame/mcp/{snapshot_filename(name)}"
    if target.meta.get("remote"):
        message = (
            f"Remote MCP server '{name}' has no tool-list snapshot, so its tool schemas are not "
            f"counted in the cold-start total."
        )
        fix = (
            f"Save the server's `tools/list` result as {snapshot} "
            f'(JSON: {{"server": "{name}", "tools": [...]}}) and commit it.'
        )
    else:
        message = (
            f"MCP server '{name}' is configured but its tool schemas were never measured, so they "
            f"are not counted in the cold-start total."
        )
        fix = (
            f"Run `tokflame snapshot --server {name}` once (it starts the server and saves "
            f"{snapshot}), or pass --probe-mcp on a config you trust."
        )
    return Diagnostic(
        rule_id="TF008",
        severity=Severity.INFO,
        title="MCP Server Schema Not Measured",
        message=message,
        location=target.location,
        remediation=fix,
    )


def check(root: FlameNode, targets: list[RuleTargetText]) -> list[Diagnostic]:
    return [unmeasured_finding(t) for t in targets if t.category == "mcp_unmeasured"]


RULE = Rule("TF008", "MCP server whose tool schemas were not measured", check)
