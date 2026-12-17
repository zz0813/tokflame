"""Coverage of each supported agent's config files, and per-agent cold-start accounting."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from tokflame.scanner import analyze_workspace_files, scan_workspace
from tokflame.tokenizer import count_tokens, get_model_profile

MODEL = get_model_profile("claude-4-sonnet")

_TOOL = {
    "name": "search_issues",
    "description": "Search issues in the tracker.",
    "inputSchema": {"type": "object", "properties": {"q": {"type": "string"}, "limit": {"type": "integer"}}},
}


def _scan(files: dict[str, str]):  # type: ignore[no-untyped-def]
    return analyze_workspace_files(workspace_label="w", files_map=files, model=MODEL)


def _mcp_names(report) -> set[str]:  # type: ignore[no-untyped-def]
    return {
        n.meta.get("server_name", "")
        for s in report.root.children
        if s.meta.get("surface") == "mcp"
        for n in s.children
    }


def _write(root: Path, rel: str, text: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


class McpConfigFormatTests(unittest.TestCase):
    def test_codex_config_toml_mcp_servers(self) -> None:
        toml = (
            'model = "gpt-5-codex"\n\n'
            "[mcp_servers.tracker]\n"
            'command = "npx"\nargs = ["-y", "tracker-mcp"]\n\n'
            "[mcp_servers.off]\n"
            'command = "x"\nenabled = false\n'
        )
        report = _scan({".codex/config.toml": toml})
        self.assertEqual(_mcp_names(report), {"tracker"})
        self.assertEqual(report.agent_cold_start.keys(), {"codex"})

    def test_gemini_settings_json(self) -> None:
        cfg = {"mcpServers": {"docs": {"httpUrl": "https://example.invalid/mcp"}, "gh": {"command": "gh-mcp"}}}
        report = _scan({".gemini/settings.json": json.dumps(cfg)})
        self.assertEqual(_mcp_names(report), {"docs", "gh"})
        self.assertIn("gemini-cli", report.agent_cold_start)

    def test_opencode_jsonc_with_comments_and_command_array(self) -> None:
        text = (
            "{\n"
            '  // project servers\n'
            '  "$schema": "https://opencode.ai/config.json",\n'
            '  "mcp": {\n'
            '    "tracker": {"type": "local", "command": ["npx", "-y", "tracker-mcp"], "enabled": true},\n'
            '    "off": {"type": "local", "command": ["x"], "enabled": false},\n'
            '    "remote": {"type": "remote", "url": "https://example.invalid/mcp"},\n'
            "  },\n"
            "}\n"
        )
        report = _scan({"opencode.jsonc": text})
        self.assertEqual(_mcp_names(report), {"tracker", "remote"})
        server_cfg = [d for d in report.diagnostics if d.rule_id == "TF007"]
        self.assertTrue(any("npx" in d.message for d in server_cfg))

    def test_tool_snapshot_is_matched_to_codex_server(self) -> None:
        toml = '[mcp_servers.tracker]\ncommand = "tracker-mcp"\n'
        snap = json.dumps({"server": "tracker", "tools": [_TOOL]})
        report = _scan({".codex/config.toml": toml, ".tokflame/mcp/tracker.tools.json": snap})
        self.assertGreater(report.agent_cold_start["codex"], 20)
        self.assertEqual(report.unmeasured_mcp_servers, [])


class RuleFileCoverageTests(unittest.TestCase):
    def test_more_agent_rule_files_are_found(self) -> None:
        files = {
            ".github/instructions/py.instructions.md": "---\napplyTo: '**/*.py'\n---\nUse ruff.\n",
            ".windsurf/rules/style.md": "# Style\n\nTabs.\n",
            ".clinerules": "# Cline\n\nBe brief.\n",
            "AGENTS.override.md": "# Override\n\nLocal only.\n",
        }
        report = _scan(files)
        names = {n.name for s in report.root.children for n in s.children}
        self.assertTrue(set(files) <= names, names)
        # `applyTo: '**/*.py'` loads only when Python files are in play, so Copilot loads nothing up front
        self.assertEqual(report.agent_cold_start.keys(), {"codex", "windsurf", "cline"})

    def test_claude_subagents_load_description_eagerly_and_body_lazily(self) -> None:
        body = "You review SQL migrations.\n" * 40
        agent = f"---\nname: sql-reviewer\ndescription: Reviews SQL migrations.\n---\n{body}"
        report = _scan({".claude/agents/sql-reviewer.md": agent})
        node = next(n for s in report.root.children for n in s.children if n.path == ".claude/agents/sql-reviewer.md")
        self.assertLess(node.total_tokens, 30)
        self.assertGreater(node.total_lazy_tokens, 100)
        self.assertEqual(report.agent_cold_start.keys(), {"claude-code"})

    def test_nested_rule_files_are_lazy(self) -> None:
        report = _scan({"CLAUDE.md": "# Root\n\nShort.\n", "pkg/api/CLAUDE.md": "# Api\n\n" + "Detail. " * 200})
        self.assertLess(report.cold_start_tokens, 40)
        self.assertGreater(report.lazy_pool_tokens, 300)


class RuleActivationTests(unittest.TestCase):
    def _lazy_and_eager(self, files: dict[str, str]) -> tuple[set[str], set[str]]:
        report = _scan(files)
        nodes = [n for s in report.root.children for n in s.children]
        eager = {n.name for n in nodes if n.total_tokens > 0}
        lazy = {n.name for n in nodes if n.total_tokens == 0 and n.total_lazy_tokens > 0}
        return eager, lazy

    def test_cursor_rules_load_up_front_only_with_always_apply(self) -> None:
        eager, lazy = self._lazy_and_eager(
            {
                ".cursor/rules/always.mdc": "---\nalwaysApply: true\n---\nUse tabs.\n",
                ".cursor/rules/ts.mdc": "---\nglobs: src/**/*.ts\nalwaysApply: false\n---\nStrict TS.\n",
                ".cursor/rules/ask.mdc": "---\ndescription: Database conventions\n---\nUse migrations.\n",
                ".cursor/rules/notes.md": "# Ignored by Cursor\n",
            }
        )
        self.assertEqual(eager, {".cursor/rules/always.mdc"})
        self.assertEqual(lazy, {".cursor/rules/ts.mdc", ".cursor/rules/ask.mdc"})

    def test_copilot_instructions_load_up_front_only_for_every_file(self) -> None:
        eager, lazy = self._lazy_and_eager(
            {
                ".github/instructions/all.instructions.md": '---\napplyTo: "**"\n---\nBe brief.\n',
                ".github/instructions/py.instructions.md": "---\napplyTo: '**/*.py'\n---\nUse ruff.\n",
                ".github/instructions/manual.instructions.md": "# No applyTo\n\nOnly by hand.\n",
            }
        )
        self.assertEqual(eager, {".github/instructions/all.instructions.md"})
        self.assertEqual(
            lazy, {".github/instructions/py.instructions.md", ".github/instructions/manual.instructions.md"}
        )

    def test_windsurf_triggers_and_devin_rules(self) -> None:
        eager, lazy = self._lazy_and_eager(
            {
                ".windsurf/rules/on.md": "---\ntrigger: always_on\n---\nAlways.\n",
                ".windsurf/rules/plain.md": "# No frontmatter\n\nAlways too.\n",
                ".devin/rules/glob.md": "---\ntrigger: glob\nglobs: '*.sql'\n---\nSQL style.\n",
                ".devin/rules/pick.md": "---\ntrigger: model_decision\ndescription: Releases\n---\nSteps.\n",
            }
        )
        self.assertEqual(eager, {".windsurf/rules/on.md", ".windsurf/rules/plain.md"})
        self.assertEqual(lazy, {".devin/rules/glob.md", ".devin/rules/pick.md"})

    def test_cline_rules_with_paths_are_conditional(self) -> None:
        eager, lazy = self._lazy_and_eager(
            {
                ".clinerules/general.md": "# General\n\nBe brief.\n",
                ".cline/rules/api.md": "---\npaths:\n  - src/api/**\n---\nAPI rules.\n",
            }
        )
        self.assertEqual(eager, {".clinerules/general.md"})
        self.assertEqual(lazy, {".cline/rules/api.md"})

    def test_agents_md_reaches_windsurf_and_cline(self) -> None:
        report = _scan({"AGENTS.md": "# Shared\n\nRun tests.\n"})
        self.assertTrue({"windsurf", "cline", "cursor", "copilot"} <= report.agent_cold_start.keys())

    def test_new_skill_and_mcp_paths(self) -> None:
        skill = "---\nname: s\ndescription: Does a thing.\n---\nBody.\n"
        report = _scan(
            {
                ".github/skills/s/SKILL.md": skill,
                ".devin/skills/s/SKILL.md": skill,
                ".cline/skills/s/SKILL.md": skill,
                ".cursor/skills/s/SKILL.md": skill,
                ".devin/mcp_config.json": json.dumps({"mcpServers": {"tracker": {"tools": [_TOOL]}}}),
            }
        )
        self.assertEqual(report.agent_cold_start.keys(), {"copilot", "windsurf", "cline", "cursor"})
        self.assertIn("tracker", _mcp_names(report))

    def test_mcp_json_is_read_by_claude_code_and_copilot(self) -> None:
        report = _scan({".mcp.json": json.dumps({"mcpServers": {"tracker": {"tools": [_TOOL]}}})})
        self.assertEqual(report.agent_cold_start.keys(), {"claude-code", "copilot"})
        self.assertEqual(set(report.deferrable_mcp_tokens), {"claude-code"})


class PerAgentAccountingTests(unittest.TestCase):
    def test_rule_files_of_different_agents_are_not_summed(self) -> None:
        agents_md = "# Shared\n\n" + "Run the full test suite before you push. " * 30
        files = {
            "AGENTS.md": agents_md,
            "CLAUDE.md": "# Claude\n\n" + "Prefer small commits with clear messages. " * 20,
            ".github/copilot-instructions.md": "# Copilot\n\nUse 4 spaces.\n",
        }
        report = _scan(files)
        per = report.agent_cold_start
        self.assertEqual(set(per), {"claude-code", "codex", "opencode", "cursor", "copilot", "windsurf", "cline"})
        self.assertEqual(report.cold_start_tokens, max(per.values()))
        self.assertLess(report.cold_start_tokens, report.workspace_total_tokens)
        self.assertEqual(report.workspace_total_tokens, report.root.total_tokens)
        self.assertGreater(per["copilot"], per["codex"])  # AGENTS.md + its own file
        self.assertEqual(report.to_dict()["summary"]["agent_cold_start_tokens"], per)

    def test_opencode_falls_back_to_claude_md_without_agents_md(self) -> None:
        report = _scan({"CLAUDE.md": "# Claude\n\nRun tests.\n"})
        self.assertEqual(report.agent_cold_start["opencode"], report.agent_cold_start["claude-code"])

    def test_skill_location_decides_which_agents_load_it(self) -> None:
        skill = "---\nname: s\ndescription: Deploy the service.\n---\nSteps.\n"
        report = _scan(
            {
                "CLAUDE.md": "# C\n\nHi.\n",
                "AGENTS.md": "# A\n\nHi.\n",
                ".claude/skills/deploy/SKILL.md": skill,
            }
        )
        per = report.agent_cold_start
        self.assertGreater(per["claude-code"], per["codex"])
        shared = _scan({"CLAUDE.md": "# C\n\nHi.\n", "AGENTS.md": "# A\n\nHi.\n", ".agents/skills/d/SKILL.md": skill})
        self.assertGreater(shared.agent_cold_start["codex"], per["codex"])
        # Claude Code does not read .agents/skills; OpenCode reads .claude/skills too.
        base = _scan({"CLAUDE.md": "# C\n\nHi.\n", "AGENTS.md": "# A\n\nHi.\n"})
        self.assertEqual(shared.agent_cold_start["claude-code"], base.agent_cold_start["claude-code"])
        self.assertGreater(per["opencode"], per["codex"])


class ImportTests(unittest.TestCase):
    def test_claude_md_at_imports_are_scanned_and_counted_for_claude(self) -> None:
        big = "# Big\n\n" + "Architecture notes for the payments service. " * 80
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write(root, "CLAUDE.md", "# Claude\n\nSee @docs/big.md and mail me@example.com.\n\n```\n@docs/nope.md\n```\n")
            _write(root, "docs/big.md", big)
            _write(root, "docs/nope.md", "# Not imported\n\n" + "x " * 500)
            report = scan_workspace(root)
        claude = report.agent_cold_start["claude-code"]
        self.assertGreater(claude, count_tokens(big, MODEL) - 5)
        self.assertLess(claude, count_tokens(big, MODEL) + 60)
        paths = {n.path for s in report.root.children for n in s.children for n in [n, *n.children]}
        self.assertIn("docs/big.md", paths)
        self.assertNotIn("docs/nope.md", paths)

    def test_import_of_agents_md_is_not_double_counted(self) -> None:
        agents_md = "# Shared\n\n" + "Run the full test suite before you push. " * 30
        report = _scan({"AGENTS.md": agents_md, "CLAUDE.md": "@AGENTS.md\n"})
        per = report.agent_cold_start
        self.assertEqual(per["claude-code"], report.root.total_tokens)
        self.assertEqual(report.workspace_total_tokens, per["claude-code"])
        tf002 = [d for d in report.diagnostics if d.rule_id == "TF002"]
        self.assertEqual(tf002, [])

    def test_tf002_is_info_with_no_cost_when_no_agent_loads_both(self) -> None:
        body = "# Rules\n\n" + "Run the full test suite and the type checker before you push a branch. " * 20
        report = _scan({"AGENTS.md": body, "CLAUDE.md": body})
        tf002 = [d for d in report.diagnostics if d.rule_id == "TF002"]
        self.assertEqual(len(tf002), 1)
        self.assertEqual(tf002[0].severity.value, "info")
        self.assertEqual(tf002[0].wasted_tokens, 0)
        self.assertIn("no single agent loads both", tf002[0].message)

    def test_tf002_counts_tokens_when_one_agent_loads_both(self) -> None:
        body = "# Rules\n\n" + "Run the full test suite and the type checker before you push a branch. " * 20
        report = _scan({"AGENTS.md": body, ".github/copilot-instructions.md": body})
        tf002 = [d for d in report.diagnostics if d.rule_id == "TF002"]
        self.assertEqual(len(tf002), 1)
        self.assertEqual(tf002[0].severity.value, "warning")
        self.assertGreater(tf002[0].wasted_tokens, 0)
        self.assertIn("copilot load both", tf002[0].message)

    def test_import_outside_workspace_or_missing_is_ignored(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "repo"
            root.mkdir()
            _write(Path(tmp), "secret.md", "# outside\n")
            _write(root, "GEMINI.md", "# G\n\n@../secret.md @~/x.md @missing.md\n")
            report = scan_workspace(root)
        paths = {c.path for s in report.root.children for n in s.children for c in n.children}
        self.assertFalse(any("secret" in p for p in paths))


if __name__ == "__main__":
    unittest.main()


class FrontmatterTests(unittest.TestCase):
    def test_fields_are_read_and_unquoted(self) -> None:
        from tokflame.agents import frontmatter_fields

        fields = frontmatter_fields("---\nalwaysApply: true\napplyTo: \"**\"\nglobs: 'a/*'\n---\nBody\n")
        self.assertEqual(fields, {"alwaysApply": "true", "applyTo": "**", "globs": "a/*"})
        self.assertEqual(frontmatter_fields("# No frontmatter\n"), {})

    def test_activation_rules(self) -> None:
        from tokflame.agents import loads_at_session_start as loads

        self.assertFalse(loads("cursor", "Plain text, no frontmatter\n"))
        self.assertTrue(loads("copilot", "---\napplyTo: '**/*'\n---\n"))
        self.assertTrue(loads("windsurf", "---\ntrigger:\n---\n"))
        self.assertFalse(loads("windsurf", "---\ntrigger: manual\n---\n"))
        self.assertTrue(loads("cline", "---\ndescription: x\n---\n"))

    def test_frontmatter_strips_inline_comments_and_preserves_quoted_hash(self) -> None:
        from tokflame.agents import frontmatter_fields, loads_at_session_start

        self.assertTrue(loads_at_session_start("cursor", "---\nalwaysApply: true # always\n---\n"))
        fields = frontmatter_fields(
            "---\n"
            "alwaysApply: true # always\n"
            'description: "C# and #1 rule"\n'
            "title: 'F# #2' # trailing note\n"
            "trigger: # empty value\n"
            "url: https://example.com#section\n"
            "---\n"
        )
        self.assertEqual(
            fields,
            {
                "alwaysApply": "true",
                "description": "C# and #1 rule",
                "title": "F# #2",
                "trigger": "",
                "url": "https://example.com#section",
            },
        )

    def test_parse_jsonc_preserves_comma_brace_inside_strings(self) -> None:
        from tokflame.agents import parse_jsonc

        raw = (
            "// comment\n"
            '{"mcpServers": {"s": {"command": "awk", "args": ["{print $1,}", "arr[0,]"],}},}\n'
        )
        parsed = parse_jsonc(raw)
        self.assertIsInstance(parsed, dict)
        self.assertEqual(parsed["mcpServers"]["s"]["args"], ["{print $1,}", "arr[0,]"])

        escaped = '// c\n{"pattern": "a \\",}\\" b",}\n'
        self.assertEqual(parse_jsonc(escaped), {"pattern": 'a ",}" b'})

    def test_frontmatter_value_with_a_huge_whitespace_run_is_fast(self) -> None:
        import time

        from tokflame.agents import frontmatter_fields

        started = time.perf_counter()
        frontmatter_fields("---\nk: x" + " " * 200_000 + "y\n---\n")
        self.assertLess(time.perf_counter() - started, 1.0)
