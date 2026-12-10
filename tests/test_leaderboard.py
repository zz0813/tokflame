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

from tokflame.probe import ProbeResult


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


def _sample_manifest_and_payload(
    *,
    generated_at: str = "2026-12-10T00:00:00Z",
    runner: dict[str, str] | None = None,
    ok: bool = True,
) -> tuple[dict[str, Any], dict[str, Any]]:
    manifest: dict[str, Any] = {
        "servers": [
            {
                "name": "tokflame",
                "package": "tokflame",
                "version": "checkout",
                "ecosystem": "local",
                "command": ["python", "-m", "tokflame", "mcp"],
                "env": {},
                "notes": "reference row",
            }
        ]
    }
    payload: dict[str, Any] = {
        "generated_at": generated_at,
        "tokflame_version": "0.1.0",
        "model": "claude-4-sonnet",
        "runner": runner or {"os": "Linux", "python": "3.12.0"},
        "servers": [
            {
                "name": "tokflame",
                "package": "tokflame",
                "version": "checkout",
                "ecosystem": "local",
                "command": ["python", "-m", "tokflame", "mcp"],
                "notes": "reference row",
                "ok": ok,
                "error": "" if ok else "failed to start",
                "tool_count": 4 if ok else 0,
                "schema_tokens": 500 if ok else 0,
                "tokens_per_tool": 125 if ok else 0,
                "top_tools": [{"name": "scan", "tokens": 200}] if ok else [],
                "findings": {"TF001": 0, "TF004": 0, "TF006": 0},
            }
        ],
    }
    return manifest, payload


class TestLeaderboardValidation(unittest.TestCase):
    def test_validate_entry_npm_pin_ok_and_rejected(self) -> None:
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

        wrong_pos = {
            "name": "pkg",
            "package": "pkg",
            "version": "1.0.0",
            "ecosystem": "npm",
            "command": ["npx", "-y", "unpinned", "pkg@1.0.0"],
        }
        self.assertIsNotNone(run_mod.validate_entry(wrong_pos))

    def test_validate_entry_pypi_pin_ok_and_rejected(self) -> None:
        valid = {
            "name": "git",
            "package": "mcp-server-git",
            "version": "0.6.1",
            "ecosystem": "pypi",
            "command": ["uvx", "--from", "mcp-server-git==0.6.1", "mcp-server-git"],
        }
        self.assertIsNone(run_mod.validate_entry(valid))

        missing_from = dict(valid, command=["uvx", "mcp-server-git==0.6.1"])
        self.assertIsNotNone(run_mod.validate_entry(missing_from))

        unpinned = dict(valid, command=["uvx", "--from", "mcp-server-git", "mcp-server-git"])
        err = run_mod.validate_entry(unpinned)
        self.assertIsNotNone(err)
        self.assertIn("mcp-server-git==0.6.1", str(err))

    def test_validate_entry_local_requires_tokflame(self) -> None:
        local_entry = {
            "name": "tokflame",
            "package": "tokflame",
            "version": "0.1.0",
            "ecosystem": "local",
            "command": [sys.executable, "-m", "tokflame", "mcp"],
        }
        self.assertIsNone(run_mod.validate_entry(local_entry))

        wrong_pkg = dict(local_entry, package="other-server")
        self.assertIsNotNone(run_mod.validate_entry(wrong_pkg))

        wrong_cmd = dict(local_entry, command=[sys.executable, "-m", "other_server"])
        self.assertIsNotNone(run_mod.validate_entry(wrong_cmd))

    def test_validate_entry_missing_required_keys(self) -> None:
        base = {
            "name": "tokflame",
            "package": "tokflame",
            "version": "0.1.0",
            "ecosystem": "local",
            "command": [sys.executable, "-m", "tokflame", "mcp"],
        }
        self.assertIsNone(run_mod.validate_entry(base))
        for key in ("name", "package", "version", "ecosystem", "command"):
            broken = dict(base)
            del broken[key]
            self.assertIsNotNone(run_mod.validate_entry(broken), f"Expected error missing {key}")

    def test_validate_entry_accepts_real_manifest(self) -> None:
        servers_path = Path(__file__).parents[1] / "scripts" / "leaderboard" / "servers.json"
        entries = run_mod.load_servers(servers_path)
        self.assertGreater(len(entries), 0)
        for entry in entries:
            self.assertIsNone(
                run_mod.validate_entry(entry),
                f"Manifest entry '{entry.get('name')}' failed validation",
            )


class TestLeaderboardMeasure(unittest.TestCase):
    def test_measure_refuses_outside_github_actions_without_only_local(self) -> None:
        err_buf = io.StringIO()
        clean_env = {k: v for k, v in os.environ.items() if k != "GITHUB_ACTIONS"}
        with (
            patch.dict(os.environ, clean_env, clear=True),
            patch.object(run_mod, "probe_server") as mock_probe,
            redirect_stderr(err_buf),
        ):
            rc = run_mod.main(["measure"])
        self.assertEqual(rc, 2)
        self.assertTrue(err_buf.getvalue().strip())
        mock_probe.assert_not_called()

    def test_measure_isolates_third_party_servers_only(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            servers_file = tmp_dir / "servers.json"
            out_json = tmp_dir / "out" / "leaderboard.json"
            manifest = {
                "servers": [
                    {
                        "name": "memory",
                        "package": "@modelcontextprotocol/server-memory",
                        "version": "2.2.3",
                        "ecosystem": "npm",
                        "command": ["npx", "-y", "@modelcontextprotocol/server-memory@2.2.3"],
                        "env": {},
                        "notes": "",
                    },
                    {
                        "name": "tokflame",
                        "package": "tokflame",
                        "version": "checkout",
                        "ecosystem": "local",
                        "command": [sys.executable, "-m", "tokflame", "mcp"],
                        "env": {"DEMO": "1"},
                        "notes": "self",
                    },
                ]
            }
            servers_file.write_text(json.dumps(manifest), encoding="utf-8")

            observed: dict[str, tuple[bool, bool]] = {}

            def fake_probe(cmd: list[str], **kwargs: Any) -> ProbeResult:
                cwd = kwargs.get("cwd")
                observed[str(kwargs["name"])] = (
                    bool(kwargs["inherit_env"]),
                    isinstance(cwd, Path) and cwd.is_dir(),
                )
                return ProbeResult(
                    name=str(kwargs.get("name", "")),
                    command=list(cmd),
                    ok=True,
                    tool_count=4,
                    schema_tokens=600,
                    tools=[("scan", 300), ("check", 150)],
                    diagnostics=[],
                    model=str(kwargs.get("model_name", "")),
                )

            clean_env = {k: v for k, v in os.environ.items() if k != "GITHUB_ACTIONS"}
            out_buf = io.StringIO()
            err_buf = io.StringIO()
            with (
                patch.dict(os.environ, clean_env, clear=True),
                patch.object(run_mod, "probe_server", side_effect=fake_probe) as mock_probe,
                redirect_stdout(out_buf),
                redirect_stderr(err_buf),
            ):
                rc = run_mod.main(
                    [
                        "measure",
                        "--only-local",
                        "--servers",
                        str(servers_file),
                        "--out-json",
                        str(out_json),
                    ]
                )

            self.assertEqual(rc, 0, err_buf.getvalue())
            self.assertEqual(mock_probe.call_count, 1)
            _, call_kwargs = mock_probe.call_args
            self.assertEqual(call_kwargs["name"], "tokflame")
            self.assertEqual(call_kwargs["env"], {"DEMO": "1"})
            # tokflame itself keeps the caller's environment and cwd
            self.assertEqual(observed, {"tokflame": (True, False)})

            observed.clear()
            ci_env = dict(clean_env, GITHUB_ACTIONS="true")
            with (
                patch.dict(os.environ, ci_env, clear=True),
                patch.object(run_mod, "probe_server", side_effect=fake_probe),
                redirect_stdout(io.StringIO()),
                redirect_stderr(io.StringIO()),
            ):
                rc = run_mod.main(
                    [
                        "measure",
                        "--servers",
                        str(servers_file),
                        "--out-json",
                        str(tmp_dir / "ci.json"),
                    ]
                )
            self.assertEqual(rc, 0)
            # Third-party servers get the env allowlist and an empty temporary cwd
            self.assertEqual(observed["memory"], (False, True))

            self.assertTrue(out_json.is_file())
            data = json.loads(out_json.read_text(encoding="utf-8"))
            self.assertEqual([row["name"] for row in data["servers"]], ["tokflame"])
            self.assertTrue(data["servers"][0]["ok"])

    def test_measure_all_probes_failing_returns_3_and_writes_json(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            servers_file = tmp_dir / "servers.json"
            out_json = tmp_dir / "leaderboard.json"
            manifest = {
                "servers": [
                    {
                        "name": "tokflame",
                        "package": "tokflame",
                        "version": "checkout",
                        "ecosystem": "local",
                        "command": [sys.executable, "-m", "tokflame", "mcp"],
                        "env": {},
                        "notes": "",
                    }
                ]
            }
            servers_file.write_text(json.dumps(manifest), encoding="utf-8")

            failed = ProbeResult(
                name="tokflame",
                command=[sys.executable, "-m", "tokflame", "mcp"],
                ok=False,
                error="timeout",
            )
            err_buf = io.StringIO()
            with (
                patch.object(run_mod, "probe_server", return_value=failed),
                redirect_stderr(err_buf),
            ):
                rc = run_mod.main(
                    [
                        "measure",
                        "--only-local",
                        "--servers",
                        str(servers_file),
                        "--out-json",
                        str(out_json),
                    ]
                )

            self.assertEqual(rc, 3)
            self.assertIn("error: no server probed successfully", err_buf.getvalue())
            self.assertTrue(out_json.is_file())


class TestLeaderboardPublish(unittest.TestCase):
    def test_publish_rejects_unknown_key_wrong_type_and_mismatched_package(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            manifest, base_payload = _sample_manifest_and_payload()
            servers_file = tmp_dir / "servers.json"
            servers_file.write_text(json.dumps(manifest), encoding="utf-8")

            # 1. Unknown top-level key
            unknown_top = json.loads(json.dumps(base_payload))
            unknown_top["extra_key"] = "nope"

            # 2. Wrong type (bool for int field)
            wrong_type = json.loads(json.dumps(base_payload))
            wrong_type["servers"][0]["tool_count"] = True

            # 3. Row whose package is not in the manifest
            wrong_pkg = json.loads(json.dumps(base_payload))
            wrong_pkg["servers"][0]["package"] = "evil-pkg"

            for idx, bad_payload in enumerate((unknown_top, wrong_type, wrong_pkg)):
                in_file = tmp_dir / f"in_{idx}.json"
                out_json = tmp_dir / f"out_{idx}.json"
                out_md = tmp_dir / f"out_{idx}.md"
                in_file.write_text(json.dumps(bad_payload), encoding="utf-8")

                err_buf = io.StringIO()
                with redirect_stderr(err_buf):
                    rc = run_mod.main(
                        [
                            "publish",
                            "--in",
                            str(in_file),
                            "--servers",
                            str(servers_file),
                            "--out-json",
                            str(out_json),
                            "--out-md",
                            str(out_md),
                        ]
                    )
                self.assertEqual(rc, 2, f"case {idx} should fail with rc 2")
                self.assertTrue(err_buf.getvalue().strip())
                self.assertFalse(out_json.exists())
                self.assertFalse(out_md.exists())

    def test_publish_all_rows_failing_returns_3(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            manifest, payload = _sample_manifest_and_payload(ok=False)
            servers_file = tmp_dir / "servers.json"
            in_file = tmp_dir / "in.json"
            out_json = tmp_dir / "out.json"
            out_md = tmp_dir / "out.md"
            servers_file.write_text(json.dumps(manifest), encoding="utf-8")
            in_file.write_text(json.dumps(payload), encoding="utf-8")

            err_buf = io.StringIO()
            with redirect_stderr(err_buf):
                rc = run_mod.main(
                    [
                        "publish",
                        "--in",
                        str(in_file),
                        "--servers",
                        str(servers_file),
                        "--out-json",
                        str(out_json),
                        "--out-md",
                        str(out_md),
                    ]
                )
            self.assertEqual(rc, 3)
            self.assertFalse(out_json.exists())
            self.assertFalse(out_md.exists())

    def test_publish_valid_and_unchanged_with_github_output(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            manifest, payload1 = _sample_manifest_and_payload(
                generated_at="2026-12-10T00:00:00Z",
                runner={"os": "Linux-1", "python": "3.12.0"},
            )
            servers_file = tmp_dir / "servers.json"
            in1 = tmp_dir / "in1.json"
            out_json = tmp_dir / "docs" / "leaderboard.json"
            out_md = tmp_dir / "docs" / "leaderboard.md"
            gh_out1 = tmp_dir / "gh_out1.txt"

            servers_file.write_text(json.dumps(manifest), encoding="utf-8")
            in1.write_text(json.dumps(payload1), encoding="utf-8")

            out_buf1 = io.StringIO()
            with (
                patch.dict(os.environ, {"GITHUB_OUTPUT": str(gh_out1)}),
                redirect_stdout(out_buf1),
            ):
                rc1 = run_mod.main(
                    [
                        "publish",
                        "--in",
                        str(in1),
                        "--servers",
                        str(servers_file),
                        "--out-json",
                        str(out_json),
                        "--out-md",
                        str(out_md),
                    ]
                )

            self.assertEqual(rc1, 0)
            self.assertTrue(out_json.is_file())
            self.assertTrue(out_md.is_file())
            self.assertIn("changed=true", gh_out1.read_text(encoding="utf-8"))

            json_before = out_json.read_text(encoding="utf-8")
            md_before = out_md.read_text(encoding="utf-8")
            json_mtime_before = out_json.stat().st_mtime_ns
            md_mtime_before = out_md.stat().st_mtime_ns

            # Second publish with different generated_at and runner must be a no-op
            _, payload2 = _sample_manifest_and_payload(
                generated_at="2026-12-11T12:34:56Z",
                runner={"os": "Linux-2", "python": "3.13.0"},
            )
            in2 = tmp_dir / "in2.json"
            gh_out2 = tmp_dir / "gh_out2.txt"
            in2.write_text(json.dumps(payload2), encoding="utf-8")

            out_buf2 = io.StringIO()
            with (
                patch.dict(os.environ, {"GITHUB_OUTPUT": str(gh_out2)}),
                redirect_stdout(out_buf2),
            ):
                rc2 = run_mod.main(
                    [
                        "publish",
                        "--in",
                        str(in2),
                        "--servers",
                        str(servers_file),
                        "--out-json",
                        str(out_json),
                        "--out-md",
                        str(out_md),
                    ]
                )

            self.assertEqual(rc2, 0)
            self.assertIn("Leaderboard unchanged.", out_buf2.getvalue())
            self.assertIn("changed=false", gh_out2.read_text(encoding="utf-8"))
            self.assertEqual(out_json.read_text(encoding="utf-8"), json_before)
            self.assertEqual(out_md.read_text(encoding="utf-8"), md_before)
            self.assertEqual(out_json.stat().st_mtime_ns, json_mtime_before)
            self.assertEqual(out_md.stat().st_mtime_ns, md_mtime_before)


class TestLeaderboardRender(unittest.TestCase):
    def test_render_markdown_ranking_failed_last_sections_and_methodology(self) -> None:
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
        self.assertIn(r"`boom \| pipe`", md)
        self.assertNotIn("no secrets", md.lower())
        self.assertIn(
            "- Servers run with a minimal environment allowlist and an empty temporary working "
            "directory; the published table is re-rendered from validated JSON by a separate job.",
            md,
        )

        idx_heavy = md.index("| 1 | heavy-srv |")
        idx_small = md.index("| 2 | small-srv |")
        idx_failed = md.index(r"| — | broken\|server |")
        self.assertLess(idx_heavy, idx_small)
        self.assertLess(idx_small, idx_failed)

    def test_render_markdown_error_code_span_strips_controls_and_escapes(self) -> None:
        fixture = {
            "generated_at": "2026-12-10T00:00:00Z",
            "tokflame_version": "0.1.0",
            "model": "claude-4-sonnet",
            "runner": {"os": "Linux", "python": "3.12.0"},
            "servers": [
                {
                    "name": "evil-srv",
                    "package": "evil",
                    "version": "1.0.0",
                    "ecosystem": "npm",
                    "command": ["npx", "-y", "evil@1.0.0"],
                    "notes": "",
                    "ok": False,
                    "error": "`x` | https://evil.example @user \u202e",
                    "tool_count": 0,
                    "schema_tokens": 0,
                    "tokens_per_tool": 0,
                    "top_tools": [],
                    "findings": {"TF001": 0, "TF004": 0, "TF006": 0},
                }
            ],
        }
        md = run_mod.render_markdown(fixture)
        self.assertNotIn("\u202e", md)

        row_line = next(line for line in md.splitlines() if "| evil-srv |" in line)
        status_cell = row_line.rsplit("| — | ", 1)[1].removesuffix(" |")
        self.assertTrue(status_cell.startswith("`"))
        self.assertTrue(status_cell.endswith("`"))
        self.assertEqual(status_cell.count("`"), 2)
        self.assertNotIn("|", status_cell.replace(r"\|", ""))
        self.assertEqual(status_cell, r"`'x' \| https://evil.example @user`")
