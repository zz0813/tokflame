"""Zero-dependency JSON-RPC 2.0 stdio MCP server for tokflame.

Exposes compact self-profiling tools (<450 schema tokens total) so coding agents
(Codex, Claude Code, Cursor, Gemini CLI, OpenCode) can audit their own context bloat.
Supports both newline-delimited JSON-RPC (MCP stdio spec) and Content-Length framing.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any, BinaryIO

from tokflame import __version__
from tokflame.cache_sim import analyze_trace_file, analyze_trace_lines
from tokflame.diffing import diff_snapshot_files
from tokflame.fixtures import build_demo_trace_lines, build_demo_workspace_files
from tokflame.render import render_flamegraph_svg, render_interactive_html
from tokflame.scanner import analyze_workspace_files, scan_workspace
from tokflame.tokenizer import DEFAULT_MODEL, get_model_profile

MCP_PROTOCOL_VERSION = "2024-11-05"

MCP_TOOLS: list[dict[str, Any]] = [
    {
        "name": "tokflame_scan_workspace",
        "description": "Profile cold-start context tokens, MCP schema bloat, and TF001-TF006 diagnostics for a workspace path (or 'demo').",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "description": "Workspace directory path, or 'demo' for offline built-in fixture.",
                    "default": ".",
                },
                "model": {
                    "type": "string",
                    "description": "Model profile: claude-4-sonnet, gpt-5-codex, or gemini-2.5-pro.",
                    "default": DEFAULT_MODEL,
                },
            },
        },
    },
    {
        "name": "tokflame_analyze_trace",
        "description": "Simulate turn-by-turn prefix KV-cache hit rate and pinpoint prompt-cache busts on a JSONL transcript (or 'demo').",
        "inputSchema": {
            "type": "object",
            "required": ["trace_path"],
            "properties": {
                "trace_path": {
                    "type": "string",
                    "description": "Path to JSONL session transcript, or 'demo'.",
                },
                "model": {
                    "type": "string",
                    "default": DEFAULT_MODEL,
                },
            },
        },
    },
    {
        "name": "tokflame_diff_snapshots",
        "description": "Compare two saved tokflame JSON scan snapshots and report token regressions.",
        "inputSchema": {
            "type": "object",
            "required": ["base_json", "head_json"],
            "properties": {
                "base_json": {"type": "string"},
                "head_json": {"type": "string"},
            },
        },
    },
    {
        "name": "tokflame_export_flamegraph",
        "description": "Export a standalone interactive HTML or vector SVG context flamegraph for a workspace (or 'demo').",
        "inputSchema": {
            "type": "object",
            "required": ["output_path"],
            "properties": {
                "path": {"type": "string", "default": "."},
                "output_path": {
                    "type": "string",
                    "description": "Destination .html or .svg file path.",
                },
                "model": {"type": "string", "default": DEFAULT_MODEL},
            },
        },
    },
]


def handle_rpc_message(request: dict[str, Any]) -> dict[str, Any] | None:
    """Process a single JSON-RPC 2.0 request or notification and return response dict (or None)."""
    method = request.get("method")
    req_id = request.get("id")
    params = request.get("params") or {}

    # Notifications have no `id` and expect no response frame
    if req_id is None:
        return None

    if not isinstance(params, dict):
        return _error_response(req_id, -32602, "Invalid params: expected an object")

    if method == "initialize":
        client_proto = str(params.get("protocolVersion") or MCP_PROTOCOL_VERSION)
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": client_proto,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "tokflame", "version": __version__},
            },
        }

    if method == "ping":
        return {"jsonrpc": "2.0", "id": req_id, "result": {}}

    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": MCP_TOOLS}}

    if method == "tools/call":
        tool_name = str(params.get("name", ""))
        args = params.get("arguments") or {}
        if not isinstance(args, dict):
            args = {}
        try:
            payload = _dispatch_tool_call(tool_name, args)
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [
                        {
                            "type": "text",
                            "text": json.dumps(payload, indent=2, ensure_ascii=False),
                        }
                    ],
                    "isError": False,
                },
            }
        except Exception as exc:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": f"tokflame error: {exc}"}],
                    "isError": True,
                },
            }

    return _error_response(req_id, -32601, f"Method not found: {method}")


def _error_response(req_id: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}


def _dispatch_tool_call(tool_name: str, args: dict[str, Any]) -> dict[str, Any]:
    model_name = str(args.get("model") or DEFAULT_MODEL)

    if tool_name == "tokflame_scan_workspace":
        target = str(args.get("path") or ".")
        if target.lower() in {"demo", "--demo"}:
            report = analyze_workspace_files(
                workspace_label="demo-monorepo",
                files_map=build_demo_workspace_files(),
                model=get_model_profile(model_name),
            )
        else:
            report = scan_workspace(target, model_name=model_name)
        data = report.to_dict()
        # Keep MCP response compact so tokflame never bloats the caller's context
        data.pop("tree", None)
        return data

    if tool_name == "tokflame_analyze_trace":
        trace_target = str(args.get("trace_path") or "demo")
        if trace_target.lower() in {"demo", "--demo"}:
            t_rep = analyze_trace_lines(
                build_demo_trace_lines(),
                source_label="demo-session.jsonl",
                model=get_model_profile(model_name),
            )
        else:
            t_rep = analyze_trace_file(trace_target, model_name=model_name)
        data = t_rep.to_dict()
        data.pop("tree", None)
        return data

    if tool_name == "tokflame_diff_snapshots":
        diff_rep = diff_snapshot_files(str(args["base_json"]), str(args["head_json"]))
        return diff_rep.to_dict()

    if tool_name == "tokflame_export_flamegraph":
        target = str(args.get("path") or ".")
        out_path = Path(str(args["output_path"]))
        if target.lower() in {"demo", "--demo"}:
            scan_rep = analyze_workspace_files(
                workspace_label="demo-monorepo",
                files_map=build_demo_workspace_files(),
                model=get_model_profile(model_name),
            )
        else:
            scan_rep = scan_workspace(target, model_name=model_name)

        out_path.parent.mkdir(parents=True, exist_ok=True)
        if out_path.suffix.lower() == ".svg":
            rendered = render_flamegraph_svg(scan_rep)
        else:
            rendered = render_interactive_html(scan=scan_rep)
        out_path.write_text(rendered, encoding="utf-8")
        return {
            "written": str(out_path),
            "bytes": len(rendered.encode("utf-8")),
            "cold_start_tokens": scan_rep.cold_start_tokens,
            "grade": scan_rep.grade,
        }

    raise ValueError(f"Unknown MCP tool '{tool_name}'")


def serve_stdio(
    stdin: BinaryIO | None = None,
    stdout: BinaryIO | None = None,
) -> int:
    """Run blocking stdio JSON-RPC 2.0 server loop."""
    in_stream = stdin or sys.stdin.buffer
    out_stream = stdout or sys.stdout.buffer

    while True:
        first_line = in_stream.readline()
        if not first_line:
            break
        stripped = first_line.strip()
        if not stripped:
            continue

        use_content_length = False
        if stripped.lower().startswith(b"content-length:"):
            use_content_length = True
            try:
                length = int(stripped.split(b":", 1)[1].strip())
            except ValueError:
                length = -1
            # Consume remaining headers up to blank line
            while True:
                hdr = in_stream.readline()
                if not hdr or not hdr.strip():
                    break
            if length < 0:
                # Unknown body length: cannot resync this frame, so report and move on
                _write_frame(out_stream, _error_response(None, -32700, "Parse error: bad Content-Length"), content_length=True)
                continue
            body_bytes = in_stream.read(length)
        else:
            body_bytes = stripped

        try:
            req = json.loads(body_bytes.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            _write_frame(out_stream, _error_response(None, -32700, "Parse error"), content_length=use_content_length)
            continue

        # Never let one bad message kill the server loop
        try:
            if isinstance(req, dict):
                resp = handle_rpc_message(req)
            elif isinstance(req, list) and req:
                # JSON-RPC 2.0 batch: tokflame does not support batches, answer each id with -32600
                ids = [r.get("id") for r in req if isinstance(r, dict) and r.get("id") is not None]
                for rid in ids:
                    _write_frame(out_stream, _error_response(rid, -32600, "Batch requests are not supported"), content_length=use_content_length)
                resp = None
            else:
                resp = _error_response(None, -32600, "Invalid Request")
        except Exception as exc:
            req_id = req.get("id") if isinstance(req, dict) else None
            resp = _error_response(req_id, -32603, f"Internal error: {exc}")
        if resp is not None:
            _write_frame(out_stream, resp, content_length=use_content_length)

    return 0


def _write_frame(out_stream: BinaryIO, payload: dict[str, Any], *, content_length: bool) -> None:
    encoded = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    if content_length:
        header = f"Content-Length: {len(encoded)}\r\n\r\n".encode("ascii")
        out_stream.write(header + encoded)
    else:
        out_stream.write(encoded + b"\n")
    out_stream.flush()
