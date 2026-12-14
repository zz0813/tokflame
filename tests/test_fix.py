from __future__ import annotations

import io
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from tokflame.cli import main
from tokflame.fix import apply_edits, plan_agents_md_fixes

SHARED = (
    "## Code standards\n"
    "- Target Python 3.12 and TypeScript strict mode across all packages.\n"
    "- Never mutate database migrations after merge; create a new revision.\n"
    "- Always run unit tests, type checks and formatting before opening a pull request.\n"
    "- Keep public API handlers idempotent and validate payloads at the boundary.\n"
    "- Prefer structured JSON logging with request ids over print calls.\n"
)
AGENTS = "# Agent instructions\n\n" + SHARED
CLAUDE = (
    "# CLAUDE.md\n\n"
    + SHARED
    + "\n## Claude only\n- Use the plan mode before editing more than three files.\n"
)


def _run(*argv: str) -> tuple[int, str]:
    out = io.StringIO()
    with redirect_stdout(out), redirect_stderr(io.StringIO()):
        rc = main(["fix", *argv])
    return rc, out.getvalue()


class FixPlanTests(unittest.TestCase):
    def test_claude_md_becomes_import_plus_its_own_lines(self) -> None:
        plan = plan_agents_md_fixes({"AGENTS.md": AGENTS, "CLAUDE.md": CLAUDE})
        (edit,) = plan.edits
        self.assertEqual(edit.path, "CLAUDE.md")
        self.assertEqual(
            edit.after,
            "@AGENTS.md\n\n## Claude only\n\n"
            "- Use the plan mode before editing more than three files.\n",
        )
        self.assertIn("keep the 1 lines AGENTS.md lacks", edit.reason)
        self.assertIn("+@AGENTS.md", edit.diff())

    def test_gemini_md_too_and_already_fixed_file_is_left_alone(self) -> None:
        plan = plan_agents_md_fixes(
            {"AGENTS.md": AGENTS, "GEMINI.md": SHARED, "CLAUDE.md": "@AGENTS.md\n"}
        )
        self.assertEqual([e.path for e in plan.edits], ["GEMINI.md"])
        self.assertEqual(plan.edits[0].after, "@AGENTS.md\n")

    def test_cursorrules_is_deleted_or_trimmed_since_cursor_reads_agents_md(self) -> None:
        plan = plan_agents_md_fixes({"AGENTS.md": AGENTS, ".cursorrules": SHARED})
        (edit,) = plan.edits
        self.assertIsNone(edit.after)
        self.assertTrue(edit.diff().startswith("--- a/.cursorrules\n+++ /dev/null\n"))

        extra = SHARED + "- Cursor: keep composer answers short.\n"
        (edit,) = plan_agents_md_fixes({"AGENTS.md": AGENTS, ".cursorrules": extra}).edits
        self.assertEqual(edit.after, "## Code standards\n\n- Cursor: keep composer answers short.\n")

    def test_windsurfrules_is_trimmed_since_windsurf_and_cline_read_agents_md(self) -> None:
        (edit,) = plan_agents_md_fixes({"AGENTS.md": AGENTS, ".windsurfrules": SHARED}).edits
        self.assertEqual(edit.path, ".windsurfrules")
        self.assertIsNone(edit.after)

    def test_without_agents_md_only_a_note(self) -> None:
        plan = plan_agents_md_fixes({"CLAUDE.md": CLAUDE, "GEMINI.md": SHARED})
        self.assertEqual(plan.edits, [])
        self.assertIn("no AGENTS.md", plan.notes[0])

    def test_unrelated_files_are_left_alone(self) -> None:
        plan = plan_agents_md_fixes({"AGENTS.md": AGENTS, "CLAUDE.md": "# Mine\n- Be brief.\n"})
        self.assertEqual((plan.edits, plan.notes), ([], []))


class FixCliTests(unittest.TestCase):
    def test_dry_run_writes_nothing_and_write_applies(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "AGENTS.md").write_text(AGENTS, encoding="utf-8")
            (root / "CLAUDE.md").write_text(CLAUDE, encoding="utf-8")
            rc, out = _run(str(root), "--dry-run")
            self.assertEqual(rc, 0)
            self.assertIn("Dry run: 1 edit(s) shown, nothing written.", out)
            self.assertEqual((root / "CLAUDE.md").read_text(encoding="utf-8"), CLAUDE)

            rc, out = _run(str(root), "--write")
            self.assertEqual(rc, 0)
            self.assertIn("Applied 1 edit(s).", out)
            self.assertTrue(
                (root / "CLAUDE.md").read_text(encoding="utf-8").startswith("@AGENTS.md\n")
            )
            rc, out = _run(str(root))
            self.assertIn("Nothing to fix", out)

    def test_write_refuses_a_file_that_changed_after_reading(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "CLAUDE.md").write_text("changed\n", encoding="utf-8")
            plan = plan_agents_md_fixes({"AGENTS.md": AGENTS, "CLAUDE.md": CLAUDE})
            with self.assertRaises(RuntimeError):
                apply_edits(root, plan.edits)
            self.assertEqual((root / "CLAUDE.md").read_text(encoding="utf-8"), "changed\n")

    def test_demo_shows_claude_md_import_and_heavy_mcp_server(self) -> None:
        rc, out = _run("--demo")
        self.assertEqual(rc, 0)
        self.assertIn("+@AGENTS.md", out)
        self.assertIn("MCP server 'enterprise-cloud-suite' costs", out)
        rc, _ = _run("--demo", "--write")
        self.assertEqual(rc, 2)


if __name__ == "__main__":
    unittest.main()
