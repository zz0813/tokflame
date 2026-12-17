"""Integration tests for tokflame CLI subcommands and JSON-RPC 2.0 stdio MCP server."""

from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from tokflame.cli import _build_parser, main
from tokflame.mcp_server import MCP_TOOLS, serve_stdio
from tokflame.probe import ProbeResult
from tokflame.procs import ProcessInfo
from tokflame.scanner import analyze_workspace_files
from tokflame.tokenizer import count_tokens, get_model_profile


class CliAndMcpTests(unittest.TestCase):
    def test_cli_demo_exports_html_and_svg(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            html_out = Path(tmp) / "flame.html"
            svg_out = Path(tmp) / "flame.svg"
            buf = io.StringIO()
            err = io.StringIO()
            with redirect_stdout(buf), redirect_stderr(err):
                rc = main(["--demo", "--html", str(html_out), "--svg", str(svg_out), "--no-color"])
            self.assertEqual(rc, 0)
            self.assertTrue(html_out.exists())
            self.assertTrue(svg_out.exists())
            self.assertIn("Workspace Cold-Start Context Profile", buf.getvalue())
            self.assertIn("Prompt-Cache Autopsy", buf.getvalue())

    def test_cli_check_fails_on_bloated_demo_and_passes_on_clean_demo(self) -> None:
        out_fail = io.StringIO()
        with redirect_stdout(out_fail):
            rc_fail = main(["check", "--demo", "--no-color"])
        self.assertEqual(rc_fail, 1)
        self.assertIn("CI GATE: FAILED", out_fail.getvalue())

        out_pass = io.StringIO()
        with redirect_stdout(out_pass):
            rc_pass = main(["check", "--clean-demo", "--no-color"])
        self.assertEqual(rc_pass, 0)
        self.assertIn("CI GATE: PASSED", out_pass.getvalue())

    def test_cli_diff_enforces_max_delta_tokens(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base_json = Path(tmp) / "base.json"
            head_json = Path(tmp) / "head.json"
            with redirect_stdout(io.StringIO()):
                main([" check", "--clean-demo"]) if False else None
                main(["scan", "--demo", "--format", "json", "--out", str(head_json)])
            base_payload = json.loads(head_json.read_text(encoding="utf-8"))
            base_payload["summary"]["cold_start_tokens"] = 500
            base_payload["tree"]["children"] = []
            base_json.write_text(json.dumps(base_payload), encoding="utf-8")

            out = io.StringIO()
            err = io.StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                rc = main(["diff", str(base_json), str(head_json), "--max-delta-tokens", "1000"])
            self.assertEqual(rc, 1)

    def test_mcp_own_schema_budget_is_ultra_compact(self) -> None:
        serialized = json.dumps(MCP_TOOLS)
        self.assertLess(count_tokens(serialized, prefer_heuristic=True), 550)

    def test_mcp_stdio_newline_and_content_length_framing(self) -> None:
        # 1. Newline-delimited MCP stdio framing
        reqs = [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05"}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {"name": "tokflame_scan_workspace", "arguments": {"path": "demo"}},
            },
        ]
        raw_in = ("\n".join(json.dumps(r) for r in reqs) + "\n").encode("utf-8")
        out_buf = io.BytesIO()
        rc = serve_stdio(stdin=io.BytesIO(raw_in), stdout=out_buf)
        self.assertEqual(rc, 0)
        lines = [json.loads(line) for line in out_buf.getvalue().decode("utf-8").splitlines() if line.strip()]
        self.assertEqual(len(lines), 3)  # notification produced no response
        self.assertEqual(lines[0]["result"]["serverInfo"]["name"], "tokflame")
        self.assertEqual(len(lines[1]["result"]["tools"]), 4)
        tool_payload = json.loads(lines[2]["result"]["content"][0]["text"])
        self.assertGreater(tool_payload["summary"]["cold_start_tokens"], 5_000)

        # 2. Content-Length framing
        ping_bytes = json.dumps({"jsonrpc": "2.0", "id": 99, "method": "ping"}).encode("utf-8")
        cl_in = f"Content-Length: {len(ping_bytes)}\r\n\r\n".encode("ascii") + ping_bytes
        cl_out = io.BytesIO()
        serve_stdio(stdin=io.BytesIO(cl_in), stdout=cl_out)
        raw_resp = cl_out.getvalue().decode("utf-8")
        self.assertTrue(raw_resp.startswith("Content-Length:"))
        body_json = json.loads(raw_resp.split("\r\n\r\n", 1)[1])
        self.assertEqual(body_json["id"], 99)

    def test_global_flags_survive_subcommand_and_bare_path_after_flags(self) -> None:
        out = io.StringIO()
        with redirect_stdout(out):
            rc = main(["--model", "gemini-2.5-pro", "scan", "--demo", "--format", "json"])
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(out.getvalue())["model"]["name"], "gemini-2.5-pro")

        with tempfile.TemporaryDirectory() as tmp, redirect_stdout(io.StringIO()):
            self.assertEqual(main(["--no-color", tmp]), 0)

    def test_cli_trace_reports_malformed_jsonl_without_traceback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bad = Path(tmp) / "bad.jsonl"
            bad.write_text('{"type":"user","content":"hi"}\nnot json\n', encoding="utf-8")
            err = io.StringIO()
            with redirect_stderr(err):
                rc = main(["trace", str(bad)])
        self.assertEqual(rc, 2)
        self.assertIn("line 2", err.getvalue())

    def test_mcp_server_survives_malformed_messages(self) -> None:
        ping = json.dumps({"jsonrpc": "2.0", "id": 9, "method": "ping"}).encode()
        raw_in = b"\n".join(
            [
                b"\xff\xfe",  # invalid UTF-8
                json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": [1]}).encode(),
                json.dumps([{"jsonrpc": "2.0", "id": 2, "method": "ping"}]).encode(),  # batch
                ping,
            ]
        ) + b"\n"
        out_buf = io.BytesIO()
        self.assertEqual(serve_stdio(stdin=io.BytesIO(raw_in), stdout=out_buf), 0)
        resps = [json.loads(x) for x in out_buf.getvalue().decode("utf-8").splitlines()]
        self.assertEqual([r.get("error", {}).get("code") for r in resps], [-32700, -32602, -32600, None])
        self.assertEqual(resps[-1]["id"], 9)

        bad_cl = b"Content-Length: abc\r\n\r\n" + b"Content-Length: " + str(len(ping)).encode() + b"\r\n\r\n" + ping
        cl_out = io.BytesIO()
        serve_stdio(stdin=io.BytesIO(bad_cl), stdout=cl_out)
        self.assertIn(b'"id": 9', cl_out.getvalue())

    @staticmethod
    def _fake_process_table() -> list[ProcessInfo]:
        mib = 1024 * 1024
        rows = [ProcessInfo(1, 0, "explorer.exe", "explorer.exe", 10 * mib)]
        for host, size in ((100, 100), (200, 50)):
            rows += [
                ProcessInfo(host, 1, "claude.exe", "claude.exe", 300 * mib),
                ProcessInfo(host + 1, host, "cmd.exe", r"cmd.exe /d /c C:\s\stealth-mcp.cmd", mib),
                ProcessInfo(host + 2, host + 1, "node.exe", "node.exe playwright-mcp", size * mib),
                ProcessInfo(host + 3, host, "pwsh.exe", "pwsh.exe -NoProfile", 80 * mib),
            ]
        return rows

    def test_mcp_ps_json_groups_servers(self) -> None:
        out = io.StringIO()
        with patch("tokflame.cli.list_processes", return_value=self._fake_process_table()), redirect_stdout(out):
            rc = main(["mcp-ps", "--format", "json"])
        self.assertEqual(rc, 0)
        servers = json.loads(out.getvalue())["servers"]
        self.assertEqual(servers[0]["label"], "stealth-mcp")
        self.assertEqual(servers[0]["instances"], 2)

    def test_mcp_ps_reports_unreadable_process_list(self) -> None:
        err = io.StringIO()
        with patch("tokflame.cli.list_processes", side_effect=RuntimeError("boom")), redirect_stderr(err):
            rc = main(["mcp-ps"])
        self.assertEqual(rc, 2)
        self.assertIn("boom", err.getvalue())

    def test_mcp_ps_text_when_no_mcp_processes(self) -> None:
        out = io.StringIO()
        with patch("tokflame.cli.list_processes", return_value=[]), redirect_stdout(out):
            rc = main(["mcp-ps"])
        self.assertEqual(rc, 0)
        self.assertIn("No MCP server processes", out.getvalue())

    def test_badge_probe_mcp_is_passed_to_scan(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, patch("tokflame.cli.scan_workspace") as scan:
            scan.return_value = analyze_workspace_files(
                workspace_label="x",
                files_map={"AGENTS.md": "# a\n"},
                model=get_model_profile("claude-4-sonnet"),
            )
            self.assertEqual(main(["badge", tmp, "--probe-mcp", "--out", str(Path(tmp) / "b.svg")]), 0)
            self.assertTrue(scan.call_args.kwargs["probe_mcp"])

    def test_badge_svg_and_shields_json(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            svg_out = Path(tmp) / "b.svg"
            json_out = Path(tmp) / "b.json"
            self.assertEqual(main(["badge", "--demo", "--out", str(svg_out)]), 0)
            self.assertEqual(
                main(["--model", "gpt-5-codex", "badge", "--demo", "--label", "ctx",
                      "--format", "shields-json", "--out", str(json_out)]),
                0,
            )
            title = ET.parse(svg_out).getroot().find("{http://www.w3.org/2000/svg}title")
            assert title is not None and title.text is not None
            self.assertTrue(title.text.startswith("context: "))
            data = json.loads(json_out.read_text(encoding="utf-8"))
            self.assertEqual(data["label"], "ctx")
            self.assertIn(" tok · ", data["message"])

    def _run_trace_sessions(self, home: Path, cwd: Path, *argv: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with (
            patch.object(Path, "home", return_value=home),
            patch("tokflame.cli.os.getcwd", return_value=str(cwd)),
            redirect_stdout(out),
            redirect_stderr(err),
        ):
            rc = main(["trace", *argv])
        return rc, out.getvalue(), err.getvalue()

    def test_trace_latest_and_list_use_real_usage(self) -> None:
        from tokflame.sessions import claude_project_key

        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            project = home / "work" / "proj"
            sub = project / "src"
            sub.mkdir(parents=True)
            log_dir = home / ".claude" / "projects" / claude_project_key(str(project))
            log_dir.mkdir(parents=True)
            usage = {"input_tokens": 10, "cache_read_input_tokens": 900,
                     "cache_creation_input_tokens": 90, "output_tokens": 5}
            rec = {"type": "assistant", "timestamp": "2026-12-10T00:00:00Z",
                   "message": {"id": "m1", "model": "claude-x", "usage": usage}}
            (log_dir / "s1.jsonl").write_text(json.dumps(rec) + "\n" + json.dumps(rec) + "\n",
                                              encoding="utf-8")

            rc, out, err = self._run_trace_sessions(home, sub, "--latest", "--format", "json")
            self.assertEqual(rc, 0)
            self.assertIn("note: using sessions started in", err)
            data = json.loads(out)
            self.assertEqual((data["requests"], data["cache_hit_pct"]), (1, 90.0))
            self.assertEqual(data["pricing_profile"], "claude-4-sonnet")

            rc, out, _ = self._run_trace_sessions(home, project, "--list")
            self.assertEqual(rc, 0)
            self.assertIn("90.00%", out)

            # A log with no usage records falls back to the simulated cache analysis
            (log_dir / "s2.jsonl").write_text(
                json.dumps({"type": "user", "message": {"role": "user", "content": "hi"}}) + "\n",
                encoding="utf-8",
            )
            os.utime(log_dir / "s2.jsonl", (2_000_000_000, 2_000_000_000))
            rc, out, err = self._run_trace_sessions(home, project, "--latest", "--no-color")
            self.assertEqual(rc, 0)
            self.assertIn("simulated", err)
            self.assertIn("Prompt-Cache Autopsy", out)

    def test_trace_sessions_walk_stops_at_home_and_git_root(self) -> None:
        from tokflame.sessions import claude_project_key

        rec = {
            "type": "assistant",
            "timestamp": "2026-12-10T00:00:00Z",
            "message": {
                "id": "m1",
                "model": "claude-opus-5-5",
                "usage": {"input_tokens": 100, "output_tokens": 10},
            },
        }
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            # (a) Session in home itself must not match from home/new-app.
            home_logs = home / ".claude" / "projects" / claude_project_key(str(home))
            home_logs.mkdir(parents=True)
            (home_logs / "s_home.jsonl").write_text(json.dumps(rec) + "\n", encoding="utf-8")
            new_app = home / "new-app"
            new_app.mkdir()

            rc, _, _ = self._run_trace_sessions(home, new_app, "--latest")
            self.assertEqual(rc, 2)

            # (b) Session in home/work must not match from home/work/repo/src across .git.
            work = home / "work"
            repo = work / "repo"
            src = repo / "src"
            src.mkdir(parents=True)
            (repo / ".git").mkdir()
            work_logs = home / ".claude" / "projects" / claude_project_key(str(work))
            work_logs.mkdir(parents=True)
            (work_logs / "s_work.jsonl").write_text(json.dumps(rec) + "\n", encoding="utf-8")

            rc, _, _ = self._run_trace_sessions(home, src, "--latest")
            self.assertEqual(rc, 2)

    def test_trace_latest_prices_known_and_unknown_models(self) -> None:
        from tokflame.sessions import claude_project_key

        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            project = home / "work" / "proj"
            project.mkdir(parents=True)
            log_dir = home / ".claude" / "projects" / claude_project_key(str(project))
            log_dir.mkdir(parents=True)
            usage = {
                "input_tokens": 100,
                "cache_read_input_tokens": 900,
                "cache_creation_input_tokens": 0,
                "output_tokens": 50,
            }

            known_rec = {
                "type": "assistant",
                "timestamp": "2026-12-10T01:00:00Z",
                "message": {"id": "m1", "model": "claude-opus-5-5", "usage": usage},
            }
            known_log = log_dir / "known.jsonl"
            known_log.write_text(json.dumps(known_rec) + "\n", encoding="utf-8")

            rc, out, err = self._run_trace_sessions(home, project, "--latest", "--format", "json")
            self.assertEqual(rc, 0)
            data = json.loads(out)
            self.assertEqual(data["pricing_profile"], "claude-opus-5-5")
            self.assertIsNone(data["pricing_warning"])
            self.assertEqual(err, "")

            unknown_rec = {
                "type": "assistant",
                "timestamp": "2026-12-10T02:00:00Z",
                "message": {"id": "m2", "model": "mystery-model", "usage": usage},
            }
            unknown_a = log_dir / "unknown_a.jsonl"
            unknown_b = log_dir / "unknown_b.jsonl"
            unknown_a.write_text(json.dumps(unknown_rec) + "\n", encoding="utf-8")
            unknown_b.write_text(json.dumps(unknown_rec) + "\n", encoding="utf-8")
            os.utime(known_log, (1_700_000_100, 1_700_000_100))
            os.utime(unknown_a, (1_700_000_200, 1_700_000_200))
            os.utime(unknown_b, (1_700_000_300, 1_700_000_300))

            rc, out, err = self._run_trace_sessions(home, project, "--latest", "--format", "json")
            self.assertEqual(rc, 0)
            data = json.loads(out)
            self.assertEqual(data["pricing_profile"], "claude-4-sonnet")
            self.assertIsNotNone(data["pricing_warning"])
            self.assertIn("mystery-model", data["pricing_warning"])
            self.assertIn(data["pricing_warning"], err)

            # Distinct warnings printed once for --list; each session JSON gets pricing_warning.
            rc, out, err = self._run_trace_sessions(home, project, "--list", "--format", "json")
            self.assertEqual(rc, 0)
            sessions = json.loads(out)["sessions"]
            self.assertEqual(len(sessions), 3)
            self.assertEqual(err.count("mystery-model"), 1)
            self.assertIsNotNone(sessions[0]["pricing_warning"])
            self.assertIsNotNone(sessions[1]["pricing_warning"])
            self.assertIsNone(sessions[2]["pricing_warning"])

            # Explicit --model overrides without warning.
            rc, out, err = self._run_trace_sessions(
                home, project, "--latest", "--model", "claude-sonnet-5", "--format", "json"
            )
            self.assertEqual(rc, 0)
            data = json.loads(out)
            self.assertEqual(data["pricing_profile"], "claude-sonnet-5")
            self.assertIsNone(data["pricing_warning"])
            self.assertEqual(err, "")

    def test_trace_latest_without_logs_explains_where_it_looked(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            rc, _, err = self._run_trace_sessions(Path(tmp), Path(tmp), "--latest")
        self.assertEqual(rc, 2)
        self.assertIn("Searched:", err)
        self.assertIn(".codex", err)

    def test_probe_json_against_own_server_and_usage_error(self) -> None:
        out = io.StringIO()
        with redirect_stdout(out):
            rc = main(["probe", "--format", "json", "--", sys.executable, "-m", "tokflame", "mcp"])
        self.assertEqual(rc, 0)
        data = json.loads(out.getvalue())
        self.assertEqual((data["ok"], data["tool_count"]), (True, len(MCP_TOOLS)))
        with redirect_stderr(io.StringIO()):
            self.assertEqual(main(["probe"]), 2)

    def test_badge_missing_path_exits_2(self) -> None:
        with redirect_stderr(io.StringIO()):
            self.assertEqual(main(["badge", "does-not-exist-xyz"]), 2)

    def test_cli_model_accepts_aliases_and_rejects_unknown(self) -> None:
        parser = _build_parser()
        self.assertEqual(parser.parse_args(["scan", "--model", "claude"]).model, "claude-4-sonnet")
        self.assertEqual(parser.parse_args(["scan", "--model", "GPT-5"]).model, "gpt-5-codex")
        self.assertEqual(
            parser.parse_args(["--model", "gemini", "scan", "--demo"]).model,
            "gemini-2.5-pro",
        )

        out = io.StringIO()
        with redirect_stdout(out):
            rc = main(["scan", "--demo", "--model", "claude", "--format", "json"])
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(out.getvalue())["model"]["name"], "claude-4-sonnet")

        out_gpt = io.StringIO()
        with redirect_stdout(out_gpt):
            rc_gpt = main(["scan", "--demo", "--model", "GPT-5", "--format", "json"])
        self.assertEqual(rc_gpt, 0)
        self.assertEqual(json.loads(out_gpt.getvalue())["model"]["name"], "gpt-5-codex")

        err = io.StringIO()
        with redirect_stderr(err), self.assertRaises(SystemExit) as cm:
            main(["scan", "--model", "nonsense"])
        self.assertEqual(cm.exception.code, 2)
        self.assertIn("aliases:", err.getvalue())

        help_text = parser.format_help()
        self.assertIn("claude-4-sonnet", help_text)
        self.assertIn("gpt-5-codex", help_text)

    def test_snapshot_out_dir_outside_workspace_does_not_crash(self) -> None:
        fake_result = ProbeResult(
            name="srv",
            command=["fake-mcp"],
            ok=True,
            tool_count=1,
            schema_tokens=42,
            raw_tools=[{"name": "ping", "description": "Ping."}],
        )
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "ws"
            root.mkdir()
            (root / ".mcp.json").write_text(
                json.dumps({"mcpServers": {"srv": {"command": "fake-mcp"}}}),
                encoding="utf-8",
            )
            ext_abs = Path(tmp) / "outside_abs"
            out_abs, err_abs = io.StringIO(), io.StringIO()
            with (
                patch("tokflame.cli.probe_server", return_value=fake_result),
                redirect_stdout(out_abs),
                redirect_stderr(err_abs),
            ):
                rc_abs = main(["snapshot", str(root), "--out-dir", str(ext_abs)])
            self.assertEqual(rc_abs, 0)
            written_abs = ext_abs / "srv.tools.json"
            self.assertTrue(written_abs.is_file())
            self.assertEqual(json.loads(written_abs.read_text(encoding="utf-8"))["server"], "srv")
            self.assertIn(str(written_abs), out_abs.getvalue())

            out_rel, err_rel = io.StringIO(), io.StringIO()
            with (
                patch("tokflame.cli.probe_server", return_value=fake_result),
                redirect_stdout(out_rel),
                redirect_stderr(err_rel),
            ):
                rc_rel = main(["snapshot", str(root), "--out-dir", "../outside_rel"])
            self.assertEqual(rc_rel, 0)
            written_rel = Path(tmp) / "outside_rel" / "srv.tools.json"
            self.assertTrue(written_rel.is_file())
            self.assertIn("wrote ", out_rel.getvalue())


if __name__ == "__main__":
    unittest.main()
