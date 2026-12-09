"""Unit tests for multi-turn transcript parsing and LCP KV-cache simulator."""

from __future__ import annotations

import json
import unittest

from tokflame.cache_sim import analyze_trace_lines
from tokflame.fixtures import build_demo_trace_lines
from tokflame.tokenizer import get_model_profile


class CacheSimulatorTests(unittest.TestCase):
    def test_demo_trace_detects_order_drift_system_mutation_and_image_cliff(self) -> None:
        report = analyze_trace_lines(
            build_demo_trace_lines(),
            source_label="demo.jsonl",
            model=get_model_profile("claude-4-sonnet"),
        )
        self.assertEqual(len(report.turns), 8)
        reasons = {b.reason_code for b in report.busts}
        self.assertIn("MCP_TOOL_ORDER_DRIFT", reasons)
        self.assertIn("DYNAMIC_SYSTEM_PREFIX", reasons)
        self.assertIn("RAW_IMAGE_OR_BINARY_CLIFF", reasons)
        self.assertGreater(report.avoidable_bust_cost_usd, 0.0)

    def test_monotonic_append_only_session_achieves_high_cache_hit_and_zero_busts(self) -> None:
        sys_prompt = "Static rules " * 120
        lines = []
        msgs: list[dict[str, str]] = []
        for idx in range(1, 5):
            msgs.append({"role": "user", "content": f"Question {idx}: explain module {idx}"})
            lines.append(json.dumps({"system": sys_prompt, "messages": list(msgs), "output_tokens": 90}))
            msgs.append({"role": "assistant", "content": f"Answer {idx}: details..."})

        report = analyze_trace_lines(
            lines,
            source_label="clean.jsonl",
            model=get_model_profile("gpt-5-codex"),
        )
        self.assertEqual(report.busts, [])
        self.assertGreater(report.overall_cache_hit_pct, 85.0)
        self.assertGreaterEqual(report.score, 95)

    def test_incremental_event_stream_jsonl_format(self) -> None:
        events = [
            json.dumps({"type": "system", "content": "Static system rules " * 60}),
            json.dumps({"type": "user", "content": "Inspect app.py"}),
            json.dumps({"type": "assistant", "content": "Reading app.py now."}),
            json.dumps({"type": "tool_result", "name": "read_file", "content": "def main(): pass\n" * 20}),
            json.dumps({"type": "assistant", "content": "Everything looks clean."}),
        ]
        report = analyze_trace_lines(
            events,
            source_label="events.jsonl",
            model=get_model_profile("claude-4-sonnet"),
        )
        self.assertEqual(len(report.turns), 2)
        self.assertEqual(report.busts, [])
        self.assertGreater(report.turns[1].cached_prefix_tokens, 0)

    def test_trailing_request_after_last_reply_is_a_turn(self) -> None:
        events = [
            json.dumps({"type": "user", "content": "a"}),
            json.dumps({"type": "assistant", "content": "b"}),
            json.dumps({"type": "user", "content": "c " * 5000}),
        ]
        report = analyze_trace_lines(events, source_label="x", model=get_model_profile("claude-4-sonnet"))
        self.assertEqual(len(report.turns), 2)
        self.assertGreater(report.peak_context_tokens, 1000)

    def test_malformed_jsonl_raises_value_error_with_line_number(self) -> None:
        with self.assertRaisesRegex(ValueError, "line 2"):
            analyze_trace_lines(['{"type":"user"}', "not json"], source_label="x", model=get_model_profile("claude-4-sonnet"))


if __name__ == "__main__":
    unittest.main()
