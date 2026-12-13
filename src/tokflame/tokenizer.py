"""Deterministic BPE-calibrated token estimator and model pricing profiles.

Uses `tiktoken` (`o200k_base`) automatically if installed, while providing a fast,
zero-dependency structural BPE estimator calibrated on JSON Schema, code, Markdown,
and CJK text so `uvx tokflame` works instantly offline with zero mandatory dependencies.
"""

from __future__ import annotations

import math
import re
from typing import Any

from tokflame.models import ModelProfile

MODEL_PROFILES: dict[str, ModelProfile] = {
    "gpt-5-codex": ModelProfile(
        name="gpt-5-codex",
        context_window=272_000,
        uncached_input_usd_per_m=1.50,
        cached_input_usd_per_m=0.375,
        output_usd_per_m=6.00,
        chars_per_token_prose=4.0,
        chars_per_token_code=3.3,
    ),
    "claude-4-sonnet": ModelProfile(
        name="claude-4-sonnet",
        context_window=200_000,
        uncached_input_usd_per_m=3.00,
        cached_input_usd_per_m=0.30,
        output_usd_per_m=15.00,
        chars_per_token_prose=3.85,
        chars_per_token_code=3.15,
    ),
    "gemini-2.5-pro": ModelProfile(
        name="gemini-2.5-pro",
        context_window=1_000_000,
        uncached_input_usd_per_m=1.25,
        cached_input_usd_per_m=0.31,
        output_usd_per_m=10.00,
        chars_per_token_prose=4.05,
        chars_per_token_code=3.35,
    ),
    "claude-fable-5-2": ModelProfile(
        name="claude-fable-5-2",
        context_window=1_000_000,
        uncached_input_usd_per_m=8.00,
        cached_input_usd_per_m=0.20,
        output_usd_per_m=40.00,
    ),
    "claude-fable-5-1": ModelProfile(
        name="claude-fable-5-1",
        context_window=1_000_000,
        uncached_input_usd_per_m=10.00,
        cached_input_usd_per_m=0.25,
        output_usd_per_m=50.00,
    ),
    "claude-fable-5": ModelProfile(
        name="claude-fable-5",
        context_window=1_000_000,
        uncached_input_usd_per_m=10.00,
        cached_input_usd_per_m=1.00,
        output_usd_per_m=50.00,
    ),
    "claude-opus-5-5": ModelProfile(
        name="claude-opus-5-5",
        context_window=1_000_000,
        uncached_input_usd_per_m=4.00,
        cached_input_usd_per_m=0.20,
        output_usd_per_m=20.00,
    ),
    "claude-opus-5": ModelProfile(
        name="claude-opus-5",
        context_window=1_000_000,
        uncached_input_usd_per_m=5.00,
        cached_input_usd_per_m=0.50,
        output_usd_per_m=25.00,
    ),
    "claude-sonnet-5-5": ModelProfile(
        name="claude-sonnet-5-5",
        context_window=1_000_000,
        uncached_input_usd_per_m=2.00,
        cached_input_usd_per_m=0.10,
        output_usd_per_m=10.00,
    ),
    "claude-sonnet-5": ModelProfile(
        name="claude-sonnet-5",
        context_window=1_000_000,
        uncached_input_usd_per_m=2.00,
        cached_input_usd_per_m=0.20,
        output_usd_per_m=10.00,
    ),
    "claude-sonnet-4-6": ModelProfile(
        name="claude-sonnet-4-6",
        context_window=1_000_000,
        uncached_input_usd_per_m=3.00,
        cached_input_usd_per_m=0.30,
        output_usd_per_m=15.00,
    ),
    # shortcut: sessions split prompts at a fixed 100K (LONG_PROMPT_SPLIT); a model with another
    # threshold needs per-profile splitting
    "claude-haiku-5-5": ModelProfile(
        name="claude-haiku-5-5",
        context_window=1_000_000,
        uncached_input_usd_per_m=0.10,
        cached_input_usd_per_m=0.01,
        output_usd_per_m=0.50,
        long_prompt_threshold=100_000,
        long_uncached_input_usd_per_m=0.50,
        long_cached_input_usd_per_m=0.05,
        long_output_usd_per_m=2.50,
    ),
    "claude-haiku-4-5": ModelProfile(
        name="claude-haiku-4-5",
        context_window=200_000,
        uncached_input_usd_per_m=1.00,
        cached_input_usd_per_m=0.10,
        output_usd_per_m=5.00,
    ),
    "gemini-4-carbon": ModelProfile(
        name="gemini-4-carbon",
        context_window=1_000_000,
        uncached_input_usd_per_m=4.00,
        cached_input_usd_per_m=0.20,
        output_usd_per_m=20.00,
    ),
    "gemini-4-neon": ModelProfile(
        name="gemini-4-neon",
        context_window=1_000_000,
        uncached_input_usd_per_m=3.00,
        cached_input_usd_per_m=0.15,
        output_usd_per_m=15.00,
    ),
    "gemini-4-hydrogen": ModelProfile(
        name="gemini-4-hydrogen",
        context_window=1_000_000,
        uncached_input_usd_per_m=1.50,
        cached_input_usd_per_m=0.075,
        output_usd_per_m=7.50,
    ),
}

# shortcut: context window not published on the pricing page;
# price-only, add to MODEL_PROFILES once known
_PRICE_ONLY_PROFILES: dict[str, ModelProfile] = {
    "gpt-6.2-astra": ModelProfile(
        name="gpt-6.2-astra",
        context_window=0,
        uncached_input_usd_per_m=8.00,
        cached_input_usd_per_m=0.40,
        output_usd_per_m=40.00,
    ),
    "gpt-6.2-sol": ModelProfile(
        name="gpt-6.2-sol",
        context_window=0,
        uncached_input_usd_per_m=2.00,
        cached_input_usd_per_m=0.10,
        output_usd_per_m=10.00,
    ),
    "gpt-6-astra": ModelProfile(
        name="gpt-6-astra",
        context_window=0,
        uncached_input_usd_per_m=10.00,
        cached_input_usd_per_m=1.00,
        output_usd_per_m=50.00,
    ),
    "gpt-6.1-sol": ModelProfile(
        name="gpt-6.1-sol",
        context_window=0,
        uncached_input_usd_per_m=2.00,
        cached_input_usd_per_m=0.10,
        output_usd_per_m=10.00,
    ),
    "gpt-6.1-terra": ModelProfile(
        name="gpt-6.1-terra",
        context_window=0,
        uncached_input_usd_per_m=1.00,
        cached_input_usd_per_m=0.05,
        output_usd_per_m=5.00,
    ),
    "gpt-6-luna": ModelProfile(
        name="gpt-6-luna",
        context_window=0,
        uncached_input_usd_per_m=0.10,
        cached_input_usd_per_m=0.01,
        output_usd_per_m=0.50,
    ),
}

_PRICING_ID_ALIASES: dict[str, str] = {
    "claude-mythos-5-2": "claude-fable-5-2",
    "claude-mythos-5-1": "claude-fable-5-1",
    "claude-mythos-5": "claude-fable-5",
    "claude-opus-4-8": "claude-opus-5",
    "claude-opus-4-7": "claude-opus-5",
    "claude-opus-4-6": "claude-opus-5",
    "claude-opus-4-5": "claude-opus-5",
    "claude-sonnet-4": "claude-4-sonnet",
    "claude-sonnet-4-5": "claude-4-sonnet",
    "claude-3-7-sonnet": "claude-4-sonnet",
}

_FAMILY_DEFAULTS: tuple[tuple[str, str], ...] = (
    ("fable", "claude-fable-5-2"),
    ("mythos", "claude-fable-5-2"),
    ("opus", "claude-opus-5-5"),
    ("sonnet", "claude-sonnet-5-5"),
    ("haiku", "claude-haiku-5-5"),
    ("astra", "gpt-6.2-astra"),
    ("sol", "gpt-6.2-sol"),
    ("terra", "gpt-6.1-terra"),
    ("luna", "gpt-6-luna"),
    ("gemini", "gemini-4-neon"),
)

_BRACKET_SUFFIX_RE = re.compile(r"\[[^\]]*\]$")
_VENDOR_PREFIX_RE = re.compile(r"^(?:(?:.*\.)?anthropic\.|(?:openai|google|anthropic)/)")
_BEDROCK_VERSION_RE = re.compile(r"-v\d+(?::\d+)?$")
_DATE_SUFFIX_RE = re.compile(r"(?:[-@]\d{8}|-\d{4}-\d{2}-\d{2})$")
_FAMILY_SPLIT_RE = re.compile(r"[-._]")

DEFAULT_MODEL = "claude-4-sonnet"

# Zero-dependency estimator, calibrated against tiktoken `o200k_base` (see
# scripts/tokenizer_accuracy.py). Text is first split with the same pre-tokenizer rules as
# o200k_base (words with an optional leading space or punctuation mark, digit groups of up to
# three, punctuation runs, newline runs, space runs); each piece is then priced by what it is.
_UPPER = "A-ZÀ-ÖØ-ÞΑ-ΩА-Я"
_PIECE_PREFIX = r"(?:[^\r\n\w]|_)"
_PIECE_LOWER = rf"[^\W\d_{_UPPER}]"
_PIECE_CONTRACTION = r"(?:'[sStTmMdD]|'[rR][eE]|'[vV][eE]|'[lL][lL])?"
_PRETOKEN_RE = re.compile(
    rf"{_PIECE_PREFIX}?[{_UPPER}]*{_PIECE_LOWER}+{_PIECE_CONTRACTION}"
    rf"|{_PIECE_PREFIX}?[{_UPPER}]+{_PIECE_LOWER}*{_PIECE_CONTRACTION}"
    r"|\d{1,3}"
    r"| ?(?:[^\s\w]|_)+[\r\n/]*"
    r"|\s*[\r\n]+"
    r"|\s+(?!\S)"
    r"|\s+"
)
_CONTRACTION_TAIL_RE = re.compile(r"'[A-Za-z]{1,2}$")
_CONSONANT_RUN_RE = re.compile(r"[^aeiouyAEIOUY]{6,}")
_BASE64_RUN_RE = re.compile(r"[A-Za-z0-9+/=_-]{32,}")
_BASE64_CHARS = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/=_-")
_VOWELS = frozenset("aeiouyAEIOUY")

# Tokens per piece. Fitted on the benchmark's "fitted" samples; the "held-out" samples were
# not used to choose these numbers.
_WORD_FREE_LEN_SPACED = 8  # " word": one token up to this many letters
_WORD_FREE_LEN_BARE = 10  # identifier part ("description", "_tokens"): one token up to this
_WORD_EXTRA_LETTERS_PER_TOKEN = 4.0  # longer words: one more token per this many letters
_RANDOM_LETTERS_PER_TOKEN = 2.4  # letter runs that do not look like words
_RANDOM_MAX_VOWEL_SHARE = 0.1
_PUNCT_CHARS_PER_TOKEN = 2.0  # mixed punctuation such as `":`, `{"`, `"},`
_REPEATED_PUNCT_CHARS_PER_TOKEN = 8.0  # runs of one character such as `-----`
_PUNCT_NEWLINE_EXTRA = 0.5  # punctuation followed by newlines, e.g. "```\n\n"
_SYMBOL_TOKENS = 1.0  # each non-ASCII symbol or emoji
_PREFIX_TOKENS = 1.0  # an ASCII mark glued to a word that rarely merges with it ("`name")
# Marks that o200k_base commonly merges into the following word: " the", "_name", ".get", "(self"
_MERGING_PREFIXES = frozenset(" _.(\"'/-@$#[<{:,\t")
_HAN_TOKENS = 0.88  # per Chinese character (Traditional Chinese, kanji)
_HAN_TOKENS_SIMPLIFIED = 0.62  # per character in Simplified Chinese text
# Common characters written differently in Simplified and Traditional Chinese, used to tell
# which one a text is in (o200k_base encodes Simplified Chinese much more compactly).
_SIMPLIFIED_MARKERS = frozenset(
    "们这个为说时会对发来过实现问题应该务错误码调转换间据决赖内给还没开关样种从网页数库设计书长"
    "车门东边让认识请记读写语论议进运动单节"
)
_TRADITIONAL_MARKERS = frozenset(
    "們這個為說時會對發來過實現問題應該務錯誤碼調轉換間據決賴內給還沒開關樣種從網頁數庫設計書長"
    "車門東邊讓認識請記讀寫語論議進運動單節"
) - _SIMPLIFIED_MARKERS
_SIMPLIFIED_RE = re.compile("[" + "".join(sorted(_SIMPLIFIED_MARKERS)) + "]")
_TRADITIONAL_RE = re.compile("[" + "".join(sorted(_TRADITIONAL_MARKERS)) + "]")
_HAN_RE = re.compile("[\u4e00-\u9fff]")
_KANA_RE = re.compile("[\u3040-\u30ff]")
_KANA_TOKENS = 0.62  # per Japanese kana
_HANGUL_TOKENS = 0.75  # per Korean syllable
_OTHER_LETTER_TOKENS = 0.33  # per accented, Greek or Cyrillic letter
_BASE64_CHARS_PER_TOKEN = 1.47

_tiktoken_encoder: Any = None
_tiktoken_checked: bool = False


def get_model_profile(name: str) -> ModelProfile:
    """Resolve a named model profile (case-insensitive) or raise ValueError."""
    key = name.strip().lower()
    if key in MODEL_PROFILES:
        return MODEL_PROFILES[key]
    aliases = {
        "codex": "gpt-5-codex",
        "openai": "gpt-5-codex",
        "gpt-5": "gpt-5-codex",
        "claude": "claude-4-sonnet",
        "sonnet": "claude-4-sonnet",
        "gemini": "gemini-2.5-pro",
    }
    if key in aliases:
        return MODEL_PROFILES[aliases[key]]
    valid = ", ".join(sorted(MODEL_PROFILES))
    raise ValueError(f"Unknown model profile '{name}'. Choose from: {valid}")


def _lookup_pricing_profile(name: str) -> ModelProfile | None:
    return MODEL_PROFILES.get(name) or _PRICE_ONLY_PROFILES.get(name)


def resolve_pricing_profile(model_id: str, *, fallback: str) -> tuple[ModelProfile, str | None]:
    """Profile for a model id as recorded in an agent log, plus a warning when it is a guess."""
    raw = model_id.strip()
    if not raw:
        profile = get_model_profile(fallback)
        return profile, f"pricing: model not recorded in the log, using {profile.name} rates"

    key = raw.lower()
    key = _BRACKET_SUFFIX_RE.sub("", key)
    key = _VENDOR_PREFIX_RE.sub("", key)
    key = _BEDROCK_VERSION_RE.sub("", key)
    key = _DATE_SUFFIX_RE.sub("", key)

    exact = _lookup_pricing_profile(key)
    if exact is not None:
        return exact, None

    alias_target = _PRICING_ID_ALIASES.get(key)
    if alias_target is not None:
        aliased = _lookup_pricing_profile(alias_target)
        if aliased is not None:
            return aliased, None

    tokens = set(_FAMILY_SPLIT_RE.split(key))
    for family_token, target_name in _FAMILY_DEFAULTS:
        if family_token in tokens:
            guessed = _lookup_pricing_profile(target_name)
            if guessed is not None:
                return (
                    guessed,
                    f"pricing: unknown model {model_id!r}, using {guessed.name} rates",
                )

    profile = get_model_profile(fallback)
    return profile, f"pricing: unknown model {model_id!r}, using {profile.name} rates"


def _load_optional_tiktoken() -> Any:
    global _tiktoken_checked, _tiktoken_encoder
    if not _tiktoken_checked:
        _tiktoken_checked = True
        try:
            import tiktoken  # type: ignore[import-not-found]

            _tiktoken_encoder = tiktoken.get_encoding("o200k_base")
        except Exception:
            _tiktoken_encoder = None
    return _tiktoken_encoder


def active_tokenizer_backend(*, prefer_heuristic: bool = False) -> str:
    """Return active tokenizer backend name (`tiktoken:o200k_base` or `bpe-calibrated`)."""
    if not prefer_heuristic and _load_optional_tiktoken() is not None:
        return "tiktoken:o200k_base"
    return "bpe-calibrated"


def count_tokens(
    text: str,
    model: ModelProfile | None = None,
    *,
    prefer_heuristic: bool = False,
) -> int:
    """Count (or deterministically estimate) BPE tokens for `text`.

    Without tiktoken, the zero-dependency `bpe-calibrated` estimator splits text with
    o200k_base's pre-tokenizer rules and prices each piece: dictionary-like words and
    identifier parts, letter runs that do not look like words, digit groups, punctuation
    runs, CJK characters and base64 blobs. Calibrated against o200k_base only; see
    scripts/tokenizer_accuracy.py for the measured error per content type.
    """
    if not text:
        return 0

    enc = None if prefer_heuristic else _load_optional_tiktoken()
    if enc is not None:
        raw_count = len(enc.encode(text))
        if model is not None and model.name.startswith("claude"):
            return max(1, round(raw_count * 1.04))
        return max(1, raw_count)

    total = _estimate_tokens(text)
    if model is not None and model.name.startswith("claude"):
        total *= 1.04
    elif model is not None and model.name.startswith("gemini"):
        total *= 0.98
    return max(1, round(total))


def _looks_like_base64(run: str) -> bool:
    return (
        any(ch.isupper() for ch in run)
        and any(ch.islower() for ch in run)
        and any(ch.isdigit() for ch in run)
    )


def _han_rate(text: str) -> float:
    if _KANA_RE.search(text) or not _HAN_RE.search(text):
        return _HAN_TOKENS  # Japanese kanji are priced like Traditional characters
    simplified = len(_SIMPLIFIED_RE.findall(text))
    traditional = len(_TRADITIONAL_RE.findall(text))
    return _HAN_TOKENS_SIMPLIFIED if simplified > traditional else _HAN_TOKENS


def _estimate_tokens(text: str) -> float:
    # Huge single-line blobs (inline images, minified secrets) are priced by length alone.
    if len(text) > 16_384 and _BASE64_CHARS.issuperset(text[:2048]) and _looks_like_base64(text[:2048]):
        return len(text) / _BASE64_CHARS_PER_TOKEN
    han = _han_rate(text)
    total = 0.0
    last = 0
    for match in _BASE64_RUN_RE.finditer(text):
        run = match.group(0)
        if _looks_like_base64(run):
            total += _estimate_plain(text[last : match.start()], han) + len(run) / _BASE64_CHARS_PER_TOKEN
            last = match.end()
    return total + _estimate_plain(text[last:], han)


def _estimate_plain(text: str, han: float) -> float:
    total = 0.0
    for match in _PRETOKEN_RE.finditer(text):
        piece = match.group(0)
        first = piece[0]
        if first.isdigit() or piece.isspace():
            total += 1.0
            continue
        core = piece if first.isalpha() else piece[1:]
        if core and core[0].isalpha():
            total += _letters_tokens(_CONTRACTION_TAIL_RE.sub("", core), han, spaced=first == " ")
            if not first.isalpha() and first not in _MERGING_PREFIXES:
                # e.g. "`name", a CJK comma or an em dash before a word: the mark is usually a token of its own
                total += _SYMBOL_TOKENS if ord(first) >= 128 else _PREFIX_TOKENS
            continue
        total += _punctuation_tokens(piece)
    return total


def _letters_tokens(core: str, han: float, *, spaced: bool) -> float:
    total = 0.0
    start = -1
    for i, ch in enumerate(core):
        code = ord(ch)
        if code < 128:
            if start < 0:
                start = i
            continue
        if start >= 0:
            total += _ascii_word_tokens(core[start:i], spaced=spaced)
            start = -1
        if 0x4E00 <= code <= 0x9FFF or 0x3400 <= code <= 0x4DBF or 0xF900 <= code <= 0xFAFF:
            total += han
        elif 0x3040 <= code <= 0x30FF:
            total += _KANA_TOKENS
        elif 0xAC00 <= code <= 0xD7AF or 0x1100 <= code <= 0x11FF:
            total += _HANGUL_TOKENS
        else:
            total += _OTHER_LETTER_TOKENS
    if start >= 0:
        total += _ascii_word_tokens(core[start:], spaced=spaced)
    return max(total, 1.0)


def _ascii_word_tokens(word: str, *, spaced: bool) -> float:
    length = len(word)
    if length <= 3:
        return 1.0
    vowels = sum(1 for ch in word if ch in _VOWELS)
    if (length >= 5 and vowels < _RANDOM_MAX_VOWEL_SHARE * length) or _CONSONANT_RUN_RE.search(word):
        return max(1.0, length / _RANDOM_LETTERS_PER_TOKEN)
    free = _WORD_FREE_LEN_SPACED if spaced else _WORD_FREE_LEN_BARE
    if length <= free:
        return 1.0
    return 1.0 + (length - free) / _WORD_EXTRA_LETTERS_PER_TOKEN


def _punctuation_tokens(piece: str) -> float:
    body = piece.lstrip(" ")
    stripped = body.rstrip("\r\n")
    has_newline_tail = len(stripped) < len(body)
    stripped = stripped.rstrip("/") or stripped
    if not stripped:
        return 1.0
    ascii_part = "".join(ch for ch in stripped if ord(ch) < 128)
    tokens = (len(stripped) - len(ascii_part)) * _SYMBOL_TOKENS
    if ascii_part:
        per_token = (
            _REPEATED_PUNCT_CHARS_PER_TOKEN if len(set(ascii_part)) == 1 else _PUNCT_CHARS_PER_TOKEN
        )
        tokens += math.ceil(len(ascii_part) / per_token)
    if has_newline_tail and len(stripped) > 1:
        tokens += _PUNCT_NEWLINE_EXTRA
    return max(1.0, tokens)
