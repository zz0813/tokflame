"""tools/call dispatch of tokflame's own MCP server, and its stdio edge cases."""

from __future__ import annotations

import io
import json
import tempfile
import unittest
from pathlib import Path
from typing import Any

from tokflame.fixtures import build_demo_trace_lines
from tokflame.mcp_server import handle_rpc_message, serve_stdio


def _call(name: str, arguments: Any) -> dict[str, Any]:
    resp = handle_rpc_message(
        {"jsonrpc": "2.0", "id": 7, "method": "tools/call", "params": {"name": name, "arguments": arguments}}
    )
    assert resp is not None
    return resp["result"]


def _payload(result: dict[str, Any]) -> dict[str, Any]:
    assert result["isError"] is False, result
    return json.loads(result["content"][0]["text"])


class ToolCallTests(unittest.TestCase):
    def test_scan_demo_is_compact(self) -> None:
        data = _payload(_call("tokflame_scan_workspace", {"path": "demo"}))
        self.assertNotIn("tree", data)
        self.assertGreater(data["summary"]["cold_start_tokens"], 0)

    def test_scan_real_folder(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "AGENTS.md").write_text("# Rules\n\nRun the tests before you push.\n", encoding="utf-8")
            data = _payload(_call("tokflame_scan_workspace", {"path": tmp, "model": "claude-4-sonnet"}))
        self.assertNotIn("tree", data)
        self.assertGreater(data["summary"]["cold_start_tokens"], 0)

    def test_trace_demo_and_file(self) -> None:
        demo = _payload(_call("tokflame_analyze_trace", {}))
        self.assertNotIn("tree", demo)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp, "s.jsonl")
            path.write_text("\n".join(build_demo_trace_lines()) + "\n", encoding="utf-8")
            from_file = _payload(_call("tokflame_analyze_trace", {"trace_path": str(path)}))
        self.assertEqual(demo.keys(), from_file.keys())

    def test_diff_snapshots(self) -> None:
        scan = _payload(_call("tokflame_scan_workspace", {"path": "demo"}))
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp, "base.json")
            base.write_text(json.dumps(scan), encoding="utf-8")
            data = _payload(_call("tokflame_diff_snapshots", {"base_json": str(base), "head_json": str(base)}))
        self.assertIsInstance(data, dict)

    def test_export_flamegraph_svg_and_html(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            svg = _payload(_call("tokflame_export_flamegraph", {"path": "demo", "output_path": f"{tmp}/out/f.svg"}))
            self.assertTrue(Path(svg["written"]).read_text(encoding="utf-8").startswith("<svg"))
            Path(tmp, "AGENTS.md").write_text("# Rules\n", encoding="utf-8")
            html = _payload(_call("tokflame_export_flamegraph", {"path": tmp, "output_path": f"{tmp}/f.html"}))
            self.assertIn("<html", Path(html["written"]).read_text(encoding="utf-8").lower())
            self.assertGreater(html["bytes"], 0)

    def test_errors_come_back_as_tool_errors(self) -> None:
        unknown = _call("no_such_tool", {})
        self.assertTrue(unknown["isError"])
        self.assertIn("Unknown MCP tool", unknown["content"][0]["text"])
        missing_arg = _call("tokflame_diff_snapshots", {})
        self.assertTrue(missing_arg["isError"])

    def test_non_object_arguments_are_ignored(self) -> None:
        data = _payload(_call("tokflame_analyze_trace", ["not", "an", "object"]))
        self.assertIn("summary", data)

    def test_unknown_method(self) -> None:
        resp = handle_rpc_message({"jsonrpc": "2.0", "id": 3, "method": "nope"})
        assert resp is not None
        self.assertEqual(resp["error"]["code"], -32601)


class StdioEdgeTests(unittest.TestCase):
    def _run(self, raw: bytes) -> list[dict[str, Any]]:
        out = io.BytesIO()
        self.assertEqual(serve_stdio(stdin=io.BytesIO(raw), stdout=out), 0)
        return [json.loads(line) for line in out.getvalue().splitlines() if line.strip()]

    def test_batch_gets_one_error_per_id(self) -> None:
        batch = json.dumps([{"jsonrpc": "2.0", "id": 1, "method": "ping"}, {"jsonrpc": "2.0", "method": "x"}])
        (only,) = self._run(batch.encode() + b"\n")
        self.assertEqual((only["id"], only["error"]["code"]), (1, -32600))

    def test_non_object_request_is_invalid(self) -> None:
        (resp,) = self._run(b"42\n\n")
        self.assertEqual(resp["error"]["code"], -32600)
