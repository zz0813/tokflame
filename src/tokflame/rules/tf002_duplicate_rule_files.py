"""TF002: two agent rule files (AGENTS.md, CLAUDE.md, ...) that repeat each other."""

from __future__ import annotations

import re

from tokflame.agents import SHARED
from tokflame.models import Diagnostic, FlameNode, Severity
from tokflame.rules.base import Rule, RuleTargetText

# Files shorter than this are pointers or stubs, not worth comparing.
MIN_TOKENS = 80
# Share of shared 4-word sequences (Jaccard) from which two files count as duplicates.
MIN_OVERLAP = 0.40
# CJK has no spaces between words, so its runs become character bigrams; every other script
# (Latin, Cyrillic, Arabic, ...) is split into words.
_CJK = "\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af"
_TOKEN_RE = re.compile(rf"(?P<cjk>[{_CJK}]+)|(?P<word>[^\W{_CJK}]{{2,}})")


def word_shingles(text: str, k: int = 4) -> set[str]:
    words: list[str] = []
    for match in _TOKEN_RE.finditer(text.lower()):
        tok = match.group(0)
        if match.lastgroup == "cjk" and len(tok) > 1:
            words.extend(tok[i : i + 2] for i in range(len(tok) - 1))
        else:
            words.append(tok)
    if len(words) < k:
        return set()  # too short to compare: a few shared tool names are not a duplicate
    return {" ".join(words[i : i + k]) for i in range(len(words) - k + 1)}


def target_agents(target: RuleTargetText) -> set[str]:
    """Agents that load a rule file; an unknown owner counts as every agent."""
    agents = target.meta.get("agents")
    if not isinstance(agents, list) or not agents or SHARED in agents:
        return {SHARED}
    return {str(a) for a in agents}


def check(root: FlameNode, targets: list[RuleTargetText]) -> list[Diagnostic]:
    findings: list[Diagnostic] = []
    rule_targets = [t for t in targets if t.category == "rule_file" and t.tokens >= MIN_TOKENS]
    shingle_cache = {t.location: word_shingles(t.text) for t in rule_targets}
    for i in range(len(rule_targets)):
        for j in range(i + 1, len(rule_targets)):
            a, b = rule_targets[i], rule_targets[j]
            sa, sb = shingle_cache[a.location], shingle_cache[b.location]
            if not sa or not sb:
                continue
            union = len(sa | sb)
            if union == 0:
                continue
            jaccard = len(sa & sb) / union
            if jaccard < MIN_OVERLAP:
                continue
            dup_tokens = round(min(a.tokens, b.tokens) * min(1.0, jaccard + 0.15))
            agents_a, agents_b = target_agents(a), target_agents(b)
            if SHARED in agents_a or SHARED in agents_b:
                both = sorted((agents_a | agents_b) - {SHARED}) or ["every agent"]
            else:
                both = sorted(agents_a & agents_b)
            if both:
                # One agent session reads both files, so the overlap is paid every session.
                severity = Severity.WARNING
                wasted = dup_tokens
                cost = f"{', '.join(both)} load both, so ~{dup_tokens:,} tokens are paid twice per session"
            else:
                # Different agents read each file: no context cost, but two copies to keep in sync.
                severity = Severity.INFO
                wasted = 0
                cost = "no single agent loads both, so this costs no context tokens, but the copies can drift apart"
            findings.append(
                Diagnostic(
                    rule_id="TF002",
                    severity=severity,
                    title="Duplicate Cross-Agent Rule Files",
                    message=(
                        f"'{a.location}' and '{b.location}' share {jaccard:.0%} 4-gram overlap ({cost})."
                    ),
                    location=f"{a.location} <-> {b.location}",
                    wasted_tokens=wasted,
                    remediation=(
                        "Keep AGENTS.md as the single canonical instruction file and symlink or "
                        "use a 1-line '@AGENTS.md' pointer in agent-specific files."
                    ),
                )
            )
    return findings


RULE = Rule("TF002", "Agent rule files that repeat each other", check)
