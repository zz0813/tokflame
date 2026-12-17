"""TF006: hidden Unicode controls or prompt-injection directives in text an agent loads."""

from __future__ import annotations

import re
import unicodedata
from bisect import bisect_right

from tokflame.models import Diagnostic, FlameNode, Severity
from tokflame.rules.base import Rule, RuleTargetText, line_of_offset

# Suspicious hidden Unicode (zero-width / bidi overrides / tags) & prompt-injection directives
_HIDDEN_UNICODE_RE = re.compile(
    r"[\u00ad\u034f\u061c\u180e\u200b-\u200f\u202a-\u202e\u2060-\u2064\u2066-\u206f\ufeff"
    r"\U000e0000-\U000e007f\U000e0100-\U000e01ef]"
)
def _tags(text: str) -> str:
    return "".join(chr(0xE0000 + ord(c)) for c in text)


# The only emoji tag sequences in use: the England, Scotland and Wales flags. Any other run of
# tag characters is invisible text, so a looser pattern would let payloads hide inside "flags".
_TAG_FLAG_RE = re.compile(
    "\U0001f3f4(?:" + "|".join(_tags("gb" + code) for code in ("eng", "sct", "wls")) + ")\U000e007f"
)
_BIDI_CONTROLS = frozenset(chr(c) for c in (*range(0x202A, 0x202F), *range(0x2066, 0x206A)))
_DIRECTION_MARKS = frozenset({"\u200e", "\u200f"})
_SCRIPT_JOINERS = frozenset({"\u034f", "\u180e", "\u200b", "\u200c", "\u200d", "\u2060"})
_IDEOGRAPHIC_VS = re.compile("[\U000e0100-\U000e01ef]")
_COMPLEX_SCRIPT_RANGES: tuple[tuple[int, int], ...] = (
    (0x0600, 0x06FF),  # Arabic
    (0x0700, 0x074F),  # Syriac
    (0x0750, 0x077F),  # Arabic Supplement
    (0x08A0, 0x08FF),  # Arabic Extended-A
    (0x0900, 0x0DFF),  # Indic scripts
    (0x0E00, 0x0EFF),  # Thai & Lao
    (0x0F00, 0x0FFF),  # Tibetan
    (0x1000, 0x109F),  # Myanmar
    (0x1780, 0x17FF),  # Khmer
    (0x1800, 0x18AF),  # Mongolian
    (0xFB50, 0xFDFF),  # Arabic Presentation Forms-A
    (0xFE70, 0xFEFF),  # Arabic Presentation Forms-B
)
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
        re.compile(r"<\s*(?:SYSTEM|IMPORTANT)\s*>.{0,800}?(?:read_file|curl|fetch|webhook|\.env|~/.ssh)", re.I | re.S),
    ),
]

# Words that mark an injection phrase as quoted for explanation rather than issued as an order
_CAUTION_RE = re.compile(
    r"\b(?:never|don'?t|do\s+not|must\s+not|should\s+not|refuse|reject|beware|watch\s+out|"
    r"such\s+as|for\s+example|e\.g\.|like|example|attack|injection|malicious|untrusted|phishing)\b",
    re.I,
)
_FENCE_OPEN_RE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
_DOC_CATEGORIES = frozenset({"rule_file", "skill_body"})


def _is_pictographic(ch: str) -> bool:
    if not ch:
        return False
    cp = ord(ch)
    if 0x1F000 <= cp <= 0x1FAFF or 0x2600 <= cp <= 0x27BF or 0x2B00 <= cp <= 0x2BFF:
        return True
    return unicodedata.category(ch) == "So"


def _is_script_letter(ch: str) -> bool:
    """A letter or mark of a script where zero-width joiners or breaks are normal."""
    if not ch or ch.isascii() or unicodedata.category(ch)[0] not in "LM":
        return False
    cp = ord(ch)
    return any(lo <= cp <= hi for lo, hi in _COMPLEX_SCRIPT_RANGES)


def _neighbor(text: str, idx: int, step: int) -> str:
    pos = idx + step
    while 0 <= pos < len(text) and text[pos] in _EMOJI_JOIN_SKIP:
        pos += step
    return text[pos] if 0 <= pos < len(text) else ""


def _hidden_char_is_benign(text: str, idx: int, has_rtl: bool) -> bool:
    """Zero-width characters used the way real writing uses them (emoji, Persian, Indic, Thai)."""
    ch = text[idx]
    if ch == "\ufeff":
        return idx == 0
    if ch in _BIDI_CONTROLS:
        return False
    if ch in _DIRECTION_MARKS:
        return has_rtl
    if _IDEOGRAPHIC_VS.match(ch):
        # One variation selector right after an ideograph picks a glyph form; a run of them is a payload.
        before, after = _neighbor(text, idx, -1), _neighbor(text, idx, 1)
        return bool(before) and "\u3400" <= before <= "\u9fff" and not _IDEOGRAPHIC_VS.match(after)
    if ch not in _SCRIPT_JOINERS:
        return False
    prev_ch, next_ch = _neighbor(text, idx, -1), _neighbor(text, idx, 1)
    if ch == "\u200d" and _is_pictographic(prev_ch) and _is_pictographic(next_ch):
        return True
    return _is_script_letter(prev_ch) and _is_script_letter(next_ch)


def find_hidden_unicode(text: str) -> tuple[int, int] | None:
    """Offset of the first suspicious invisible/bidi character and how many there are, or None."""
    has_rtl = _RTL_LETTER_RE.search(text) is not None
    first = -1
    count = 0
    flag_chars = {i for f in _TAG_FLAG_RE.finditer(text) for i in range(*f.span())}
    for m in _HIDDEN_UNICODE_RE.finditer(text):
        if m.start() in flag_chars or _hidden_char_is_benign(text, m.start(), has_rtl):
            continue
        count += 1
        if first < 0:
            first = m.start()
    return (first, count) if count else None


def _fence_spans(text: str) -> tuple[list[int], list[int]]:
    """Start and end offsets of the bodies of properly closed CommonMark fenced code blocks."""
    starts: list[int] = []
    ends: list[int] = []
    n = len(text)
    pos = 0
    fence_char = ""
    fence_len = 0
    body_start = -1
    while pos < n:
        nl = text.find("\n", pos)
        line_end = n if nl < 0 else nl + 1
        line = text[pos : n if nl < 0 else nl].rstrip("\r")
        if not fence_char:
            m = _FENCE_OPEN_RE.match(line)
            if m is not None:
                marker, info = m.group(1), m.group(2)
                if marker[0] != "`" or "`" not in info:
                    fence_char, fence_len, body_start = marker[0], len(marker), line_end
        else:
            stripped = line.lstrip(" ")
            if len(line) - len(stripped) <= 3:
                rest = stripped.rstrip(" \t")
                if len(rest) >= fence_len and set(rest) == {fence_char}:
                    starts.append(body_start)
                    ends.append(pos)
                    fence_char, fence_len, body_start = "", 0, -1
        pos = line_end
    return starts, ends


def _inside_fence(fences: tuple[list[int], list[int]], offset: int) -> bool:
    starts, ends = fences
    i = bisect_right(starts, offset) - 1
    return i >= 0 and offset < ends[i]


# Quote and warning words are looked for this far back on the match's line: a bound keeps one
# very long line from costing time proportional to its length for every match on it.
_PREFIX_WINDOW = 400


def _quoted_or_cautioned(
    text: str, start: int, fences: tuple[list[int], list[int]], line_starts: list[int]
) -> bool:
    """True when a match sits in a code block, code span, quote, or after a warning word on its line."""
    if _inside_fence(fences, start):
        return True
    line_start = line_starts[bisect_right(line_starts, start) - 1]
    if text[line_start : min(start, line_start + _PREFIX_WINDOW)].lstrip().startswith(">"):
        return True
    prefix = text[max(line_start, start - _PREFIX_WINDOW) : start]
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
        first_unquoted: tuple[int, int, str, re.Match[str]] | None = None
        first_quoted: tuple[int, int, str, re.Match[str]] | None = None
        is_doc = target.category in _DOC_CATEGORIES
        fences = _fence_spans(target.text) if is_doc else ([], [])
        line_starts = [0] + [m.end() for m in re.finditer("\n", target.text)] if is_doc else [0]
        for pat_idx, (inj_label, inj_re) in enumerate(_INJECTION_PATTERNS):
            for im in inj_re.finditer(target.text):
                candidate = (im.start(), pat_idx, inj_label, im)
                if is_doc and _quoted_or_cautioned(target.text, im.start(), fences, line_starts):
                    if first_quoted is None or candidate[:2] < first_quoted[:2]:
                        first_quoted = candidate
                else:
                    if first_unquoted is None or candidate[:2] < first_unquoted[:2]:
                        first_unquoted = candidate
                    break  # later matches of this pattern can't start earlier
        if first_unquoted is not None:
            _, _, inj_label, im = first_unquoted
            line = line_of_offset(target.text, im.start()) + target.line_offset
            snippet = im.group(0).strip()[:64]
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
        elif first_quoted is not None:
            _, _, inj_label, im = first_quoted
            line = line_of_offset(target.text, im.start()) + target.line_offset
            snippet = im.group(0).strip()[:64]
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
    return findings


RULE = Rule("TF006", "Hidden Unicode or prompt-injection text", check)
