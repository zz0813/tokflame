"""Unit tests for SVG, interactive HTML, SARIF 2.1.0, Markdown, and snapshot diffing."""

from __future__ import annotations

import json
import unittest

from tokflame.cache_sim import analyze_trace_lines
from tokflame.diffing import diff_scan_reports
from tokflame.fixtures import build_demo_trace_lines, build_demo_workspace_files
from tokflame.render import (
    render_diff_markdown,
    render_flamegraph_svg,
    render_interactive_html,
    render_scan_markdown,
    render_scan_sarif,
    render_scan_text,
)
from tokflame.scanner import analyze_workspace_files
from tokflame.tokenizer import get_model_profile


class RenderAndDiffTests(unittest.TestCase):
    def setUp(self) -> None:
        self.model = get_model_profile("claude-4-sonnet")
        self.scan = analyze_workspace_files(
            workspace_label="demo-ws",
            files_map=build_demo_workspace_files(),
            model=self.model,
        )
        self.trace = analyze_trace_lines(
            build_demo_trace_lines(),
            source_label="demo.jsonl",
            model=self.model,
        )

    def test_reclaimable_cost_prices_reclaimable_tokens_not_whole_prefix(self) -> None:
        scan = self.scan
        self.assertLess(scan.reclaimable_tokens, scan.cold_start_tokens)
        expected = round(scan.reclaimable_tokens * 100 / 1_000_000 * self.model.uncached_input_usd_per_m, 4)
        self.assertEqual(scan.reclaimable_uncached_100_turn_usd, expected)
        self.assertLess(scan.reclaimable_uncached_100_turn_usd, scan.cold_cost_per_100_turns_usd)
        text = render_scan_text(scan, color=False)
        reclaim_line = next(line for line in text.splitlines() if line.startswith("Reclaimable"))
        self.assertIn(f"${scan.reclaimable_uncached_100_turn_usd:.2f} uncached", reclaim_line)
        self.assertIn("Prefix Cost", text)
        summary = scan.to_dict()["summary"]
        self.assertEqual(summary["reclaimable_uncached_100_turn_usd"], expected)

    def test_svg_flamegraph_is_valid_standalone_xml_svg(self) -> None:
        svg = render_flamegraph_svg(self.scan, self.trace)
        self.assertTrue(svg.startswith("<svg "))
        self.assertTrue(svg.strip().endswith("</svg>"))
        self.assertIn("tokflame Context Flamegraph", svg)
        self.assertIn("PROMPT-CACHE TIMELINE", svg)

    def test_interactive_html_is_zero_cdn_and_escapes_script_tags(self) -> None:
        html_doc = render_interactive_html(scan=self.scan, trace=self.trace)
        self.assertIn("<!DOCTYPE html>", html_doc)
        self.assertNotIn("https://cdn.", html_doc)
        self.assertIn("Interactive Icicle Flamegraph", html_doc)
        self.assertEqual(html_doc.count("</script>"), 1)

    def test_sarif_export_conforms_to_2_1_0_structure(self) -> None:
        sarif_raw = render_scan_sarif(self.scan)
        sarif = json.loads(sarif_raw)
        self.assertEqual(sarif["version"], "2.1.0")
        results = sarif["runs"][0]["results"]
        self.assertGreaterEqual(len(results), 5)
        rule_ids = {r["ruleId"] for r in results}
        self.assertIn("TF006", rule_ids)

    def test_diff_reports_detects_token_reduction(self) -> None:
        slim = analyze_workspace_files(
            workspace_label="slim-ws",
            files_map={"AGENTS.md": "# Rules\n- Keep PRs small.\n"},
            model=self.model,
        )
        diff = diff_scan_reports(self.scan, slim)
        self.assertLess(diff.delta_cold_tokens, -4_000)
        self.assertGreater(diff.delta_score, 30)
        md = render_diff_markdown(diff)
        self.assertIn("tokflame PR Context Diff", md)
        scan_md = render_scan_markdown(self.scan)
        self.assertIn("Cold-Start Context Load", scan_md)

    def test_html_report_escapes_script_markup_from_scanned_names(self) -> None:
        report = analyze_workspace_files(
            workspace_label="w",
            files_map={"AGENTS.md": "# <!--<script>\nbody\n"},
            model=get_model_profile("claude-4-sonnet"),
        )
        page = render_interactive_html(scan=report)
        data_line = next(line for line in page.splitlines() if line.startswith("const DATA = "))
        self.assertNotIn("<", data_line)
        self.assertIn("\\u003c!--\\u003cscript>", data_line)


if __name__ == "__main__":
    unittest.main()
