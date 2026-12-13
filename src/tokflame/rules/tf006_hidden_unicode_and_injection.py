"""TF006: hidden Unicode controls or prompt-injection directives in text an agent loads."""

from __future__ import annotations

import re
import unicodedata

from tokflame.models import Diagnostic, FlameNode, Severity
from tokflame.rules.base import Rule, RuleTargetText, line_of_offset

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


def check(root: FlameNode, targets: list[RuleTargetText]) -> list[Diagnostic]:
    findings: list[Diagnostic] = []
    for target in targets:
        if target.category == "mcp_unmeasured":
            continue  # nothing measured to inspect; TF008 reports it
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
                    line=line_of_offset(target.text, h_offset) + target.line_offset,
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
            line = line_of_offset(target.text, im.start()) + target.line_offset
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
    return findings


RULE = Rule("TF006", "Hidden Unicode or prompt-injection text", check)
