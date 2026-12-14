"""TF001 for agents that defer MCP tool schemas (tool search) versus agents that load them up front."""

from __future__ import annotations

import json
import unittest

from tokflame.agents import MCP_TOOL_SEARCH_AGENTS, SHARED, defers_mcp_tools
from tokflame.models import Severity
from tokflame.render import render_scan_markdown, render_scan_text
from tokflame.rules import tf001_eager_mcp_schema as tf001
from tokflame.scanner import analyze_workspace_files
from tokflame.tokenizer import get_model_profile


def _heavy_server_config(tool_count: int) -> str:
    tools = [
        {
            "name": f"search_things_{i}",
            "description": "Search every thing in the enterprise inventory by name, owner and tag. "
            * 6,
            "inputSchema": {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "Free text to match against names. " * 8,
                    },
                    "owner": {
                        "type": "string",
                        "description": "Owner team handle to filter by. " * 8,
                    },
                },
            },
        }
        for i in range(tool_count)
    ]
    return json.dumps({"mcpServers": {"inventory": {"tools": tools}}})


def _tf001(files: dict[str, str]):  # type: ignore[no-untyped-def]
    report = analyze_workspace_files(
        workspace_label="t", files_map=files, model=get_model_profile("claude-4-sonnet")
    )
    found = [d for d in report.diagnostics if d.rule_id == "TF001"]
    return report, found


class ToolSearchDataTests(unittest.TestCase):
    def test_claude_code_is_the_only_tool_search_agent(self) -> None:
        self.assertEqual(MCP_TOOL_SEARCH_AGENTS, frozenset({"claude-code"}))

    def test_defers_only_when_every_reader_defers(self) -> None:
        self.assertTrue(defers_mcp_tools(("claude-code",)))
        self.assertFalse(defers_mcp_tools(("cursor",)))
        self.assertFalse(defers_mcp_tools(("claude-code", "cursor")))
        self.assertFalse(defers_mcp_tools(()))
        self.assertFalse(defers_mcp_tools([SHARED]))
        self.assertFalse(defers_mcp_tools(["claude-code", SHARED]))


class Tf001ToolSearchTests(unittest.TestCase):
    """No workspace MCP file is read by Claude Code alone (Copilot reads `.mcp.json` too), so the
    "may load" path is checked by re-running the rule on a server node read only by Claude Code."""

    def _claude_only(self, cfg: str):  # type: ignore[no-untyped-def]
        report, _ = _tf001({".mcp.json": cfg})
        for surface in report.root.children:
            for server in surface.children:
                if surface.meta.get("surface") == "mcp":
                    server.meta["agents"] = ["claude-code"]
        return report, tf001.check(report.root, [])

    def test_claude_code_server_is_one_level_lower_with_nothing_reclaimable(self) -> None:
        cfg = _heavy_server_config(24)
        _, claude = self._claude_only(cfg)
        _, cursor = _tf001({".cursor/mcp.json": cfg})
        self.assertEqual(len(claude), 1)
        self.assertEqual(len(cursor), 1)
        self.assertEqual(cursor[0].severity, Severity.ERROR)
        self.assertGreater(cursor[0].wasted_tokens, 0)
        self.assertEqual(claude[0].severity, Severity.WARNING)
        self.assertEqual(claude[0].wasted_tokens, 0)
        self.assertIn("may not load", claude[0].message)
        self.assertIn("claude-code", claude[0].message)

    def test_mid_size_claude_code_server_is_info(self) -> None:
        cfg = _heavy_server_config(14)
        report, claude = self._claude_only(cfg)
        _, cursor = _tf001({".cursor/mcp.json": cfg})
        tokens = report.agent_cold_start["claude-code"]
        self.assertGreaterEqual(tokens, 2_500)
        self.assertLess(tokens, 5_000)
        self.assertEqual(cursor[0].severity, Severity.WARNING)
        self.assertEqual(claude[0].severity, Severity.INFO)

    def test_mcp_json_loads_up_front_for_copilot_with_a_claude_code_note(self) -> None:
        report, found = _tf001({".mcp.json": _heavy_server_config(24)})
        self.assertEqual(found[0].severity, Severity.ERROR)
        self.assertGreater(found[0].wasted_tokens, 0)
        self.assertIn("claude-code defers these", found[0].message)
        self.assertIn("copilot", report.agent_cold_start)
        self.assertGreater(report.deferrable_mcp_tokens["claude-code"], 5_000)

    def test_shared_config_keeps_up_front_wording(self) -> None:
        _, found = _tf001({"tools/mcp.json": _heavy_server_config(24)})
        self.assertEqual(found[0].severity, Severity.ERROR)
        self.assertEqual(found[0].title, "Eager MCP Schema Explosion")

    def test_report_marks_deferrable_tokens_per_agent(self) -> None:
        cfg = _heavy_server_config(24)
        report, _ = _tf001({".mcp.json": cfg, ".cursor/mcp.json": cfg, "AGENTS.md": "# Rules\n"})
        self.assertEqual(set(report.deferrable_mcp_tokens), {"claude-code"})
        self.assertGreater(report.deferrable_mcp_tokens["claude-code"], 5_000)
        self.assertLessEqual(
            report.deferrable_mcp_tokens["claude-code"], report.agent_cold_start["claude-code"]
        )
        self.assertIn("agent_deferrable_mcp_tokens", report.to_dict()["summary"])
        self.assertIn("May Defer", render_scan_text(report, color=False))
        self.assertIn("may defer", render_scan_markdown(report))

    def test_no_deferrable_line_without_claude_code_servers(self) -> None:
        report, _ = _tf001({".cursor/mcp.json": _heavy_server_config(24)})
        self.assertEqual(report.deferrable_mcp_tokens, {})
        self.assertNotIn("May Defer", render_scan_text(report, color=False))


if __name__ == "__main__":
    unittest.main()
