"""Unit tests for BPE-calibrated tokenizer and core flame-tree data models."""

from __future__ import annotations

import unittest

from tokflame.models import FlameNode
from tokflame.tokenizer import count_tokens, get_model_profile


class TokenizerAndModelsTests(unittest.TestCase):
    def test_empty_string_returns_zero(self) -> None:
        self.assertEqual(count_tokens(""), 0)

    def test_prose_code_and_cjk_token_counts_are_monotonic(self) -> None:
        short = count_tokens("Run unit tests.", prefer_heuristic=True)
        longer = count_tokens("Run unit tests and type checks before opening a PR.", prefer_heuristic=True)
        cjk = count_tokens("台指期與開放原始碼專案維護工具", prefer_heuristic=True)
        self.assertGreater(short, 2)
        self.assertGreater(longer, short)
        self.assertGreaterEqual(cjk, 12)

    def test_model_profile_aliases(self) -> None:
        codex = get_model_profile("codex")
        claude = get_model_profile("claude")
        gemini = get_model_profile("gemini")
        self.assertEqual(codex.name, "gpt-5-codex")
        self.assertEqual(claude.name, "claude-4-sonnet")
        self.assertEqual(gemini.name, "gemini-2.5-pro")
        with self.assertRaises(ValueError):
            get_model_profile("nonexistent-model-xyz")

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
