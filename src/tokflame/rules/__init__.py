"""Diagnostic rules, one module per rule id.

To add a rule: copy the smallest module here (tf005_bloated_skill_frontmatter.py is a good
start), give it the next id, add its RULE to RULES below, and add tests under tests/.
"""

from __future__ import annotations

from tokflame.rules import (
    tf001_eager_mcp_schema,
    tf002_duplicate_rule_files,
    tf003_cache_busting_prefix,
    tf004_unbounded_tool_output,
    tf005_bloated_skill_frontmatter,
    tf006_hidden_unicode_and_injection,
    tf007_per_session_mcp_duplication,
    tf008_unmeasured_mcp,
)
from tokflame.rules.base import Rule, RuleTargetText

RULES: tuple[Rule, ...] = (
    tf001_eager_mcp_schema.RULE,
    tf002_duplicate_rule_files.RULE,
    tf003_cache_busting_prefix.RULE,
    tf004_unbounded_tool_output.RULE,
    tf005_bloated_skill_frontmatter.RULE,
    tf006_hidden_unicode_and_injection.RULE,
    tf007_per_session_mcp_duplication.RULE,
    tf008_unmeasured_mcp.RULE,
)

__all__ = ["RULES", "Rule", "RuleTargetText"]
