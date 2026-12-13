"""MCP servers whose tool schemas were never measured, the snapshot command, and probing."""

from __future__ import annotations

import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from tokflame.cli import main
from tokflame.models import Severity
from tokflame.render import render_scan_markdown, render_scan_text
from tokflame.scanner import analyze_workspace_files, scan_workspace
from tokflame.tokenizer import get_model_profile

MODEL = get_model_profile("claude-4-sonnet")
_OWN_SERVER = {"command": sys.executable, "args": ["-m", "tokflame", "mcp"]}


def _scan(files: dict[str, str]):  # type: ignore[no-untyped-def]
    return analyze_workspace_files(workspace_label="w", files_map=files, model=MODEL)


class UnmeasuredServerTests(unittest.TestCase):
    def test_config_only_server_is_flagged_not_counted(self) -> None:
        cfg = json.dumps({"mcpServers": {"github": {"command": "gh-mcp", "args": ["stdio"]}}})
        report = _scan({".mcp.json": cfg})
        self.assertEqual(report.unmeasured_mcp_servers, [".mcp.json::github"])
        self.assertEqual(report.cold_start_tokens, 0)
        tf008 = [d for d in report.diagnostics if d.rule_id == "TF008"]
        self.assertEqual(len(tf008), 1)
        self.assertEqual(tf008[0].severity, Severity.INFO)
        self.assertIn("tokflame snapshot", tf008[0].remediation)
        # Not measuring is a gap in the report, not a defect in the workspace.
        clean = _scan({"AGENTS.md": "# R\n\n- Run tests.\n"})
        self.assertEqual(report.score, 100)
        self.assertEqual(clean.score, 100)
        self.assertEqual(report.to_dict()["summary"]["unmeasured_mcp_servers"], [".mcp.json::github"])

    def test_text_and_markdown_say_the_cold_start_is_a_lower_bound(self) -> None:
        cfg = json.dumps({"mcpServers": {"a": {"command": "x"}, "b": {"url": "https://example.invalid/mcp"}}})
        report = _scan({".mcp.json": cfg})
        text = render_scan_text(report, color=False)
        self.assertIn("Not Measured", text)
        self.assertIn("2 MCP servers", text)
        self.assertIn("lower bound", render_scan_markdown(report))

    def test_remote_server_remediation_does_not_suggest_spawning(self) -> None:
        cfg = json.dumps({"mcpServers": {"r": {"type": "http", "url": "https://example.invalid/mcp"}}})
        tf008 = [d for d in _scan({".mcp.json": cfg}).diagnostics if d.rule_id == "TF008"]
        self.assertIn(".tokflame/mcp/r.tools.json", tf008[0].remediation)
        self.assertIn("Remote", tf008[0].message)

    def test_lazy_server_without_schema_is_not_flagged(self) -> None:
        cfg = json.dumps({"mcpServers": {"g": {"command": "x", "lazy": True}}})
        self.assertEqual(_scan({".mcp.json": cfg}).unmeasured_mcp_servers, [])


class SnapshotCommandTests(unittest.TestCase):
    def test_snapshot_writes_tool_lists_that_scan_then_uses(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".mcp.json").write_text(
                json.dumps({"mcpServers": {"own": _OWN_SERVER, "remote": {"url": "https://example.invalid/m"}}}),
                encoding="utf-8",
            )
            before = scan_workspace(root)
            self.assertEqual(len(before.unmeasured_mcp_servers), 2)

            out, err = io.StringIO(), io.StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                code = main(["snapshot", str(root), "--timeout", "20"])
            self.assertEqual(code, 0, err.getvalue())
            snap_path = root / ".tokflame" / "mcp" / "own.tools.json"
            snap = json.loads(snap_path.read_text(encoding="utf-8"))
            self.assertEqual(snap["server"], "own")
            self.assertEqual(len(snap["tools"]), 4)
            self.assertNotIn("command", snap)  # args can carry secrets; never written
            self.assertIn("remote", out.getvalue() + err.getvalue())

            after = scan_workspace(root)
            self.assertEqual(after.unmeasured_mcp_servers, [".mcp.json::remote"])
            self.assertGreater(after.cold_start_tokens, before.cold_start_tokens + 200)

    def test_snapshot_only_named_servers_and_failure_exit_code(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".mcp.json").write_text(
                json.dumps(
                    {"mcpServers": {"own": _OWN_SERVER, "broken": {"command": "tokflame-no-such-binary-xyz"}}}
                ),
                encoding="utf-8",
            )
            with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                self.assertEqual(main(["snapshot", str(root), "--server", "own"]), 0)
                self.assertFalse((root / ".tokflame/mcp/broken.tools.json").exists())
                self.assertEqual(main(["snapshot", str(root), "--server", "broken"]), 1)
                self.assertEqual(main(["snapshot", str(root), "--server", "nope"]), 2)

    def test_scan_probe_mcp_uses_server_env(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            script = root / "srv.py"
            script.write_text(
                "import json, os, sys\n"
                "for line in sys.stdin:\n"
                "    m = json.loads(line)\n"
                "    if m.get('id') is None: continue\n"
                "    if m['method'] == 'initialize':\n"
                "        r = {'capabilities': {}}\n"
                "    else:\n"
                "        r = {'tools': [{'name': os.environ['TOOL_NAME'], 'description': 'd'}]}\n"
                "    print(json.dumps({'jsonrpc': '2.0', 'id': m['id'], 'result': r}), flush=True)\n",
                encoding="utf-8",
            )
            cfg = {"mcpServers": {"e": {"command": sys.executable, "args": [str(script)], "env": {"TOOL_NAME": "from_env"}}}}
            (root / ".mcp.json").write_text(json.dumps(cfg), encoding="utf-8")
            report = scan_workspace(root, probe_mcp=True, probe_timeout_sec=20)
        tools = [t.name for s in report.root.children for n in s.children for t in n.children]
        self.assertEqual(tools, ["from_env"])
        self.assertEqual(report.unmeasured_mcp_servers, [])


class ActionInputTests(unittest.TestCase):
    def test_action_exposes_opt_in_probe(self) -> None:
        action = (Path(__file__).resolve().parent.parent / "action.yml").read_text(encoding="utf-8")
        self.assertIn("probe-mcp:", action)
        self.assertIn('default: "false"', action)
        self.assertEqual(action.count("TF_PROBE_MCP: ${{ inputs.probe-mcp }}"), 3)
        self.assertEqual(action.count('"$TF_PATH" $TF_PROBE_FLAG'), 3)


if __name__ == "__main__":
    unittest.main()
