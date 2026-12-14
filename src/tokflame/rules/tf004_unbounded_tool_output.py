"""TF004: an MCP list/search tool with no limit, page or cursor parameter."""

from __future__ import annotations

import re

from tokflame.models import Diagnostic, FlameNode, Severity
from tokflame.rules.base import Rule, RuleTargetText

LIST_LIKE_TOOL_RE = re.compile(r"(?:list|search|query|grep|find|logs|events|history|fetch|dump)", re.I)
PAGINATION_PROP_RE = re.compile(
    r"^(?:limit|max_results|maxResults|max_chars|maxChars|page|page_size|pageSize|cursor|top|head|count|per_page)$"
)


def check(root: FlameNode, targets: list[RuleTargetText]) -> list[Diagnostic]:
    findings: list[Diagnostic] = []
    for target in targets:
        if target.category != "mcp_tool":
            continue
        tool_name = str(target.meta.get("tool_name", ""))
        raw_prop_names = target.meta.get("prop_names", [])
        prop_names = [str(p) for p in raw_prop_names] if isinstance(raw_prop_names, list) else []
        desc = str(target.meta.get("description", ""))
        if not (LIST_LIKE_TOOL_RE.search(tool_name) or LIST_LIKE_TOOL_RE.search(desc[:120])):
            continue
        if any(PAGINATION_PROP_RE.match(p) for p in prop_names):
            continue
        findings.append(
            Diagnostic(
                rule_id="TF004",
                severity=Severity.INFO,
                title="Unbounded MCP Tool Output Contract",
                message=(
                    f"Collection/search tool '{tool_name}' exposes no pagination or "
                    f"truncation parameter (e.g. limit, maxResults, maxChars, cursor)."
                ),
                location=target.location,
                wasted_tokens=0,
                remediation=(
                    "Add a bounded `limit` / `maxChars` schema property with a safe default "
                    "to prevent multi-megabyte tool outputs from saturating turn history."
                ),
            )
        )
    return findings


RULE = Rule("TF004", "MCP list or search tool without a limit parameter", check)
