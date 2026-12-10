"""Tests for scripts/leaderboard/run.py."""

from __future__ import annotations

import importlib.util
import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from typing import Any
from unittest.mock import patch


def _load_run_module() -> Any:
    script_path = Path(__file__).parents[1] / "scripts" / "leaderboard" / "run.py"
    module_name = "tokflame_leaderboard_run"
    spec = importlib.util.spec_from_file_location(module_name, script_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


run_mod: Any = _load_run_module()


class TestLeaderboardValidation(unittest.TestCase):
    def test_validate_entry_npm_pin_ok_and_missing(self) -> None:
        valid = {
            "name": "memory",
            "package": "@modelcontextprotocol/server-memory",
            "version": "2026.1.0",
            "ecosystem": "npm",
            "command": ["npx", "-y", "@modelcontextprotocol/server-memory@2026.1.0"],
        }
        self.assertIsNone(run_mod.validate_entry(valid))

        unpinned = dict(valid, command=["npx", "-y", "@modelcontextprotocol/server-memory"])
        err = run_mod.validate_entry(unpinned)
        self.assertIsNotNone(err)
        self.assertIn("@modelcontextprotocol/server-memory@2026.1.0", str(err))

    def test_validate_entry_pypi_pin_ok_and_missing(self) -> None:
        valid = {
            "name": "git",
            "package": "mcp-server-git",
            "version": "0.6.1",
            "ecosystem": "pypi",
            "command": ["uvx", "mcp-server-git==0.6.1"],
        }
        self.assertIsNone(run_mod.validate_entry(valid))

        unpinned = dict(valid, command=["uvx", "mcp-server-git"])
        err = run_mod.validate_entry(unpinned)
        self.assertIsNotNone(err)
        self.assertIn("mcp-server-git==0.6.1", str(err))

    def test_validate_entry_local_ok_without_pin(self) -> None:
        local_entry = {
            "name": "tokflame",
            "package": "tokflame",
            "version": "0.1.0",
            "ecosystem": "local",
            "command": [sys.executable, "-m", "tokflame", "mcp"],
        }
        self.assertIsNone(run_mod.validate_entry(local_entry))

    def test_validate_entry_missing_required_keys(self) -> None:
        base = {
            "name": "srv",
            "package": "pkg",
            "version": "1.0.0",
            "ecosystem": "local",
            "command": ["srv"],
        }
        for key in ("name", "package", "version", "ecosystem", "command"):
            broken = dict(base)
            del broken[key]
            self.assertIsNotNone(run_mod.validate_entry(broken), f"Expected error missing {key}")


class TestLeaderboardRunner(unittest.TestCase):
    def test_main_refuses_without_github_actions_or_allow_local(self) -> None:
        err_buf = io.StringIO()
        clean_env = {k: v for k, v in os.environ.items() if k != "GITHUB_ACTIONS"}
        with patch.dict(os.environ, clean_env, clear=True), redirect_stderr(err_buf):
            rc = run_mod.main([])
        self.assertEqual(rc, 2)
        self.assertTrue(err_buf.getvalue().strip())

    def test_render_markdown_ranking_failed_last_sections_and_pipe_escape(self) -> None:
        fixture = {
            "generated_at": "2026-12-10T00:00:00Z",
            "tokflame_version": "0.1.0",
            "model": "claude-4-sonnet",
            "runner": {"os": "Linux", "python": "3.12.0"},
            "servers": [
                {
                    "name": "broken|server",
                    "package": "bad-pkg",
                    "version": "0.1.0",
                    "ecosystem": "npm",
                    "command": ["npx", "-y", "bad-pkg@0.1.0"],
                    "notes": "",
                    "ok": False,
                    "error": "boom | pipe",
                    "tool_count": 0,
                    "schema_tokens": 0,
                    "tokens_per_tool": 0,
                    "top_tools": [],
                    "findings": {"TF001": 0, "TF004": 0, "TF006": 0},
                },
                {
                    "name": "small-srv",
                    "package": "small",
                    "version": "1.0.0",
                    "ecosystem": "npm",
                    "command": ["npx", "-y", "small@1.0.0"],
                    "notes": "",
                    "ok": True,
                    "error": "",
                    "tool_count": 2,
                    "schema_tokens": 300,
                    "tokens_per_tool": 150,
                    "top_tools": [],
                    "findings": {"TF001": 0, "TF004": 1, "TF006": 0},
                },
                {
                    "name": "heavy-srv",
                    "package": "heavy",
                    "version": "2.0.0",
                    "ecosystem": "npm",
                    "command": ["npx", "-y", "heavy@2.0.0"],
                    "notes": "",
                    "ok": True,
                    "error": "",
                    "tool_count": 10,
                    "schema_tokens": 4500,
                    "tokens_per_tool": 450,
                    "top_tools": [],
                    "findings": {"TF001": 1, "TF004": 2, "TF006": 1},
                },
            ],
        }
        md = run_mod.render_markdown(fixture)
        self.assertIn("# MCP Server Schema Leaderboard", md)
        self.assertIn("## Methodology", md)
        self.assertIn("## Reproduce", md)
        self.assertIn("## Corrections & opt-out", md)
        self.assertIn(r"broken\|server", md)
        self.assertIn(r"boom \| pipe", md)

        idx_heavy = md.index("| 1 | heavy-srv |")
        idx_small = md.index("| 2 | small-srv |")
        idx_failed = md.index(r"| — | broken\|server |")
        self.assertLess(idx_heavy, idx_small)
        self.assertLess(idx_small, idx_failed)

    def test_end_to_end_allow_local_with_tokflame_mcp(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            servers_file = tmp_dir / "servers.json"
            out_json = tmp_dir / "out" / "leaderboard.json"
            out_md = tmp_dir / "out" / "leaderboard.md"

            manifest = {
                "servers": [
                    {
                        "name": "tokflame",
                        "package": "tokflame",
                        "version": "0.1.0",
                        "ecosystem": "local",
                        "command": [sys.executable, "-m", "tokflame", "mcp"],
                        "env": {},
                        "notes": "Self-verification entry",
                    }
                ]
            }
            servers_file.write_text(json.dumps(manifest), encoding="utf-8")

            out_buf = io.StringIO()
            err_buf = io.StringIO()
            with redirect_stdout(out_buf), redirect_stderr(err_buf):
                rc = run_mod.main(
                    [
                        "--allow-local",
                        "--servers",
                        str(servers_file),
                        "--out-json",
                        str(out_json),
                        "--out-md",
                        str(out_md),
                        "--timeout",
                        "15",
                    ]
                )

            self.assertEqual(rc, 0, err_buf.getvalue())
            self.assertTrue(out_json.is_file())
            self.assertTrue(out_md.is_file())
            self.assertIn("1 ok, 0 failed", out_buf.getvalue())

            data = json.loads(out_json.read_text(encoding="utf-8"))
            self.assertEqual(len(data["servers"]), 1)
            row = data["servers"][0]
            self.assertTrue(row["ok"])
            self.assertEqual(row["tool_count"], 4)
            self.assertGreater(row["schema_tokens"], 0)
            self.assertGreater(row["tokens_per_tool"], 0)
            self.assertEqual(set(row["findings"].keys()), {"TF001", "TF004", "TF006"})

            md = out_md.read_text(encoding="utf-8")
            self.assertIn("| 1 | tokflame |", md)
            self.assertIn("## Methodology", md)
            self.assertIn("## Reproduce", md)
            self.assertIn("## Corrections & opt-out", md)
