"""Deterministic context-efficiency and MCP tool-poisoning diagnostic engine.

Each rule lives in its own module under `tokflame.rules` (one file per rule id, with its
thresholds as module constants). This module runs them, removes duplicate findings, sorts
them and scores the workspace.
"""

from __future__ import annotations

from tokflame.models import Diagnostic, FlameNode, Severity
from tokflame.rules import RULES
from tokflame.rules.base import RuleTargetText, snapshot_filename
from tokflame.rules.tf006_hidden_unicode_and_injection import find_hidden_unicode

__all__ = [
    "RuleTargetText",
    "compute_score_and_grade",
    "find_hidden_unicode",
    "run_diagnostics",
    "score_to_grade",
    "snapshot_filename",
]

_SEVERITY_RANK = {Severity.ERROR: 0, Severity.WARNING: 1, Severity.INFO: 2}


def run_diagnostics(
    root: FlameNode,
    targets: list[RuleTargetText],
) -> list[Diagnostic]:
    """Run TF001..TF008 deterministic checks over workspace artifacts and flame nodes."""
    findings: list[Diagnostic] = []
    for rule in RULES:
        findings.extend(rule.check(root, targets))
    findings = list(dict.fromkeys(findings))  # identical findings from overlapping targets
    findings.sort(
        key=lambda d: (_SEVERITY_RANK[d.severity], -d.wasted_tokens, d.rule_id, d.location)
    )
    return findings


def compute_score_and_grade(
    cold_start_tokens: int,
    context_window: int,
    diagnostics: list[Diagnostic],
) -> tuple[int, str]:
    """Compute a deterministic 0-100 Lighthouse-style context health score and grade."""
    penalty = 0.0

    # Cold-start budget utilization penalty (ideal cold start <= 6% of context window)
    ratio = cold_start_tokens / max(1, context_window)
    if ratio > 0.05:
        penalty += min(40.0, (ratio - 0.05) * 220.0)

    for diag in diagnostics:
        if diag.rule_id == "TF008":
            continue  # a gap in measurement, reported separately, not a defect in the workspace
        if diag.rule_id == "TF006" and diag.severity == Severity.ERROR:
            penalty += 25.0
        elif diag.severity == Severity.ERROR:
            penalty += 16.0
        elif diag.severity == Severity.WARNING:
            penalty += 8.0
        else:
            penalty += 2.0

    score = max(0, min(100, round(100.0 - penalty)))
    return score, score_to_grade(score)


def score_to_grade(score: int) -> str:
    """Convert 0-100 numeric health score to letter grade."""
    if score >= 95:
        return "A+"
    if score >= 88:
        return "A"
    if score >= 78:
        return "B"
    if score >= 65:
        return "C"
    if score >= 50:
        return "D"
    return "F"
