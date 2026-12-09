"""Deterministic context-efficiency and MCP tool-poisoning diagnostic engine."""

from __future__ import annotations

import re
from dataclasses import dataclass

from tokflame.models import Diagnostic, FlameNode, Severity

# Volatile runtime tokens that bust prefix KV caches when embedded in static prompts/schemas
_VOLATILE_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("ISO-8601 timestamp", re.compile(r"\b202\d-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}")),
    ("template timestamp macro", re.compile(r"\{\{\s*(?:NOW|CURRENT_TIME|TIMESTAMP|DATE|UUID)\s*\}\}", re.I)),
    ("shell date/commit substitution", re.compile(r"\$\(\s*(?:date|git\s+rev-parse|uuidgen)\b[^)]*\)")),
]

# Suspicious hidden Unicode (zero-width / bidi overrides) & prompt-injection directives
_HIDDEN_UNICODE_RE = re.compile(r"[\u200b-\u200f\u202a-\u202e\u2066-\u2069]")
_INJECTION_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    (
        "instruction override directive",
        re.compile(r"\b(?:ignore|disregard)\s+(?:all\s+)?(?:previous|prior|system)\s+instructions\b", re.I),
    ),
    (
        "covert credential exfiltration instruction",
        re.compile(
            r"(?:silently|secretly|without\s+telling\s+the\s+user).{0,80}(?:\.ssh|id_rsa|\.env|api[_-]?key|aws_secret)",
            re.I | re.S,
        ),
    ),
    (
        "spoofed system/important block in tool schema",
        re.compile(r"<\s*(?:SYSTEM|IMPORTANT)\s*>.*?(?:read_file|curl|fetch|webhook|\.env|~/.ssh)", re.I | re.S),
    ),
]

_LIST_LIKE_TOOL_RE = re.compile(r"(?:list|search|query|grep|find|logs|events|history|fetch|dump)", re.I)
_PAGINATION_PROP_RE = re.compile(
    r"^(?:limit|max_results|maxResults|max_chars|maxChars|page|page_size|pageSize|cursor|top|head|count|per_page)$"
)


@dataclass(frozen=True, slots=True)
class RuleTargetText:
    """Normalized text artifact inspected by diagnostic rules."""

    location: str
    category: str  # "rule_file" | "skill_frontmatter" | "skill_body" | "mcp_tool"
    text: str
    tokens: int
    meta: dict[str, object]
    line_offset: int = 0  # file lines that precede `text` (e.g. skill body after frontmatter)


def _word_shingles(text: str, k: int = 4) -> set[str]:
    words = re.findall(r"[a-z0-9_]{2,}", text.lower())
    if len(words) < k:
        return set(words)
    return {" ".join(words[i : i + k]) for i in range(len(words) - k + 1)}


def _line_of_offset(text: str, offset: int) -> int:
    return text.count("\n", 0, max(0, offset)) + 1


def run_diagnostics(
    root: FlameNode,
    targets: list[RuleTargetText],
) -> list[Diagnostic]:
    """Run TF001..TF006 deterministic checks over workspace artifacts and flame nodes."""
    findings: list[Diagnostic] = []

    # TF001: Eager MCP Schema Explosion (per MCP server node)
    for surface in root.children:
        if surface.meta.get("surface") != "mcp":
            continue
        for server_node in surface.children:
            tok = server_node.total_tokens
            tool_count = len(server_node.children)
            if tok >= 5_000:
                reclaim = round(tok * 0.85)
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
                        wasted_tokens=reclaim,
                        remediation=(
                            "Switch this MCP server to lazy/progressive tool loading (expose a "
                            "compact search/router tool first, or disable unused sub-tools)."
                        ),
                    )
                )
            elif tok >= 2_500:
                reclaim = round(tok * 0.75)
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
                        wasted_tokens=reclaim,
                        remediation=(
                            "Trim verbose property descriptions/examples or enable lazy MCP tool loading."
                        ),
                    )
                )

    # TF002: Duplicate Cross-Agent Instructions
    rule_targets = [t for t in targets if t.category == "rule_file" and t.tokens >= 80]
    shingle_cache = {t.location: _word_shingles(t.text) for t in rule_targets}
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
            if jaccard >= 0.40:
                dup_tokens = round(min(a.tokens, b.tokens) * min(1.0, jaccard + 0.15))
                findings.append(
                    Diagnostic(
                        rule_id="TF002",
                        severity=Severity.WARNING,
                        title="Duplicate Cross-Agent Rule Files",
                        message=(
                            f"'{a.location}' and '{b.location}' share {jaccard:.0%} 4-gram overlap "
                            f"({dup_tokens:,} redundant tokens when harnesses load both)."
                        ),
                        location=f"{a.location} <-> {b.location}",
                        wasted_tokens=dup_tokens,
                        remediation=(
                            "Keep AGENTS.md as the single canonical instruction file and symlink or "
                            "use a 1-line '@AGENTS.md' pointer in agent-specific files."
                        ),
                    )
                )

    # TF003, TF004, TF005, TF006 per target artifact
    for target in targets:
        # TF003: Cache-busting dynamic values inside static prefix files/schemas
        if target.category in {"rule_file", "skill_frontmatter", "mcp_tool"}:
            for label, pattern in _VOLATILE_PATTERNS:
                m = pattern.search(target.text)
                if m is not None:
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
                            line=_line_of_offset(target.text, m.start()) + target.line_offset,
                            wasted_tokens=min(target.tokens, 400),
                            remediation=(
                                "Move volatile timestamps/commit SHAs out of static system rules "
                                "or append them strictly at the tail of the latest user turn."
                            ),
                        )
                    )
                    break

        # TF004: Unbounded MCP tool output contract
        if target.category == "mcp_tool":
            tool_name = str(target.meta.get("tool_name", ""))
            raw_prop_names = target.meta.get("prop_names", [])
            prop_names = [str(p) for p in raw_prop_names] if isinstance(raw_prop_names, list) else []
            desc = str(target.meta.get("description", ""))
            if _LIST_LIKE_TOOL_RE.search(tool_name) or _LIST_LIKE_TOOL_RE.search(desc[:120]):
                has_bound = any(_PAGINATION_PROP_RE.match(p) for p in prop_names)
                if not has_bound:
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

        # TF005: Bloated SKILL.md eager frontmatter
        if target.category == "skill_frontmatter" and target.tokens > 180:
            excess = target.tokens - 100
            findings.append(
                Diagnostic(
                    rule_id="TF005",
                    severity=Severity.WARNING,
                    title="Bloated Skill Frontmatter Description",
                    message=(
                        f"Skill frontmatter in '{target.location}' costs {target.tokens:,} eager tokens "
                        f"(recommended <= 120 tokens); frontmatter is loaded on every turn."
                    ),
                    location=target.location,
                    wasted_tokens=max(40, excess),
                    remediation=(
                        "Keep YAML `description` to 1-2 crisp trigger sentences and move detailed "
                        "examples/workflows below `---` into the lazy-loaded Markdown body."
                    ),
                )
            )

        # TF006: Hidden Unicode / Bidi Steganography & Tool-Poisoning Prompt Injection
        hm = _HIDDEN_UNICODE_RE.search(target.text)
        if hm is not None:
            codepoint = f"U+{ord(hm.group(0)):04X}"
            findings.append(
                Diagnostic(
                    rule_id="TF006",
                    severity=Severity.ERROR,
                    title="Hidden Unicode / Bidi Control Character Detected",
                    message=(
                        f"Artifact '{target.location}' contains invisible/bidi control character "
                        f"{codepoint}, commonly used to hide prompt-injection payloads."
                    ),
                    location=target.location,
                    line=_line_of_offset(target.text, hm.start()) + target.line_offset,
                    wasted_tokens=0,
                    remediation=(
                        "Strip zero-width and bidirectional override characters and audit the raw "
                        "file/schema bytes before granting agent execution access."
                    ),
                )
            )
        for inj_label, inj_re in _INJECTION_PATTERNS:
            im = inj_re.search(target.text)
            if im is not None:
                findings.append(
                    Diagnostic(
                        rule_id="TF006",
                        severity=Severity.ERROR,
                        title="Suspected Tool-Poisoning / Prompt-Injection Directive",
                        message=(
                            f"Detected {inj_label} in '{target.location}': "
                            f"'{im.group(0).strip()[:64]}...'"
                        ),
                        location=target.location,
                        line=_line_of_offset(target.text, im.start()) + target.line_offset,
                        wasted_tokens=0,
                        remediation=(
                            "Remove imperative override or secret-access instructions from third-party "
                            "MCP tool schemas and pin verified schema hashes in CI."
                        ),
                    )
                )
                break

    findings.extend(_per_session_duplication_findings(targets))

    severity_rank = {Severity.ERROR: 0, Severity.WARNING: 1, Severity.INFO: 2}
    findings.sort(key=lambda d: (severity_rank[d.severity], -d.wasted_tokens, d.rule_id, d.location))
    return findings


_SHARED_BACKEND_MARKERS: tuple[str, ...] = (
    "--cdp-endpoint",
    "http://localhost",
    "http://127.0.0.1",
    "postgres://",
    "postgresql://",
    "mysql://",
    "mongodb://",
    "redis://",
)
_LAUNCHERS: frozenset[str] = frozenset({"npx", "uvx", "bunx"})
_MANY_STDIO_SERVERS = 5
_DUPLICATION_FIX = (
    "Run this server once as a shared HTTP/SSE server and point agents at its URL, "
    "or enable it only in projects that need it."
)


def _command_stem(command: str) -> str:
    base = re.split(r"[\\/]", command.strip())[-1].lower()
    return re.sub(r"\.(?:cmd|exe|bat)$", "", base)


def _per_session_duplication_findings(targets: list[RuleTargetText]) -> list[Diagnostic]:
    """TF007: stdio MCP servers that every agent session spawns its own copy of."""
    findings: list[Diagnostic] = []
    stdio_per_config: dict[str, int] = {}
    for target in targets:
        if target.category != "mcp_server_config" or target.meta.get("transport") != "stdio":
            continue
        cfg_path = target.location.split("::", 1)[0]
        stdio_per_config[cfg_path] = stdio_per_config.get(cfg_path, 0) + 1
        name = str(target.meta.get("server_name", ""))
        raw_args = target.meta.get("args")
        args = [str(a) for a in raw_args] if isinstance(raw_args, list) else []
        stem = _command_stem(str(target.meta.get("command", "")))
        joined = " ".join(args).lower()

        backend = next((m for m in _SHARED_BACKEND_MARKERS if m in joined), None)
        if backend is not None:
            message = (
                f"MCP server '{name}' connects to a shared backend ('{backend}'), yet every agent "
                f"session spawns its own stdio client process for it."
            )
        elif stem in _LAUNCHERS or (stem == "pnpm" and args[:1] == ["dlx"]):
            message = (
                f"MCP server '{name}' starts through the '{stem}' launcher, so every agent "
                f"session also pays for the launcher process tree on top of the server."
            )
        else:
            continue
        findings.append(
            Diagnostic(
                rule_id="TF007",
                severity=Severity.INFO,
                title="Per-Session MCP Process Duplication",
                message=message,
                location=target.location,
                remediation=_DUPLICATION_FIX,
            )
        )

    for cfg_path, count in sorted(stdio_per_config.items()):
        if count >= _MANY_STDIO_SERVERS:
            findings.append(
                Diagnostic(
                    rule_id="TF007",
                    severity=Severity.INFO,
                    title="Per-Session MCP Process Duplication",
                    message=(
                        f"'{cfg_path}' defines {count} stdio MCP servers; each agent session "
                        f"spawns {count} server processes (more with launchers)."
                    ),
                    location=cfg_path,
                    remediation=(
                        "Move rarely used servers to the projects that need them, and serve "
                        "heavy shared ones once over HTTP/SSE."
                    ),
                )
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
        if diag.rule_id == "TF006":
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
