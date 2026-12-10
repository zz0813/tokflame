"""Deterministic BPE-calibrated token estimator and model pricing profiles.

Uses `tiktoken` (`o200k_base`) automatically if installed, while providing a fast,
zero-dependency structural BPE estimator calibrated on JSON Schema, code, Markdown,
and CJK text so `uvx tokflame` works instantly offline with zero mandatory dependencies.
"""

from __future__ import annotations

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

# Precompiled lexical splitters matching BPE word/punctuation/number/CJK boundaries.
_TOKEN_CHUNK_RE = re.compile(
    r"""[\u4e00-\u9fff\u3040-\u30ff\uac00-\ud7af]"""
    r"""|[A-Za-z]+(?:'[A-Za-z]+)?"""
    r"""|\d{1,3}"""
    r"""|[^\sA-Za-z0-9\u4e00-\u9fff\u3040-\u30ff\uac00-\ud7af]"""
    r"""|\n+""",
)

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

    The zero-dependency `bpe-calibrated` estimator handles:
    - CamelCase / snake_case / long identifier subword splits in JSON Schema & code
    - Punctuation runs (`{}[]":,`) common in MCP tool definitions
    - CJK ideographs (~1.2-1.5 BPE tokens per character)
    - Base64 / high-entropy blobs (~1 token per 2.6 characters)
    """
    if not text:
        return 0

    enc = None if prefer_heuristic else _load_optional_tiktoken()
    if enc is not None:
        raw_count = len(enc.encode(text))
        if model is not None and model.name.startswith("claude"):
            return max(1, round(raw_count * 1.04))
        return max(1, raw_count)

    # Fast high-entropy / base64 path for huge embedded blobs (>16 KB single lines)
    if len(text) > 16_384 and " " not in text[:2048]:
        return max(1, round(len(text) / 2.65))

    total = 0.0
    for match in _TOKEN_CHUNK_RE.finditer(text):
        tok = match.group(0)
        length = len(tok)
        first = tok[0]
        if "\u4e00" <= first <= "\u9fff" or "\u3040" <= first <= "\u30ff" or "\uac00" <= first <= "\ud7af":
            total += 1.35
        elif first.isalpha():
            if length <= 4:
                total += 1.0
            elif length <= 9:
                # Account for camelCase transitions inside medium identifiers
                uppers = sum(1 for ch in tok[1:] if ch.isupper())
                total += 1.0 + (0.55 * uppers) + (0.25 if length > 7 else 0.0)
            else:
                total += max(1.5, length / 4.3)
        elif first.isdigit() or first == "\n":
            total += 1.0
        else:
            total += 0.82

    if model is not None and model.name.startswith("claude"):
        total *= 1.04
    elif model is not None and model.name.startswith("gemini"):
        total *= 0.98

    return max(1, round(total))
