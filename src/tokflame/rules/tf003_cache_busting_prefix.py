"""TF003: a timestamp or commit hash inside a static prompt prefix, which breaks prompt caching."""

from __future__ import annotations

import re

from tokflame.models import Diagnostic, FlameNode, Severity
from tokflame.rules.base import Rule, RuleTargetText, line_of_offset

# Volatile runtime tokens that bust prefix KV caches when embedded in static prompts/schemas
VOLATILE_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("ISO-8601 timestamp", re.compile(r"\b202\d-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}")),
    ("template timestamp macro", re.compile(r"\{\{\s*(?:NOW|CURRENT_TIME|TIMESTAMP|DATE|UUID)\s*\}\}", re.I)),
    ("shell date/commit substitution", re.compile(r"\$\(\s*(?:date|git\s+rev-parse|uuidgen)\b[^)]*\)")),
]
CATEGORIES = frozenset({"rule_file", "skill_frontmatter", "mcp_tool"})
MAX_WASTED_TOKENS = 400


def check(root: FlameNode, targets: list[RuleTargetText]) -> list[Diagnostic]:
    findings: list[Diagnostic] = []
    for target in targets:
        if target.category not in CATEGORIES:
            continue
        for label, pattern in VOLATILE_PATTERNS:
            m = pattern.search(target.text)
            if m is None:
                continue
            findings.append(
                Diagnostic(
                    rule_id="TF003",
                    severity=Severity.WARNING,
                    title="Prompt-Cache Busting Dynamic Prefix",
                    message=(
                        f"Found volatile {label} ('{m.group(0)[:36]}') inside static prefix "
                        f"'{target.location}', invalidating prefix KV cache on reload."
                    ),
                    location=target.location,
                    line=line_of_offset(target.text, m.start()) + target.line_offset,
                    wasted_tokens=min(target.tokens, MAX_WASTED_TOKENS),
                    remediation=(
                        "Move volatile timestamps/commit SHAs out of static system rules "
                        "or append them strictly at the tail of the latest user turn."
                    ),
                )
            )
            break
    return findings


RULE = Rule("TF003", "Timestamp or commit hash inside a cached prompt prefix", check)
