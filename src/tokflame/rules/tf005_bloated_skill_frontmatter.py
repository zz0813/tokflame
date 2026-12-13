"""TF005: a SKILL.md frontmatter (loaded every turn) that is too long."""

from __future__ import annotations

from tokflame.models import Diagnostic, FlameNode, Severity
from tokflame.rules.base import Rule, RuleTargetText

MAX_TOKENS = 180
# A crisp trigger description fits in about this many tokens; the rest can move to the body.
TARGET_TOKENS = 100
MIN_WASTED_TOKENS = 40


def check(root: FlameNode, targets: list[RuleTargetText]) -> list[Diagnostic]:
    findings: list[Diagnostic] = []
    for target in targets:
        if target.category != "skill_frontmatter" or target.tokens <= MAX_TOKENS:
            continue
        findings.append(
            Diagnostic(
                rule_id="TF005",
                severity=Severity.WARNING,
                title="Bloated Skill Frontmatter Description",
                message=(
                    f"Skill frontmatter in '{target.location}' costs {target.tokens:,} eager tokens "
                    f"(threshold {MAX_TOKENS} tokens); frontmatter is loaded on every turn."
                ),
                location=target.location,
                wasted_tokens=max(MIN_WASTED_TOKENS, target.tokens - TARGET_TOKENS),
                remediation=(
                    "Keep YAML `description` to 1-2 crisp trigger sentences and move detailed "
                    "examples/workflows below `---` into the lazy-loaded Markdown body."
                ),
            )
        )
    return findings


RULE = Rule("TF005", "Skill frontmatter too long", check)
