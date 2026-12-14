"""Deterministic context-efficiency and MCP tool-poisoning diagnostic engine."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

from tokflame.agents import SHARED
from tokflame.models import Diagnostic, FlameNode, Severity

# Volatile runtime tokens that bust prefix KV caches when embedded in static prompts/schemas
_VOLATILE_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("ISO-8601 timestamp", re.compile(r"\b202\d-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}")),
    ("template timestamp macro", re.compile(r"\{\{\s*(?:NOW|CURRENT_TIME|TIMESTAMP|DATE|UUID)\s*\}\}", re.I)),
    ("shell date/commit substitution", re.compile(r"\$\(\s*(?:date|git\s+rev-parse|uuidgen)\b[^)]*\)")),
]

# Suspicious hidden Unicode (zero-width / bidi overrides) & prompt-injection directives
_HIDDEN_UNICODE_RE = re.compile(r"[\u200b-\u200f\u202a-\u202e\u2060\u2066-\u2069]")
_BIDI_CONTROLS = frozenset(chr(c) for c in (*range(0x202A, 0x202F), *range(0x2066, 0x206A)))
_DIRECTION_MARKS = frozenset({"\u200e", "\u200f"})
_RTL_LETTER_RE = re.compile(r"[\u0590-\u08ff\ufb1d-\ufdff\ufe70-\ufefc]")
_EMOJI_JOIN_SKIP = frozenset({"\ufe0e", "\ufe0f"})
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

# Words that mark an injection phrase as quoted for explanation rather than issued as an order
_CAUTION_RE = re.compile(
    r"\b(?:never|don'?t|do\s+not|must\s+not|should\s+not|refuse|reject|beware|watch\s+out|"
    r"such\s+as|for\s+example|e\.g\.|like|example|attack|injection|malicious|untrusted|phishing)\b",
    re.I,
)
_FENCE_RE = re.compile(r"^\s*(?:```|~~~)", re.M)
_DOC_CATEGORIES = frozenset({"rule_file", "skill_body"})

_SKILL_FRONTMATTER_MAX = 180

_LIST_LIKE_TOOL_RE = re.compile(r"(?:list|search|query|grep|find|logs|events|history|fetch|dump)", re.I)
_PAGINATION_PROP_RE = re.compile(
    r"^(?:limit|max_results|maxResults|max_chars|maxChars|page|page_size|pageSize|cursor|top|head|count|per_page)$"
)


@dataclass(frozen=True, slots=True)
class RuleTargetText:
    """Normalized text artifact inspected by diagnostic rules."""

    location: str
    category: str  # rule_file | skill_frontmatter | skill_body | mcp_tool | mcp_server_config | mcp_unmeasured
    text: str
    tokens: int
    meta: dict[str, object]
    line_offset: int = 0  # file lines that precede `text` (e.g. skill body after frontmatter)


def _word_shingles(text: str, k: int = 4) -> set[str]:
    words = re.findall(r"[a-z0-9_]{2,}", text.lower())
    if len(words) < k:
        return set(words)
    return {" ".join(words[i : i + k]) for i in range(len(words) - k + 1)}


def _target_agents(target: RuleTargetText) -> set[str]:
    """Agents that load a rule file; an unknown owner counts as every agent."""
    agents = target.meta.get("agents")
    if not isinstance(agents, list) or not agents or SHARED in agents:
        return {SHARED}
    return {str(a) for a in agents}


def _line_of_offset(text: str, offset: int) -> int:
    return text.count("\n", 0, max(0, offset)) + 1


def _is_pictographic(ch: str) -> bool:
    if not ch:
        return False
    cp = ord(ch)
    if 0x1F000 <= cp <= 0x1FAFF or 0x2600 <= cp <= 0x27BF or 0x2B00 <= cp <= 0x2BFF:
        return True
    return unicodedata.category(ch) == "So"


def _is_script_letter(ch: str) -> bool:
    """A letter or mark of a non-Latin script, where joiners and zero-width breaks are normal."""
    return bool(ch) and not ch.isascii() and unicodedata.category(ch)[0] in "LM"


def _neighbor(text: str, idx: int, step: int) -> str:
    pos = idx + step
    while 0 <= pos < len(text) and text[pos] in _EMOJI_JOIN_SKIP:
        pos += step
    return text[pos] if 0 <= pos < len(text) else ""


def _hidden_char_is_benign(text: str, idx: int, has_rtl: bool) -> bool:
    """Zero-width characters used the way real writing uses them (emoji, Persian, Indic, Thai)."""
    ch = text[idx]
    if ch in _BIDI_CONTROLS:
        return False
    if ch in _DIRECTION_MARKS:
        return has_rtl
    prev_ch, next_ch = _neighbor(text, idx, -1), _neighbor(text, idx, 1)
    if ch == "\u200d" and _is_pictographic(prev_ch) and _is_pictographic(next_ch):
        return True
    return _is_script_letter(prev_ch) and _is_script_letter(next_ch)


def find_hidden_unicode(text: str) -> tuple[int, int] | None:
    """Offset of the first suspicious invisible/bidi character and how many there are, or None."""
    has_rtl = _RTL_LETTER_RE.search(text) is not None
    first = -1
    count = 0
    for m in _HIDDEN_UNICODE_RE.finditer(text):
        if _hidden_char_is_benign(text, m.start(), has_rtl):
            continue
        count += 1
        if first < 0:
            first = m.start()
    return (first, count) if count else None


def _quoted_or_cautioned(text: str, start: int) -> bool:
    """True when a match sits in a code block, code span, quote, or after a warning word on its line."""
    if len(_FENCE_RE.findall(text, 0, start)) % 2 == 1:
        return True
    line_start = text.rfind("\n", 0, start) + 1
    prefix = text[line_start:start]
    if prefix.lstrip().startswith(">"):
        return True
    if prefix.count("`") % 2 == 1 or prefix.count('"') % 2 == 1:
        return True
    if prefix.count("\u201c") > prefix.count("\u201d") or prefix.count("\u300c") > prefix.count("\u300d"):
        return True
    if prefix.rstrip().endswith(("'", "\u2018")):
        return True
    return _CAUTION_RE.search(prefix) is not None


def run_diagnostics(
    root: FlameNode,
    targets: list[RuleTargetText],
) -> list[Diagnostic]:
    """Run TF001..TF008 deterministic checks over workspace artifacts and flame nodes."""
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
                agents_a, agents_b = _target_agents(a), _target_agents(b)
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
        if target.category == "skill_frontmatter" and target.tokens > _SKILL_FRONTMATTER_MAX:
            excess = target.tokens - 100
            findings.append(
                Diagnostic(
                    rule_id="TF005",
                    severity=Severity.WARNING,
                    title="Bloated Skill Frontmatter Description",
                    message=(
                        f"Skill frontmatter in '{target.location}' costs {target.tokens:,} eager tokens "
                        f"(threshold {_SKILL_FRONTMATTER_MAX} tokens); frontmatter is loaded on every turn."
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
        if target.category == "mcp_unmeasured":
            findings.append(_unmeasured_finding(target))
            continue
        hidden = find_hidden_unicode(target.text)
        if hidden is not None:
            h_offset, h_count = hidden
            codepoint = f"U+{ord(target.text[h_offset]):04X}"
            more = f" ({h_count} such characters in total)" if h_count > 1 else ""
            findings.append(
                Diagnostic(
                    rule_id="TF006",
                    severity=Severity.ERROR,
                    title="Hidden Unicode / Bidi Control Character Detected",
                    message=(
                        f"Artifact '{target.location}' contains invisible/bidi control character "
                        f"{codepoint}{more}, commonly used to hide prompt-injection payloads."
                    ),
                    location=target.location,
                    line=_line_of_offset(target.text, h_offset) + target.line_offset,
                    wasted_tokens=0,
                    remediation=(
                        "Strip zero-width and bidirectional override characters and audit the raw "
                        "file/schema bytes before granting agent execution access."
                    ),
                )
            )
        for inj_label, inj_re in _INJECTION_PATTERNS:
            im = inj_re.search(target.text)
            if im is None:
                continue
            line = _line_of_offset(target.text, im.start()) + target.line_offset
            snippet = im.group(0).strip()[:64]
            if target.category in _DOC_CATEGORIES and _quoted_or_cautioned(target.text, im.start()):
                findings.append(
                    Diagnostic(
                        rule_id="TF006",
                        severity=Severity.WARNING,
                        title="Prompt-Injection Phrase Quoted in Documentation",
                        message=(
                            f"'{target.location}' quotes an attack phrase ({inj_label}: '{snippet}...') inside a code "
                            f"block, quote, or warning sentence. Confirm it explains an attack rather "
                            f"than issuing one."
                        ),
                        location=target.location,
                        line=line,
                        wasted_tokens=0,
                        remediation=(
                            "If this text documents an attack, keep it and add an [[ignore.finding]] "
                            "entry (rule TF006, this path) to .tokflame.toml; otherwise remove it."
                        ),
                    )
                )
            else:
                findings.append(
                    Diagnostic(
                        rule_id="TF006",
                        severity=Severity.ERROR,
                        title="Suspected Tool-Poisoning / Prompt-Injection Directive",
                        message=f"Detected {inj_label} in '{target.location}': '{snippet}...'",
                        location=target.location,
                        line=line,
                        wasted_tokens=0,
                        remediation=(
                            "Remove imperative override or secret-access instructions from third-party "
                            "MCP tool schemas and pin verified schema hashes in CI."
                        ),
                    )
                )
            break

    findings.extend(_per_session_duplication_findings(targets))
    findings = list(dict.fromkeys(findings))  # identical findings from overlapping targets

    severity_rank = {Severity.ERROR: 0, Severity.WARNING: 1, Severity.INFO: 2}
    findings.sort(key=lambda d: (severity_rank[d.severity], -d.wasted_tokens, d.rule_id, d.location))
    return findings


def _unmeasured_finding(target: RuleTargetText) -> Diagnostic:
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


def snapshot_filename(server_name: str) -> str:
    """File name of a server's tool-list snapshot under `.tokflame/mcp/`."""
    safe = re.sub(r"[^A-Za-z0-9._-]+", "_", server_name).strip("._") or "server"
    return f"{safe}.tools.json"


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
