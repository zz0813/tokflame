"""Unit tests for BPE-calibrated tokenizer and core flame-tree data models."""

from __future__ import annotations

import base64
import hashlib
import unittest
from unittest.mock import patch

from tokflame.models import FlameNode
from tokflame.tokenizer import (
    _PRETOKEN_RE,
    MODEL_PROFILES,
    count_tokens,
    get_model_profile,
    resolve_pricing_profile,
)


class TokenizerAndModelsTests(unittest.TestCase):
    def test_empty_string_returns_zero(self) -> None:
        self.assertEqual(count_tokens(""), 0)

    def test_tiktoken_passes_disallowed_special_empty_tuple(self) -> None:
        class _FakeEncoder:
            def encode(self, text: str, *, disallowed_special: object = "all") -> list[int]:
                if disallowed_special != () and "<|endoftext|>" in text:
                    raise ValueError(
                        "Encountered text corresponding to disallowed special token '<|endoftext|>'."
                    )
                return [1] * len(text.split())

        sample = "Prompt docs mentioning <|endoftext|> literal marker."
        with patch("tokflame.tokenizer._load_optional_tiktoken", return_value=_FakeEncoder()):
            self.assertEqual(count_tokens(sample), len(sample.split()))

    def test_prose_code_and_cjk_token_counts_are_monotonic(self) -> None:
        short = count_tokens("Run unit tests.", prefer_heuristic=True)
        longer = count_tokens("Run unit tests and type checks before opening a PR.", prefer_heuristic=True)
        cjk = count_tokens("台指期與開放原始碼專案維護工具", prefer_heuristic=True)
        self.assertGreater(short, 2)
        self.assertGreater(longer, short)
        self.assertGreaterEqual(cjk, 12)

    def test_pretokenizer_follows_o200k_split_rules(self) -> None:
        self.assertEqual(
            _PRETOKEN_RE.findall("getUserName = 12345"),
            ["get", "User", "Name", " =", " ", "123", "45"],
        )
        self.assertEqual(
            _PRETOKEN_RE.findall('{"name": "read_file"}\n'),
            ['{"', "name", '":', ' "', "read", "_file", '"}\n'],
        )
        self.assertEqual(_PRETOKEN_RE.findall("請先執行測試，再送出。"), ["請先執行測試", "，再送出", "。"])

    def test_heuristic_prices_common_content(self) -> None:
        # Common English words are one token each, as in o200k_base (10 tokens).
        self.assertEqual(count_tokens("The quick brown fox jumps over the lazy dog.", prefer_heuristic=True), 10)
        # Digits go in groups of three; JSON punctuation pairs are single tokens.
        self.assertEqual(count_tokens("1234567", prefer_heuristic=True), 3)
        self.assertEqual(count_tokens('{"a": "b"}', prefer_heuristic=True), 6)

    def test_base64_blobs_cost_more_tokens_than_characters_suggest(self) -> None:
        blob = base64.b64encode(b"".join(hashlib.sha256(str(i).encode()).digest() for i in range(100))).decode()
        tokens = count_tokens(blob, prefer_heuristic=True)
        self.assertAlmostEqual(tokens / len(blob), 1 / 1.47, delta=0.02)
        huge = blob * 5  # > 16 KB single line takes the length-only path
        self.assertAlmostEqual(count_tokens(huge, prefer_heuristic=True) / len(huge), 1 / 1.47, delta=0.02)

    def test_model_profile_aliases(self) -> None:
        codex = get_model_profile("codex")
        claude = get_model_profile("claude")
        gemini = get_model_profile("gemini")
        self.assertEqual(codex.name, "gpt-5-codex")
        self.assertEqual(claude.name, "claude-4-sonnet")
        self.assertEqual(gemini.name, "gemini-2.5-pro")
        with self.assertRaises(ValueError):
            get_model_profile("nonexistent-model-xyz")

    def test_resolve_pricing_profile_exact_aliases_and_normalization(self) -> None:
        profile, warn = resolve_pricing_profile("claude-opus-5-5", fallback="claude-4-sonnet")
        self.assertEqual(profile.name, "claude-opus-5-5")
        self.assertEqual(profile.uncached_input_usd_per_m, 4.00)
        self.assertEqual(profile.cached_input_usd_per_m, 0.20)
        self.assertEqual(profile.output_usd_per_m, 20.00)
        self.assertIsNone(warn)

        profile, warn = resolve_pricing_profile("claude-opus-4-7", fallback="claude-4-sonnet")
        self.assertEqual(profile.name, "claude-opus-5")
        self.assertIsNone(warn)

        profile, warn = resolve_pricing_profile("claude-mythos-5-2", fallback="claude-4-sonnet")
        self.assertEqual(profile.name, "claude-fable-5-2")
        self.assertIsNone(warn)

        profile, warn = resolve_pricing_profile(
            "us.anthropic.claude-sonnet-5-5[1m]", fallback="claude-4-sonnet"
        )
        self.assertEqual(profile.name, "claude-sonnet-5-5")
        self.assertIsNone(warn)

        profile, warn = resolve_pricing_profile(
            "claude-haiku-4-5-20251001", fallback="claude-4-sonnet"
        )
        self.assertEqual(profile.name, "claude-haiku-4-5")
        self.assertIsNone(warn)

        profile, warn = resolve_pricing_profile(
            "google/gemini-4-hydrogen@20261101", fallback="claude-4-sonnet"
        )
        self.assertEqual(profile.name, "gemini-4-hydrogen")
        self.assertEqual(profile.cached_input_usd_per_m, 0.075)
        self.assertIsNone(warn)

        profile, warn = resolve_pricing_profile("gpt-6.1-terra", fallback="gpt-5-codex")
        self.assertEqual(profile.name, "gpt-6.1-terra")
        self.assertEqual(profile.context_window, 0)
        self.assertEqual(profile.uncached_input_usd_per_m, 1.00)
        self.assertEqual(profile.cached_input_usd_per_m, 0.05)
        self.assertEqual(profile.output_usd_per_m, 5.00)
        self.assertIsNone(warn)

        profile, warn = resolve_pricing_profile("openai/gpt-6.2-sol", fallback="gpt-5-codex")
        self.assertEqual(profile.name, "gpt-6.2-sol")
        self.assertIsNone(warn)

    def test_resolve_pricing_profile_bedrock_iso_dates_and_sonnet_opus_aliases(self) -> None:
        cases = [
            ("us.anthropic.claude-haiku-4-5-20251001-v1:0", "claude-4-sonnet", "claude-haiku-4-5"),
            ("claude-sonnet-4-20250514", "claude-4-sonnet", "claude-4-sonnet"),
            ("claude-sonnet-4-5-20250929", "claude-4-sonnet", "claude-4-sonnet"),
            ("claude-3-7-sonnet", "claude-4-sonnet", "claude-4-sonnet"),
            ("claude-opus-4-5", "claude-4-sonnet", "claude-opus-5"),
            ("gpt-6.2-sol-2026-11-01", "gpt-5-codex", "gpt-6.2-sol"),
        ]
        for model_id, fallback, expected in cases:
            with self.subTest(model_id=model_id):
                profile, warn = resolve_pricing_profile(model_id, fallback=fallback)
                self.assertEqual(profile.name, expected)
                self.assertIsNone(warn)

    def test_haiku_5_5_long_prompt_rates(self) -> None:
        haiku = get_model_profile("claude-haiku-5-5")
        self.assertEqual(haiku.long_prompt_threshold, 100_000)
        self.assertEqual(haiku.long_uncached_input_usd_per_m, 0.50)
        self.assertEqual(haiku.long_cached_input_usd_per_m, 0.05)
        self.assertEqual(haiku.long_output_usd_per_m, 2.50)
        self.assertEqual(get_model_profile("claude-opus-5-5").long_prompt_threshold, 0)

    def test_resolve_pricing_profile_family_guess_unknown_and_empty(self) -> None:
        profile, warn = resolve_pricing_profile("claude-opus-6", fallback="claude-4-sonnet")
        self.assertEqual(profile.name, "claude-opus-5-5")
        assert warn is not None
        self.assertIn("claude-opus-6", warn)
        self.assertIn("claude-opus-5-5", warn)

        profile, warn = resolve_pricing_profile("gpt-7-astra", fallback="gpt-5-codex")
        self.assertEqual(profile.name, "gpt-6.2-astra")
        assert warn is not None
        self.assertIn("gpt-7-astra", warn)

        profile, warn = resolve_pricing_profile("mystery-model", fallback="claude-4-sonnet")
        self.assertEqual(profile.name, "claude-4-sonnet")
        assert warn is not None
        self.assertIn("mystery-model", warn)
        self.assertIn("claude-4-sonnet", warn)

        profile, warn = resolve_pricing_profile("", fallback="gpt-5-codex")
        self.assertEqual(profile.name, "gpt-5-codex")
        self.assertEqual(warn, "pricing: model not recorded in the log, using gpt-5-codex rates")

        profile, warn = resolve_pricing_profile("   ", fallback="claude-4-sonnet")
        self.assertEqual(profile.name, "claude-4-sonnet")
        self.assertEqual(
            warn, "pricing: model not recorded in the log, using claude-4-sonnet rates"
        )

    def test_price_only_profiles_excluded_from_model_profiles(self) -> None:
        for name in (
            "gpt-6.2-astra",
            "gpt-6.2-sol",
            "gpt-6-astra",
            "gpt-6.1-sol",
            "gpt-6.1-terra",
            "gpt-6-luna",
        ):
            self.assertNotIn(name, MODEL_PROFILES)

    def test_flame_node_aggregation_and_sorting(self) -> None:
        child_small = FlameNode(name="small", kind="section", self_tokens=40, lazy_tokens=10)
        child_big = FlameNode(name="big", kind="section", self_tokens=200, lazy_tokens=50)
        root = FlameNode(name="root", kind="workspace", self_tokens=5, children=[child_small, child_big])
        root.sort_descending()
        self.assertEqual(root.total_tokens, 245)
        self.assertEqual(root.total_lazy_tokens, 60)
        self.assertEqual([c.name for c in root.children], ["big", "small"])


if __name__ == "__main__":
    unittest.main()
