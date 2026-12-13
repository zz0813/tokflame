"""Shared types for diagnostic rules: the text a rule inspects and the rule itself."""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass

from tokflame.models import Diagnostic, FlameNode


@dataclass(frozen=True, slots=True)
class RuleTargetText:
    """Normalized text artifact inspected by diagnostic rules."""

    location: str
    category: str  # rule_file | skill_frontmatter | skill_body | mcp_tool | mcp_server_config | mcp_unmeasured
    text: str
    tokens: int
    meta: dict[str, object]
    line_offset: int = 0  # file lines that precede `text` (e.g. skill body after frontmatter)


@dataclass(frozen=True, slots=True)
class Rule:
    """A diagnostic rule: its id, a one-line summary and the function that finds its issues.

    `check` gets the workspace's context tree (for per-server token totals) and every text
    artifact the scanner collected, and returns its findings in any order; the engine
    deduplicates and sorts them.
    """

    rule_id: str
    summary: str
    check: Callable[[FlameNode, list[RuleTargetText]], list[Diagnostic]]


def line_of_offset(text: str, offset: int) -> int:
    """1-based line number of a character offset."""
    return text.count("\n", 0, max(0, offset)) + 1


def snapshot_filename(server_name: str) -> str:
    """File name of a server's tool-list snapshot under `.tokflame/mcp/`."""
    safe = re.sub(r"[^A-Za-z0-9._-]+", "_", server_name).strip("._") or "server"
    return f"{safe}.tools.json"
