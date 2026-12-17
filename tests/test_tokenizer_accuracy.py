"""Tests for scripts/tokenizer_accuracy.py (the estimator vs. tiktoken o200k_base benchmark)."""

from __future__ import annotations

import importlib.util
import io
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from typing import Any
from unittest import mock


def _load_module() -> Any:
    script_path = Path(__file__).parents[1] / "scripts" / "tokenizer_accuracy.py"
    module_name = "tokflame_tokenizer_accuracy"
    spec = importlib.util.spec_from_file_location(module_name, script_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


acc = _load_module()


class TokenizerAccuracyScriptTests(unittest.TestCase):
    def test_corpus_covers_every_category(self) -> None:
        corpus = acc.build_corpus()
        categories = {s.category for s in corpus}
        self.assertEqual(
            categories,
            {
                "agent-rules-and-skills",
                "mcp-json-schema",
                "markdown-docs",
                "python-code",
                "cjk-text",
                "base64-blob",
                "hex-and-ids",
            },
        )
        self.assertTrue(all(s.text for s in corpus))
        groups = {s.group for s in corpus}
        self.assertIn("python-code (held out)", groups)
        self.assertIn("cjk-text (held out)", groups)
        self.assertIn("markdown-docs (held out)", groups)
        names = {s.name for s in corpus}
        self.assertIn("src/tokflame/rules/base.py", names)

    def test_measure_sums_and_error(self) -> None:
        corpus = [acc.Sample("a", "x", "hello world"), acc.Sample("a", "y", "foo bar baz")]
        results = acc.measure(corpus, lambda text: 10)
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0].exact, 20)
        self.assertEqual(results[0].samples, 2)
        self.assertAlmostEqual(results[0].error_pct, (results[0].estimate - 20) * 5.0)
        self.assertIn("TOTAL", acc.render(results, "markdown"))

    def test_word_shape(self) -> None:
        self.assertEqual(acc.word_shape(" hello"), "space lower 4-6")
        self.assertEqual(acc.word_shape("`AGENTS"), "mark UPPER 4-6")
        self.assertEqual(acc.word_shape("Description"), "bare Capital 10+")
        self.assertEqual(acc.word_shape("_mcp"), "mark lower 1-3")
        self.assertIsNone(acc.word_shape("123"))
        self.assertIsNone(acc.word_shape(" café"))

    def test_punct_shape(self) -> None:
        self.assertEqual(acc.punct_shape('",\n'), "bare 2 +nl")
        self.assertEqual(acc.punct_shape(" ---"), "space 3 same")
        self.assertEqual(acc.punct_shape("```\n\n"), "bare 3 same +nl2")
        self.assertIsNone(acc.punct_shape(" word"))

    def test_piece_class(self) -> None:
        self.assertEqual(acc.piece_class(" hello"), "word (after space)")
        self.assertEqual(acc.piece_class("hello"), "word (bare)")
        self.assertEqual(acc.piece_class("`name"), "word (after mark)")
        self.assertEqual(acc.piece_class("123"), "digits")
        self.assertEqual(acc.piece_class("\n\n"), "newlines")
        self.assertEqual(acc.piece_class("  "), "spaces")
        self.assertEqual(acc.piece_class(" |"), "punctuation")
        self.assertEqual(acc.piece_class(" —"), "symbols non-ASCII")

    def test_breakdown_lists_piece_kinds_and_worst_pieces(self) -> None:
        corpus = [acc.Sample("md", "x", "| a | b |\n|---|---|\nSome words — 42.\n")]
        table = acc.breakdown(corpus, "md", lambda text: list(range(max(1, len(text) // 3))))
        self.assertIn("| punctuation |", table)
        self.assertIn("| digits |", table)
        self.assertIn("pieces summed", table)
        self.assertIn("\\|", table)  # pipes inside a piece are escaped for Markdown tables

    def test_per_category_limits(self) -> None:
        corpus = [acc.Sample("md", "a", "Hello world, this is a sample.\n"), acc.Sample("md", "b", "More text.\n", True)]
        exact = lambda text: list(range(len(text)))  # noqa: E731  # far more than the estimate
        with (
            mock.patch.object(acc, "_load_encoding", return_value=exact),
            mock.patch.object(acc, "build_corpus", return_value=corpus),
            redirect_stdout(io.StringIO()),
        ):
            err = io.StringIO()
            with redirect_stderr(err):
                self.assertEqual(acc.main(["--max-category-error", "99", "--max-error", "md=5"]), 1)
            self.assertIn("md (held out) error", err.getvalue())
            self.assertIn("±5.0%", err.getvalue())
            with redirect_stderr(io.StringIO()):
                self.assertEqual(acc.main(["--max-error", "md=99"]), 0)
            with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                acc.main(["--max-error", "md"])

    def test_main_returns_2_without_tiktoken(self) -> None:
        try:
            import tiktoken  # type: ignore[import-not-found]  # noqa: F401
        except ImportError:
            with redirect_stderr(io.StringIO()):
                self.assertEqual(acc.main([]), 2)
        else:
            self.skipTest("tiktoken is installed")


if __name__ == "__main__":
    unittest.main()
