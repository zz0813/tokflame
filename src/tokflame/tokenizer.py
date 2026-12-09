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
}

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
