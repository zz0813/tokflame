"""Scanner edge cases: file collection limits, imports, snapshots and skills without frontmatter."""

from __future__ import annotations

import json
import tempfile
import unittest
import unittest.mock
from pathlib import Path

from tokflame import scanner
from tokflame.scanner import analyze_workspace_files, collect_workspace_files
from tokflame.tokenizer import get_model_profile

_TOOL = {"name": "lookup", "description": "Look up an item.", "inputSchema": {"type": "object"}}


def _scan(files: dict[str, str]):  # type: ignore[no-untyped-def]
    return analyze_workspace_files(workspace_label="t", files_map=files, model=get_model_profile("claude-4-sonnet"))


def _names(report) -> set[str]:  # type: ignore[no-untyped-def]
    found: set[str] = set()
    stack = [report.root]
    while stack:
        node = stack.pop()
        found.add(node.name)
        stack.extend(node.children)
    return found


class CollectTests(unittest.TestCase):
    def test_depth_limit_oversize_and_outside_imports(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp, "ws")
            deep = root / "a/b/c/d/e/f"
            deep.mkdir(parents=True)
            (deep / "AGENTS.md").write_text("# Too deep\n", encoding="utf-8")
            (root / "a/b" / "AGENTS.md").write_text("# Nested\n", encoding="utf-8")
            (root / "CLAUDE.md").write_text("# Rules\n\n@../secret.md\n@notes/missing.md\n@docs/style.md\n", encoding="utf-8")
            (root / "docs").mkdir()
            (root / "docs/style.md").write_text("Style guide.\n", encoding="utf-8")
            Path(tmp, "secret.md").write_text("Outside the workspace.\n", encoding="utf-8")
            with unittest.mock.patch.object(scanner, "_MAX_FILE_BYTES", 5):
                self.assertEqual(collect_workspace_files(root), {})
            files = collect_workspace_files(root)
        self.assertIn("a/b/AGENTS.md", files)
        self.assertNotIn("a/b/c/d/e/f/AGENTS.md", files)
        self.assertIn("docs/style.md", files)
        self.assertFalse(any("secret" in p for p in files))

    def test_imports_work_when_the_workspace_path_goes_through_a_symlink(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            real = Path(tmp, "real")
            (real / "docs").mkdir(parents=True)
            (real / "CLAUDE.md").write_text("@docs/a.md\n", encoding="utf-8")
            (real / "docs/a.md").write_text("Imported.\n", encoding="utf-8")
            link = Path(tmp, "link")
            try:
                link.symlink_to(real, target_is_directory=True)
            except OSError:
                self.skipTest("symlinks are not allowed here")
            self.assertIn("docs/a.md", collect_workspace_files(link))

    def test_import_depth_is_bounded(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "CLAUDE.md").write_text("@n1.md\n", encoding="utf-8")
            for i in range(1, 9):
                (root / f"n{i}.md").write_text(f"Level {i}\n@n{i + 1}.md\n", encoding="utf-8")
            files = collect_workspace_files(root)
        self.assertIn(f"n{scanner._MAX_IMPORT_DEPTH}.md", files)
        self.assertNotIn(f"n{scanner._MAX_IMPORT_DEPTH + 2}.md", files)


class AnalyzeTests(unittest.TestCase):
    def test_tool_snapshot_as_plain_list_and_server_key(self) -> None:
        report = _scan(
            {
                ".tokflame/mcp/listed.json": json.dumps([_TOOL, "not a tool"]),
                "tools/named.tools.json": json.dumps({"server": "renamed", "tools": [_TOOL]}),
                "tools/broken.tools.json": "{not json",
            }
        )
        names = _names(report)
        self.assertIn("mcp:listed", names)
        self.assertIn("mcp:renamed", names)
        self.assertNotIn("mcp:broken", names)

    def test_mcp_config_without_servers_adds_nothing(self) -> None:
        report = _scan({".cursor/mcp.json": json.dumps({"mcpServers": {}}), "AGENTS.md": "# Rules\n"})
        self.assertFalse(any(n.startswith("mcp:") for n in _names(report)))

    def test_skill_without_frontmatter_loads_whole_file(self) -> None:
        body = "# Deploy\n\n" + "Run the deploy script and check the dashboard afterwards.\n" * 20
        report = _scan({".claude/skills/deploy/SKILL.md": body})
        self.assertGreater(report.agent_cold_start["claude-code"], 200)

    def test_subagent_without_frontmatter_uses_first_line(self) -> None:
        report = _scan({".claude/agents/reviewer.md": "Reviews pull requests.\n\n" + "Long body text. " * 200})
        self.assertLess(report.agent_cold_start["claude-code"], 50)

    def test_skill_frontmatter_handles_trailing_spaces_bom_and_no_body(self) -> None:
        body = "Detailed skill instructions for deployment.\n" * 60
        with_spaces = f"---   \nname: s\ndescription: Short.\n--- \t \n{body}"
        report_spaces = _scan({".agents/skills/s/SKILL.md": with_spaces})
        self.assertLess(report_spaces.cold_start_tokens, 40)
        self.assertGreater(report_spaces.lazy_pool_tokens, 200)
        self.assertEqual([d for d in report_spaces.diagnostics if d.rule_id == "TF005"], [])

        with_bom = f"\ufeff---\nname: s\ndescription: Short.\n---\n{body}"
        report_bom = _scan({".agents/skills/s/SKILL.md": with_bom})
        self.assertLess(report_bom.cold_start_tokens, 40)
        self.assertGreater(report_bom.lazy_pool_tokens, 200)

        no_body = "---\nname: s\ndescription: Short.\n---"
        report_no_body = _scan({".agents/skills/s/SKILL.md": no_body})
        skill_node = next(
            n for s in report_no_body.root.children for n in s.children if n.path == ".agents/skills/s/SKILL.md"
        )
        self.assertTrue(skill_node.meta.get("has_frontmatter"))
        self.assertEqual(report_no_body.lazy_pool_tokens, 0)
        self.assertGreater(report_no_body.cold_start_tokens, 0)


if __name__ == "__main__":
    unittest.main()
