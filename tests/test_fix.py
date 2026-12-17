from __future__ import annotations

import io
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from tokflame.agents import import_targets
from tokflame.cli import main
from tokflame.fix import (
    FileEdit,
    _split_frontmatter,
    _unique_lines,
    apply_edits,
    plan_agents_md_fixes,
)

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

    def test_lazy_rule_files_are_not_modified(self) -> None:
        lazy_files = {
            "AGENTS.md": AGENTS,
            ".cursor/rules/py.mdc": "---\nalwaysApply: false\n---\n\n" + SHARED,
            ".github/instructions/py.instructions.md": "---\napplyTo: '**/*.py'\n---\n\n" + SHARED,
            ".windsurf/rules/manual.md": "---\ntrigger: manual\n---\n\n" + SHARED,
            ".clinerules/py.md": "---\npaths: src/**\n---\n\n" + SHARED,
        }
        plan = plan_agents_md_fixes(lazy_files)
        self.assertEqual((plan.edits, plan.notes), ([], []))

    def test_eager_rule_dir_file_keeps_frontmatter_when_trimmed(self) -> None:
        canonical = AGENTS + "\n---\n"
        eager_mdc = (
            "---\n"
            "description: Always-on cursor rules\n"
            "alwaysApply: true\n"
            "---\n\n"
            + SHARED
            + "\n## Cursor only\n- Prefer small diffs.\n"
        )
        plan = plan_agents_md_fixes({"AGENTS.md": canonical, ".cursor/rules/global.mdc": eager_mdc})
        (edit,) = plan.edits
        self.assertEqual(edit.path, ".cursor/rules/global.mdc")
        self.assertEqual(
            edit.after,
            "---\n"
            "description: Always-on cursor rules\n"
            "alwaysApply: true\n"
            "---\n\n"
            "## Cursor only\n\n"
            "- Prefer small diffs.\n",
        )

    def test_frontmatter_preserved_verbatim_before_import(self) -> None:
        canonical = AGENTS + "\n---\n"
        claude_fm = (
            "---\n"
            "owner: platform\n"
            "---\n\n"
            + SHARED
            + "\n## Claude only\n- Keep pull requests focused.\n"
        )
        unique = _unique_lines(claude_fm, canonical)
        self.assertEqual(unique[:3], ["---", "owner: platform", "---"])

        plan = plan_agents_md_fixes({"AGENTS.md": canonical, "CLAUDE.md": claude_fm})
        (edit,) = plan.edits
        self.assertEqual(
            edit.after,
            "---\n"
            "owner: platform\n"
            "---\n\n"
            "@AGENTS.md\n\n"
            "## Claude only\n\n"
            "- Keep pull requests focused.\n",
        )

    def test_fenced_code_blocks_are_atomic_and_ignore_heading_rules(self) -> None:
        canonical = AGENTS + "\n```bash\npytest\n```\n"
        claude_code = (
            "# CLAUDE.md\n\n"
            + SHARED
            + "\n## Duplicate commands\n"
            "```bash\n"
            "pytest\n"
            "```\n"
            "\n## Unique commands\n"
            "```bash\n"
            "# Run tests\n"
            "pytest\n"
            "```\n"
            "\n## Tilde commands\n"
            "~~~~sh\n"
            "~~~\n"
            "# Tilde comment\n"
            "make check\n"
            "~~~~\n"
        )
        plan = plan_agents_md_fixes({"AGENTS.md": canonical, "CLAUDE.md": claude_code})
        (edit,) = plan.edits
        self.assertEqual(
            edit.after,
            "@AGENTS.md\n\n"
            "## Unique commands\n\n"
            "```bash\n"
            "# Run tests\n"
            "pytest\n"
            "```\n\n"
            "## Tilde commands\n\n"
            "~~~~sh\n"
            "~~~\n"
            "# Tilde comment\n"
            "make check\n"
            "~~~~\n",
        )

    def test_nested_claude_md_uses_relative_import_and_is_idempotent(self) -> None:
        nested = (
            "# Nested CLAUDE\n\n"
            + SHARED
            + "\n## Claude only\n- Confirm before destructive commands.\n"
        )
        plan = plan_agents_md_fixes({"AGENTS.md": AGENTS, ".claude/CLAUDE.md": nested})
        (edit,) = plan.edits
        self.assertEqual(edit.path, ".claude/CLAUDE.md")
        assert edit.after is not None
        self.assertTrue(edit.after.startswith("@../AGENTS.md\n"))
        self.assertEqual(import_targets(".claude/CLAUDE.md", edit.after), ["AGENTS.md"])

        # Already-fixed nested file is not rewritten again
        second = plan_agents_md_fixes({"AGENTS.md": AGENTS, ".claude/CLAUDE.md": edit.after})
        self.assertEqual(second.edits, [])

        # Nested file with no unique lines becomes a 1-line relative import
        plain = plan_agents_md_fixes({"AGENTS.md": AGENTS, ".claude/CLAUDE.md": SHARED})
        (plain_edit,) = plain.edits
        self.assertEqual(plain_edit.after, "@../AGENTS.md\n")
        self.assertEqual(import_targets(".claude/CLAUDE.md", plain_edit.after), ["AGENTS.md"])
        # Already-fixed with relative import plus no unique lines is left alone
        already_fixed = {"AGENTS.md": AGENTS, ".claude/CLAUDE.md": "@../AGENTS.md\n"}
        self.assertEqual(plan_agents_md_fixes(already_fixed).edits, [])
        # Existing relative import line is stripped from unique lines rather than duplicated
        self.assertEqual(
            _unique_lines("@../AGENTS.md\n" + SHARED, AGENTS, import_line="@../AGENTS.md"),
            [],
        )


    def test_leading_horizontal_rule_is_not_treated_as_frontmatter(self) -> None:
        claude = "---\n" + SHARED + "---\n\n## Claude only\n- Be brief.\n"
        plan = plan_agents_md_fixes({"AGENTS.md": AGENTS, "CLAUDE.md": claude})
        self.assertEqual(len(plan.edits), 1)
        after = plan.edits[0].after or ""
        self.assertTrue(after.startswith("@AGENTS.md\n"))
        self.assertNotIn("Target Python 3.12", after)
        self.assertIn("- Be brief.", after)

    def test_mixed_line_endings_keep_the_majority_style(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = root / "CLAUDE.md"
            target.write_bytes(b"a\nb\nc\r\n")
            apply_edits(root, [FileEdit("CLAUDE.md", "a\nb\nc\n", "x\ny\n", "mixed")])
            self.assertEqual(target.read_bytes(), b"x\ny\n")


    def test_frontmatter_with_comment_lines_is_kept_whole(self) -> None:
        mdc = "---\n# Always on\ndescription: g\nalwaysApply: true\n---\nbody\n"
        self.assertEqual(_split_frontmatter(mdc)[0][-1], "---")
        self.assertEqual(len(_split_frontmatter(mdc)[0]), 5)
        self.assertEqual(len(_split_frontmatter("---\n---\nbody\n")[0]), 2)

    def test_empty_code_fence_is_not_treated_as_a_duplicate(self) -> None:
        claude = AGENTS + "\n## Template\n```json\n```\n"
        plan = plan_agents_md_fixes({"AGENTS.md": AGENTS, "CLAUDE.md": claude})
        self.assertIn("## Template", plan.edits[0].after or "")

    def test_apply_edits_never_follows_a_planted_temp_link(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "work"
            root.mkdir()
            outside = Path(tmp) / "victim.txt"
            outside.write_text("precious\n")
            (root / "CLAUDE.md").write_text("OLD\n")
            try:
                os.symlink(outside, root / "CLAUDE.md.tokflame-tmp")
            except (OSError, NotImplementedError):
                self.skipTest("symlinks unavailable")
            apply_edits(root, [FileEdit("CLAUDE.md", "OLD\n", "@AGENTS.md\n", "t")])
            self.assertEqual(outside.read_text(), "precious\n")
            self.assertFalse((root / "CLAUDE.md").is_symlink())
            self.assertEqual((root / "CLAUDE.md").read_text(), "@AGENTS.md\n")

    def test_apply_edits_refuses_a_read_only_file_before_touching_anything(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "A.md").write_text("a\n")
            (root / "B.md").write_text("b\n")
            os.chmod(root / "B.md", 0o444)
            try:
                if os.access(root / "B.md", os.W_OK):
                    self.skipTest("read-only bit not enforced here")
                with self.assertRaises(RuntimeError):
                    apply_edits(
                        root,
                        [FileEdit("A.md", "a\n", "x\n", "t"), FileEdit("B.md", "b\n", "y\n", "t")],
                    )
                self.assertEqual((root / "A.md").read_text(), "a\n")
            finally:
                os.chmod(root / "B.md", 0o644)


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

    def test_fix_write_skips_a_rule_file_that_is_already_a_symlink(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "AGENTS.md").write_text(AGENTS, encoding="utf-8")
            (root / "GEMINI.md").write_text(CLAUDE, encoding="utf-8")
            try:
                os.symlink(root / "AGENTS.md", root / "CLAUDE.md")
            except (OSError, NotImplementedError):
                self.skipTest("symlinks unavailable")
            rc, out = _run(str(root), "--write")
            self.assertEqual(rc, 0, out)
            self.assertIn("CLAUDE.md is a symlink", out)
            self.assertTrue((root / "GEMINI.md").read_text(encoding="utf-8").startswith("@AGENTS.md"))
            self.assertEqual((root / "AGENTS.md").read_text(encoding="utf-8"), AGENTS)

    def test_apply_edits_refuses_symlink_and_is_atomic(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            agents_path = root / "AGENTS.md"
            agents_path.write_text(AGENTS, encoding="utf-8")
            gemini_path = root / "GEMINI.md"
            gemini_path.write_text(SHARED, encoding="utf-8")
            claude_link = root / "CLAUDE.md"
            try:
                os.symlink(agents_path, claude_link)
            except OSError as exc:
                self.skipTest(f"symlinks unavailable: {exc}")

            edits = [
                FileEdit("GEMINI.md", SHARED, "@AGENTS.md\n", "valid first edit"),
                FileEdit("CLAUDE.md", AGENTS, "@AGENTS.md\n", "symlink second edit"),
            ]
            with self.assertRaises(RuntimeError) as ctx:
                apply_edits(root, edits)
            self.assertIn("symlink", str(ctx.exception).lower())
            self.assertIn("CLAUDE.md", str(ctx.exception))
            self.assertEqual(agents_path.read_text(encoding="utf-8"), AGENTS)
            self.assertEqual(gemini_path.read_text(encoding="utf-8"), SHARED)

    def test_apply_edits_does_not_write_through_a_hard_link(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            agents_path = root / "AGENTS.md"
            agents_path.write_text(AGENTS, encoding="utf-8")
            claude_path = root / "CLAUDE.md"
            try:
                os.link(agents_path, claude_path)
            except OSError as exc:
                self.skipTest(f"hard links unavailable: {exc}")

            apply_edits(root, [FileEdit("CLAUDE.md", AGENTS, "@AGENTS.md\n", "hard link")])

            self.assertEqual(agents_path.read_text(encoding="utf-8"), AGENTS)
            self.assertEqual(claude_path.read_text(encoding="utf-8"), "@AGENTS.md\n")
            self.assertEqual([p.name for p in root.iterdir() if "tmp" in p.name], [])

    def test_apply_edits_refuses_symlink_delete_and_symlink_parent(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            root = base / "ws"
            outside_dir = base / "outside_dir"
            root.mkdir()
            outside_dir.mkdir()
            agents_path = root / "AGENTS.md"
            agents_path.write_text(AGENTS, encoding="utf-8")
            outside_claude = outside_dir / "CLAUDE.md"
            outside_claude.write_text(SHARED, encoding="utf-8")
            cursor_link = root / ".cursorrules"
            claude_dir_link = root / ".claude"
            try:
                os.symlink(agents_path, cursor_link)
                os.symlink(outside_dir, claude_dir_link, target_is_directory=True)
            except OSError as exc:
                self.skipTest(f"symlinks unavailable: {exc}")

            with self.assertRaises(RuntimeError) as ctx_del:
                apply_edits(root, [FileEdit(".cursorrules", AGENTS, None, "delete symlink")])
            self.assertIn("symlink", str(ctx_del.exception).lower())
            self.assertTrue(agents_path.exists())
            self.assertEqual(agents_path.read_text(encoding="utf-8"), AGENTS)

            with self.assertRaises(RuntimeError) as ctx_dir:
                apply_edits(
                    root, [FileEdit(".claude/CLAUDE.md", SHARED, "@../AGENTS.md\n", "parent link")]
                )
            self.assertIn("symlink", str(ctx_dir.exception).lower())
            self.assertEqual(outside_claude.read_text(encoding="utf-8"), SHARED)

    def test_apply_edits_refuses_path_outside_base_without_partial_writes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            root = base / "ws"
            root.mkdir()
            (root / "CLAUDE.md").write_text(SHARED, encoding="utf-8")
            outside = base / "outside.md"
            outside.write_text("keep me\n", encoding="utf-8")

            edits = [
                FileEdit("CLAUDE.md", SHARED, "@AGENTS.md\n", "valid first"),
                FileEdit("../outside.md", "keep me\n", "overwritten\n", "escape"),
            ]
            with self.assertRaises(RuntimeError) as ctx:
                apply_edits(root, edits)
            self.assertIn("outside", str(ctx.exception).lower())
            self.assertIn("../outside.md", str(ctx.exception))
            self.assertEqual((root / "CLAUDE.md").read_text(encoding="utf-8"), SHARED)
            self.assertEqual(outside.read_text(encoding="utf-8"), "keep me\n")

    def test_apply_edits_atomic_when_later_file_changed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "CLAUDE.md").write_text(SHARED, encoding="utf-8")
            (root / "GEMINI.md").write_text("modified on disk\n", encoding="utf-8")
            edits = [
                FileEdit("CLAUDE.md", SHARED, "@AGENTS.md\n", "first"),
                FileEdit("GEMINI.md", SHARED, "@AGENTS.md\n", "second"),
            ]
            with self.assertRaises(RuntimeError) as ctx:
                apply_edits(root, edits)
            self.assertIn("changed since it was read", str(ctx.exception))
            self.assertEqual((root / "CLAUDE.md").read_text(encoding="utf-8"), SHARED)

    def test_apply_edits_handles_bom_and_preserves_bom_and_line_endings(self) -> None:
        cases = [
            ("bom_lf", True, False),
            ("no_bom_crlf", False, True),
            ("bom_crlf", True, True),
            ("no_bom_lf", False, False),
        ]
        for label, use_bom, use_crlf in cases:
            with self.subTest(label), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                (root / "AGENTS.md").write_bytes(AGENTS.encode("utf-8"))
                payload = CLAUDE.replace("\n", "\r\n") if use_crlf else CLAUDE
                encoding = "utf-8-sig" if use_bom else "utf-8"
                (root / "CLAUDE.md").write_bytes(payload.encode(encoding))

                rc, out = _run(str(root), "--write")
                self.assertEqual(rc, 0, out)
                self.assertIn("Applied 1 edit(s).", out)

                raw = (root / "CLAUDE.md").read_bytes()
                self.assertEqual(raw.startswith(b"\xef\xbb\xbf"), use_bom)
                self.assertNotIn(b"\r\r\n", raw)
                if use_crlf:
                    self.assertIn(b"\r\n", raw)
                    self.assertNotIn(b"\n", raw.replace(b"\r\n", b""))
                else:
                    self.assertNotIn(b"\r\n", raw)
                    self.assertIn(b"\n", raw)
                self.assertTrue(raw.decode("utf-8-sig").startswith("@AGENTS.md"))

    def test_apply_edits_refuses_non_utf8_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bad_bytes = (SHARED + "\n").encode("utf-8") + b"\xff\xfe\x80\n"
            (root / "AGENTS.md").write_bytes(AGENTS.encode("utf-8"))
            (root / "CLAUDE.md").write_bytes(bad_bytes)

            with self.assertRaises(RuntimeError) as ctx:
                apply_edits(root, [FileEdit("CLAUDE.md", "ignored", "@AGENTS.md\n", "test")])
            self.assertEqual(
                str(ctx.exception), "CLAUDE.md is not valid UTF-8; refusing to overwrite"
            )
            self.assertEqual((root / "CLAUDE.md").read_bytes(), bad_bytes)

            # CLI catches RuntimeError and returns exit code 2 without modifying the file
            rc, _ = _run(str(root), "--write")
            self.assertEqual(rc, 2)
            self.assertEqual((root / "CLAUDE.md").read_bytes(), bad_bytes)


if __name__ == "__main__":
    unittest.main()
