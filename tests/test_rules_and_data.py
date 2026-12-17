from __future__ import annotations

import sys
import unittest

from tokflame.datafiles import load_data_file
from tokflame.rules import RULES
from tokflame.rules.tf002_duplicate_rule_files import MIN_OVERLAP, word_shingles
from tokflame.scanner import analyze_workspace_files
from tokflame.tokenizer import MODEL_PROFILES, _profile_from_data, get_model_profile


class RuleRegistryTests(unittest.TestCase):
    def test_one_module_per_rule_in_id_order(self) -> None:
        ids = [rule.rule_id for rule in RULES]
        self.assertEqual(ids, [f"TF{n:03d}" for n in range(1, len(RULES) + 1)])
        for rule in RULES:
            module = sys.modules[rule.check.__module__]
            self.assertTrue(
                module.__name__.split(".")[-1].startswith(rule.rule_id.lower() + "_"),
                module.__name__,
            )
            self.assertTrue(rule.summary)


class DataFileTests(unittest.TestCase):
    def test_models_toml_loads_every_profile(self) -> None:
        data = load_data_file("models.toml")
        self.assertEqual(set(data["models"]), set(MODEL_PROFILES))
        for target in data["pricing_aliases"].values():
            self.assertIn(target, {**data["models"], **data["price_only"]})

    def test_bad_model_entry_is_named_in_the_error(self) -> None:
        with self.assertRaisesRegex(ValueError, r"\[models\.x\] has unknown keys \['inptu'\]"):
            _profile_from_data("models", "x", {"inptu": 1.0})
        with self.assertRaisesRegex(ValueError, "needs a price"):
            _profile_from_data("models", "x", {"input": 1.0})


class Tf002CjkShinglesTests(unittest.TestCase):
    def test_identical_pure_chinese_rule_files_are_detected(self) -> None:
        body = (
            "# 開發規範\n\n"
            + "所有功能修改提交前都必須完成單元測試與靜態型別檢查，確認沒有破壞既有行為再合併主線。\n"
            * 15
        )
        shingles = word_shingles(body)
        self.assertTrue(shingles)
        jaccard = len(shingles & shingles) / len(shingles | shingles)
        self.assertGreaterEqual(jaccard, MIN_OVERLAP)
        report = analyze_workspace_files(
            workspace_label="w",
            files_map={"AGENTS.md": body, "CLAUDE.md": body},
            model=get_model_profile("claude-4-sonnet"),
        )
        tf002 = [d for d in report.diagnostics if d.rule_id == "TF002"]
        self.assertEqual(len(tf002), 1)

    def test_unrelated_chinese_files_sharing_few_ascii_words_do_not_false_positive(self) -> None:
        doc_a = (
            "# 後端服務佈署流程\n\n"
            "發版前請依序執行 pytest ruff mypy 驗證。\n"
            + "資料庫遷移腳本必須先在預備環境演練回滾方案，並監控連線池使用率與慢查詢延遲指標，避免尖峰時段鎖表。\n"
            * 25
        )
        doc_b = (
            "# 前端設計系統指南\n\n"
            "元件庫檢查工具包含 pytest ruff mypy 三項。\n"
            + "色彩對比與鍵盤焦點順序需符合無障礙標準，所有彈出視窗關閉後必須將焦點還原至觸發按鈕並維持響應式排版。\n"
            * 25
        )
        self.assertGreaterEqual(len(doc_a), 1000)
        self.assertGreaterEqual(len(doc_b), 1000)
        sa, sb = word_shingles(doc_a), word_shingles(doc_b)
        self.assertTrue(sa and sb)
        jaccard = len(sa & sb) / len(sa | sb)
        self.assertLess(jaccard, MIN_OVERLAP)
        report = analyze_workspace_files(
            workspace_label="w",
            files_map={"AGENTS.md": doc_a, "CLAUDE.md": doc_b},
            model=get_model_profile("claude-4-sonnet"),
        )
        tf002 = [d for d in report.diagnostics if d.rule_id == "TF002"]
        self.assertEqual(tf002, [])

    def test_chinese_and_english_comparison_does_not_crash(self) -> None:
        zh = "這是純中文專案說明檔案，描述目錄架構與版本發布注意事項。" * 10
        en = "This is a pure English project guide covering layout and release notes. " * 10
        sa, sb = word_shingles(zh), word_shingles(en)
        self.assertTrue(sa and sb)
        self.assertEqual(len(sa & sb), 0)

    def test_interleaved_single_cjk_char_and_ascii_preserves_order(self) -> None:
        shingles = word_shingles("用 pytest 和 ruff 測試", k=4)
        self.assertEqual(shingles, {"用 pytest 和 ruff", "pytest 和 ruff 測試"})

    def test_unrelated_cyrillic_files_sharing_tool_names_do_not_overlap(self) -> None:
        a = "Миграции базы данных нужно писать отдельно и проверять. " * 30 + " pytest docker"
        b = "Доступность интерфейса проверяется вручную каждый релиз. " * 30 + " pytest docker"
        self.assertEqual(word_shingles(a) & word_shingles(b), set())
        self.assertTrue(word_shingles(a))
        self.assertEqual(word_shingles(a), word_shingles(a))

    def test_text_shorter_than_one_shingle_has_none(self) -> None:
        self.assertEqual(word_shingles("pytest docker"), set())


if __name__ == "__main__":
    unittest.main()
