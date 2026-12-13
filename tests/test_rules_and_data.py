from __future__ import annotations

import sys
import unittest

from tokflame.datafiles import load_data_file
from tokflame.rules import RULES
from tokflame.tokenizer import MODEL_PROFILES, _profile_from_data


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


if __name__ == "__main__":
    unittest.main()
