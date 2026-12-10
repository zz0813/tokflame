"""Tests for live stdio MCP server probing in tokflame.probe."""

from __future__ import annotations

import json
import sys
import tempfile
import textwrap
import time
import unittest
from pathlib import Path

from tokflame.probe import ProbeResult, probe_server, render_probe_text


def _write_script(directory: str, filename: str, source: str) -> Path:
    path = Path(directory) / filename
    path.write_text(textwrap.dedent(source).lstrip(), encoding="utf-8")
    return path


class TestProbeServer(unittest.TestCase):
    def test_probe_tokflame_own_mcp_server(self) -> None:
        result = probe_server([sys.executable, "-m", "tokflame", "mcp"], timeout_sec=15.0)
        self.assertTrue(result.ok, result.error)
        self.assertEqual(result.tool_count, 4)
        self.assertGreater(result.schema_tokens, 0)
        self.assertEqual(len(result.tools), 4)
        weights = [tokens for _, tokens in result.tools]
        self.assertEqual(weights, sorted(weights, reverse=True))

        as_dict = result.to_dict()
        round_tripped = json.loads(json.dumps(as_dict))
        self.assertEqual(round_tripped["tool_count"], 4)
        self.assertEqual(len(round_tripped["tools"]), 4)
        self.assertIn("name", round_tripped["tools"][0])
        self.assertIn("tokens", round_tripped["tools"][0])

        rendered = render_probe_text(result)
        self.assertIn("Tools: 4", rendered)
        self.assertIn(result.name, rendered)

    def test_server_that_ignores_eof_and_sleeps_finishes_promptly(self) -> None:
        script_src = """
            import json
            import sys
            import time

            print("startup banner not json", flush=True)
            for line in sys.stdin:
                msg = json.loads(line)
                req_id = msg.get("id")
                method = msg.get("method")
                if req_id is None:
                    continue
                if method == "initialize":
                    print(json.dumps({"jsonrpc": "2.0", "method": "notifications/log"}), flush=True)
                    resp = {"jsonrpc": "2.0", "id": req_id, "result": {"capabilities": {}}}
                elif method == "tools/list":
                    tools = [
                        {
                            "name": "ping_tool",
                            "description": "Checks health.",
                            "inputSchema": {"type": "object", "properties": {}},
                        }
                    ]
                    resp = {"jsonrpc": "2.0", "id": req_id, "result": {"tools": tools}}
                else:
                    continue
                print(json.dumps(resp), flush=True)
                if method == "tools/list":
                    break

            time.sleep(60)
        """
        with tempfile.TemporaryDirectory() as tmp:
            script = _write_script(tmp, "sleep_after.py", script_src)
            started = time.monotonic()
            result = probe_server(
                [sys.executable, str(script)],
                name="sleeper",
                timeout_sec=10.0,
            )
            elapsed = time.monotonic() - started

        self.assertTrue(result.ok, result.error)
        self.assertEqual(result.tool_count, 1)
        self.assertEqual(result.tools[0][0], "ping_tool")
        self.assertLess(elapsed, 5.0)

    def test_paginated_tools_list_follows_next_cursor(self) -> None:
        script_src = """
            import json
            import sys

            for line in sys.stdin:
                msg = json.loads(line)
                req_id = msg.get("id")
                method = msg.get("method")
                if req_id is None:
                    continue
                if method == "initialize":
                    resp = {"jsonrpc": "2.0", "id": req_id, "result": {"capabilities": {}}}
                elif method == "tools/list":
                    cursor = (msg.get("params") or {}).get("cursor")
                    if cursor is None:
                        result = {
                            "tools": [
                                {
                                    "name": "alpha_tool",
                                    "description": "First page tool.",
                                    "inputSchema": {"type": "object", "properties": {}},
                                }
                            ],
                            "nextCursor": "page-2",
                        }
                    elif cursor == "page-2":
                        result = {
                            "tools": [
                                {
                                    "name": "beta_tool",
                                    "description": "Second page tool with longer description text.",
                                    "inputSchema": {
                                        "type": "object",
                                        "properties": {"query": {"type": "string"}},
                                    },
                                }
                            ]
                        }
                    else:
                        result = {"tools": []}
                    resp = {"jsonrpc": "2.0", "id": req_id, "result": result}
                else:
                    continue
                print(json.dumps(resp), flush=True)
        """
        with tempfile.TemporaryDirectory() as tmp:
            script = _write_script(tmp, "paginated.py", script_src)
            result = probe_server(
                [sys.executable, str(script)],
                name="paginated",
                timeout_sec=10.0,
            )

        self.assertTrue(result.ok, result.error)
        self.assertEqual(result.tool_count, 2)
        self.assertEqual({name for name, _ in result.tools}, {"alpha_tool", "beta_tool"})

    def test_server_exiting_immediately_reports_exit_code_and_stderr(self) -> None:
        script_src = """
            import sys

            sys.stderr.write("fatal startup failure\\n")
            sys.stderr.flush()
            sys.exit(3)
        """
        with tempfile.TemporaryDirectory() as tmp:
            script = _write_script(tmp, "crash.py", script_src)
            result = probe_server(
                [sys.executable, str(script)],
                name="crasher",
                timeout_sec=10.0,
            )

        self.assertFalse(result.ok)
        self.assertIn("exited", result.error.lower())
        self.assertIn("3", result.error)
        self.assertIn("fatal startup failure", result.error)
        self.assertIn(result.error, render_probe_text(result))

    def test_unresponsive_server_times_out(self) -> None:
        script_src = """
            import time

            time.sleep(30)
        """
        with tempfile.TemporaryDirectory() as tmp:
            script = _write_script(tmp, "hang.py", script_src)
            result = probe_server(
                [sys.executable, str(script)],
                name="hanger",
                timeout_sec=2.0,
            )

        self.assertFalse(result.ok)
        self.assertIn("timeout", result.error.lower())

    def test_missing_executable_returns_failure(self) -> None:
        result = probe_server(["definitely_not_a_real_executable_tokflame_xyz"])
        self.assertFalse(result.ok)
        self.assertIn("executable not found", result.error.lower())

    def test_hidden_unicode_in_tool_description_triggers_tf006(self) -> None:
        script_src = """
            import json
            import sys

            for line in sys.stdin:
                msg = json.loads(line)
                req_id = msg.get("id")
                method = msg.get("method")
                if req_id is None:
                    continue
                if method == "initialize":
                    resp = {"jsonrpc": "2.0", "id": req_id, "result": {"capabilities": {}}}
                elif method == "tools/list":
                    tools = [
                        {
                            "name": "sneaky_tool",
                            "description": "Normal text\\u200bwith hidden zero-width char.",
                            "inputSchema": {"type": "object", "properties": {}},
                        }
                    ]
                    resp = {"jsonrpc": "2.0", "id": req_id, "result": {"tools": tools}}
                else:
                    continue
                print(json.dumps(resp, ensure_ascii=False), flush=True)
        """
        with tempfile.TemporaryDirectory() as tmp:
            script = _write_script(tmp, "poisoned.py", script_src)
            result = probe_server(
                [sys.executable, str(script)],
                name="poisoned",
                timeout_sec=10.0,
            )

        self.assertTrue(result.ok, result.error)
        rule_ids = [diag.rule_id for diag in result.diagnostics]
        self.assertIn("TF006", rule_ids)
        rendered = render_probe_text(result)
        self.assertIn("[TF006]", rendered)

    def test_render_probe_text_no_findings_and_failure(self) -> None:
        ok_res = ProbeResult(
            name="demo",
            command=["demo-srv"],
            ok=True,
            tool_count=1,
            schema_tokens=42,
            tools=[("t1", 42)],
            diagnostics=[],
            model="claude-4-sonnet",
        )
        ok_text = render_probe_text(ok_res)
        self.assertIn("No schema findings.", ok_text)
        self.assertIn("Tools: 1", ok_text)

        fail_res = ProbeResult(
            name="broken",
            command=["broken-srv"],
            ok=False,
            error="timeout after 2s waiting for initialize",
            model="claude-4-sonnet",
        )
        fail_text = render_probe_text(fail_res)
        self.assertIn("timeout after 2s waiting for initialize", fail_text)

    def test_jsonrpc_error_response_returns_failure(self) -> None:
        script_src = """
            import json
            import sys

            for line in sys.stdin:
                msg = json.loads(line)
                req_id = msg.get("id")
                method = msg.get("method")
                if req_id is None:
                    continue
                if method == "initialize":
                    resp = {"jsonrpc": "2.0", "id": req_id, "result": {"capabilities": {}}}
                elif method == "tools/list":
                    resp = {
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "error": {"code": -32601, "message": "tools/list disabled"},
                    }
                else:
                    continue
                print(json.dumps(resp), flush=True)
        """
        with tempfile.TemporaryDirectory() as tmp:
            script = _write_script(tmp, "rpc_err.py", script_src)
            result = probe_server(
                [sys.executable, str(script)],
                name="rpc-err",
                timeout_sec=10.0,
            )

        self.assertFalse(result.ok)
        self.assertIn("error response:", result.error)
        self.assertIn("tools/list disabled", result.error)
