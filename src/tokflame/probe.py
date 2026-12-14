"""Live stdio MCP server prober for measuring eager `tools/list` schema tokens."""

from __future__ import annotations

import contextlib
import json
import os
import queue
import shutil
import signal
import subprocess
import threading
import time
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import IO, Any

from tokflame import __version__
from tokflame.models import Diagnostic
from tokflame.procs import server_label
from tokflame.scanner import analyze_workspace_files
from tokflame.tokenizer import DEFAULT_MODEL, get_model_profile

_MCP_PROTOCOL_VERSION = "2024-11-05"
_MAX_PAGES = 50
_MAX_STDOUT_LINE = 16 * 1024 * 1024
_STDERR_READ_CHUNK = 4096
_STDERR_TAIL_LIMIT = 2048
_SCHEMA_RULE_IDS: frozenset[str] = frozenset({"TF001", "TF004", "TF006"})
_SAFE_ENV_ALLOWLIST: frozenset[str] = frozenset(
    {
        "PATH",
        "HOME",
        "USERPROFILE",
        "SYSTEMROOT",
        "SYSTEMDRIVE",
        "WINDIR",
        "COMSPEC",
        "PATHEXT",
        "TEMP",
        "TMP",
        "TMPDIR",
        "APPDATA",
        "LOCALAPPDATA",
        "PROGRAMDATA",
        "PROGRAMFILES",
        "LANG",
        "LC_ALL",
    }
)


@dataclass(slots=True)
class ProbeResult:
    """Result of probing a single stdio MCP server's `tools/list` schema."""

    name: str
    command: list[str]
    ok: bool
    error: str = ""
    tool_count: int = 0
    schema_tokens: int = 0
    tools: list[tuple[str, int]] = field(default_factory=list)
    diagnostics: list[Diagnostic] = field(default_factory=list)
    model: str = ""
    raw_tools: list[dict[str, Any]] = field(default_factory=list)  # tools/list as served; not in to_dict

    def to_dict(self) -> dict[str, Any]:
        """Serialize the probe result to a JSON-ready dictionary."""
        return {
            "name": self.name,
            "command": list(self.command),
            "ok": self.ok,
            "error": self.error,
            "tool_count": self.tool_count,
            "schema_tokens": self.schema_tokens,
            "tools": [{"name": tool_name, "tokens": tokens} for tool_name, tokens in self.tools],
            "diagnostics": [diag.to_dict() for diag in self.diagnostics],
            "model": self.model,
        }


def _default_name(cmd: list[str]) -> str:
    cmdline = " ".join(f'"{part}"' if " " in part else part for part in cmd)
    return server_label(cmdline, Path(cmd[0]).name)


def _sanitize(text: str) -> str:
    return "".join("?" if unicodedata.category(ch) in {"Cc", "Cf"} else ch for ch in text)


def _build_env(env: dict[str, str] | None, *, inherit_env: bool) -> dict[str, str]:
    if inherit_env:
        proc_env = os.environ.copy()
    elif os.name == "nt":
        proc_env = {k: v for k, v in os.environ.items() if k.upper() in _SAFE_ENV_ALLOWLIST}
    else:
        proc_env = {k: v for k, v in os.environ.items() if k in _SAFE_ENV_ALLOWLIST}
    # We decode stdout as UTF-8; without this, Python servers on e.g. cp950 consoles crash
    proc_env.setdefault("PYTHONIOENCODING", "utf-8")
    if env:
        proc_env.update(env)
    return proc_env


def _read_stdout(stream: IO[str], out_queue: queue.Queue[str | None]) -> None:
    dropping = False
    try:
        while True:
            chunk = stream.readline(_MAX_STDOUT_LINE)
            if not chunk:
                break
            if dropping:
                if chunk.endswith("\n"):
                    dropping = False
                continue
            if len(chunk) >= _MAX_STDOUT_LINE and not chunk.endswith("\n"):
                dropping = True
                continue
            out_queue.put(chunk)
    except (OSError, ValueError):
        pass
    finally:
        out_queue.put(None)


def _drain_stderr(stream: IO[str], chunks: list[str], lock: threading.Lock) -> None:
    total = 0
    try:
        while True:
            chunk = stream.readline(_STDERR_READ_CHUNK)
            if not chunk:
                break
            with lock:
                chunks.append(chunk)
                total += len(chunk)
                while total > _STDERR_TAIL_LIMIT and len(chunks) > 1:
                    total -= len(chunks.pop(0))
                if total > _STDERR_TAIL_LIMIT and chunks:
                    chunks[0] = chunks[0][-_STDERR_TAIL_LIMIT:]
                    total = len(chunks[0])
    except (OSError, ValueError):
        pass


def _last_stderr_line(chunks: list[str], lock: threading.Lock) -> str:
    with lock:
        text = "".join(chunks)
    for line in reversed(text.splitlines()):
        stripped = line.strip()
        if stripped:
            return stripped
    return ""


def _signal_tree(proc: subprocess.Popen[str], *, kill: bool) -> None:
    if os.name == "nt":
        # Kill the tree while the launcher PID exists; terminate() would orphan its children.
        try:
            res = subprocess.run(
                ["taskkill", "/T", "/F", "/PID", str(proc.pid)],
                capture_output=True,
                timeout=10,
                check=False,
            )
            if res.returncode == 0:
                return
        except (OSError, subprocess.SubprocessError):
            pass
        with contextlib.suppress(OSError):
            proc.kill()
    else:
        # Launchers (npx, uvx) start the real server as a child; on POSIX signal the whole group
        with contextlib.suppress(OSError):
            os.killpg(proc.pid, signal.SIGKILL if kill else signal.SIGTERM)
            return
        with contextlib.suppress(OSError):
            if kill:
                proc.kill()
            else:
                proc.terminate()


def _terminate_process(proc: subprocess.Popen[str]) -> None:
    if proc.poll() is not None:
        # The launcher may be gone while its child still runs
        if os.name != "nt":
            with contextlib.suppress(OSError):
                os.killpg(proc.pid, signal.SIGKILL)
        return
    _signal_tree(proc, kill=False)
    try:
        proc.wait(timeout=3.0)
    except subprocess.TimeoutExpired:
        _signal_tree(proc, kill=True)
        with contextlib.suppress(OSError, subprocess.TimeoutExpired):
            proc.wait(timeout=2.0)
    if os.name != "nt":
        # Reap any child that outlived the launcher after wait() returned.
        with contextlib.suppress(OSError):
            os.killpg(proc.pid, signal.SIGKILL)


def _send_message(stream: IO[str], payload: dict[str, Any]) -> None:
    stream.write(json.dumps(payload, ensure_ascii=False) + "\n")
    stream.flush()


def _format_exit_error(
    proc: subprocess.Popen[str],
    phase: str,
    stderr_thread: threading.Thread,
    stderr_chunks: list[str],
    stderr_lock: threading.Lock,
) -> str:
    if proc.poll() is None:
        with contextlib.suppress(subprocess.TimeoutExpired):
            proc.wait(timeout=1.0)
    stderr_thread.join(timeout=0.5)
    code_str = str(proc.returncode) if proc.returncode is not None else "unknown"
    tail = _sanitize(_last_stderr_line(stderr_chunks, stderr_lock))
    msg = f"server exited (code {code_str}) before {phase}"
    return f"{msg}: {tail}" if tail else msg


def _wait_for_response(
    *,
    out_queue: queue.Queue[str | None],
    expected_id: int,
    phase: str,
    deadline: float,
    timeout_sec: float,
    proc: subprocess.Popen[str],
    stderr_thread: threading.Thread,
    stderr_chunks: list[str],
    stderr_lock: threading.Lock,
) -> tuple[dict[str, Any] | None, str | None]:
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return None, f"timeout after {timeout_sec:g}s waiting for {phase}"
        try:
            line = out_queue.get(timeout=remaining)
        except queue.Empty:
            return None, f"timeout after {timeout_sec:g}s waiting for {phase}"

        if line is None:
            return None, _format_exit_error(proc, phase, stderr_thread, stderr_chunks, stderr_lock)

        stripped = line.strip()
        if not stripped.startswith("{"):
            continue
        try:
            msg: Any = json.loads(stripped)
        except json.JSONDecodeError:
            continue
        if not isinstance(msg, dict):
            continue
        # Ignore server-initiated notifications and requests even if their id collides.
        if "method" in msg or msg.get("id") != expected_id:
            continue

        if "error" in msg and msg["error"] is not None:
            err_obj = msg["error"]
            if isinstance(err_obj, dict):
                err_msg = err_obj.get("message") or json.dumps(err_obj, ensure_ascii=False)
                code_val = err_obj.get("code")
                detail = f"{err_msg} (code {code_val})" if code_val is not None else str(err_msg)
            else:
                detail = str(err_obj)
            return None, f"error response: {_sanitize(detail)}"

        result = msg.get("result")
        if not isinstance(result, dict):
            return None, f"error response: invalid result for {phase}"
        return result, None


def _score_probed_tools(
    *,
    label: str,
    cmd: list[str],
    tools: list[dict[str, Any]],
    model_name: str,
) -> ProbeResult:
    profile = get_model_profile(model_name)
    if not tools:
        return ProbeResult(
            name=label,
            command=list(cmd),
            ok=True,
            tool_count=0,
            schema_tokens=0,
            tools=[],
            diagnostics=[],
            model=profile.name,
        )

    files_map = {
        "mcp.json": json.dumps(  # no agent owns a probed server, so no agent-specific notes
            {"mcpServers": {label: {"command": cmd[0], "args": cmd[1:]}}},
            ensure_ascii=False,
        )
    }
    report = analyze_workspace_files(
        workspace_label=label,
        files_map=files_map,
        model=profile,
        probed_mcp_tools={label: tools},
    )

    mcp_surface = next(
        (node for node in report.root.children if node.meta.get("surface") == "mcp"),
        None,
    )
    server_node = mcp_surface.children[0] if (mcp_surface and mcp_surface.children) else None
    if server_node is None:
        return ProbeResult(
            name=label,
            command=list(cmd),
            ok=True,
            tool_count=0,
            schema_tokens=0,
            tools=[],
            diagnostics=[],
            model=profile.name,
        )

    ranked_tools = sorted(
        ((child.name, child.total_tokens) for child in server_node.children),
        key=lambda item: (-item[1], item[0]),
    )
    schema_diags = [diag for diag in report.diagnostics if diag.rule_id in _SCHEMA_RULE_IDS]
    return ProbeResult(
        name=label,
        command=list(cmd),
        ok=True,
        tool_count=len(ranked_tools),
        schema_tokens=server_node.total_tokens,
        tools=ranked_tools,
        diagnostics=schema_diags,
        model=profile.name,
        raw_tools=list(tools),
    )


def probe_server(
    cmd: list[str],
    *,
    name: str | None = None,
    model_name: str = DEFAULT_MODEL,
    timeout_sec: float = 30.0,
    env: dict[str, str] | None = None,
    cwd: Path | None = None,
    inherit_env: bool = True,
) -> ProbeResult:
    """Spawn a stdio MCP server, fetch `tools/list`, and score its eager schema tokens."""
    profile = get_model_profile(model_name)
    if not cmd:
        return ProbeResult(
            name=name or "",
            command=[],
            ok=False,
            error="empty command",
            model=profile.name,
        )

    label = name or _default_name(cmd)
    resolved_exe = shutil.which(cmd[0]) or cmd[0]
    launch_cmd = [resolved_exe, *cmd[1:]]
    proc_env = _build_env(env, inherit_env=inherit_env)

    try:
        proc = subprocess.Popen(
            launch_cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            env=proc_env,
            cwd=cwd,
            start_new_session=os.name != "nt",
        )
    except FileNotFoundError:
        return ProbeResult(
            name=label,
            command=list(cmd),
            ok=False,
            error=f"executable not found: {cmd[0]}",
            model=profile.name,
        )
    except OSError as exc:
        return ProbeResult(
            name=label,
            command=list(cmd),
            ok=False,
            error=f"failed to start process: {exc}",
            model=profile.name,
        )

    assert proc.stdin is not None
    assert proc.stdout is not None
    assert proc.stderr is not None

    out_queue: queue.Queue[str | None] = queue.Queue()
    stderr_chunks: list[str] = []
    stderr_lock = threading.Lock()

    stdout_thread = threading.Thread(
        target=_read_stdout,
        args=(proc.stdout, out_queue),
        daemon=True,
    )
    stderr_thread = threading.Thread(
        target=_drain_stderr,
        args=(proc.stderr, stderr_chunks, stderr_lock),
        daemon=True,
    )
    stdout_thread.start()
    stderr_thread.start()

    deadline = time.monotonic() + timeout_sec
    all_tools: list[dict[str, Any]] = []
    error_msg: str | None = None

    try:
        init_req: dict[str, Any] = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": _MCP_PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {"name": "tokflame-probe", "version": __version__},
            },
        }
        try:
            _send_message(proc.stdin, init_req)
        except OSError:
            error_msg = _format_exit_error(
                proc, "initialize", stderr_thread, stderr_chunks, stderr_lock
            )

        if error_msg is None:
            _, error_msg = _wait_for_response(
                out_queue=out_queue,
                expected_id=1,
                phase="initialize",
                deadline=deadline,
                timeout_sec=timeout_sec,
                proc=proc,
                stderr_thread=stderr_thread,
                stderr_chunks=stderr_chunks,
                stderr_lock=stderr_lock,
            )

        if error_msg is None:
            try:
                _send_message(
                    proc.stdin,
                    {"jsonrpc": "2.0", "method": "notifications/initialized"},
                )
            except OSError:
                error_msg = _format_exit_error(
                    proc, "tools/list", stderr_thread, stderr_chunks, stderr_lock
                )

        cursor: str | None = None
        seen_cursors: set[str] = set()
        req_id = 2
        if error_msg is None:
            for _ in range(_MAX_PAGES):
                params: dict[str, Any] = {} if cursor is None else {"cursor": cursor}
                list_req: dict[str, Any] = {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "method": "tools/list",
                    "params": params,
                }
                try:
                    _send_message(proc.stdin, list_req)
                except OSError:
                    error_msg = _format_exit_error(
                        proc, "tools/list", stderr_thread, stderr_chunks, stderr_lock
                    )
                    break

                page_result, error_msg = _wait_for_response(
                    out_queue=out_queue,
                    expected_id=req_id,
                    phase="tools/list",
                    deadline=deadline,
                    timeout_sec=timeout_sec,
                    proc=proc,
                    stderr_thread=stderr_thread,
                    stderr_chunks=stderr_chunks,
                    stderr_lock=stderr_lock,
                )
                if error_msg is not None or page_result is None:
                    break

                raw_tools = page_result.get("tools")
                if not isinstance(raw_tools, list):
                    error_msg = "error response: tools/list missing tools array"
                    break
                all_tools.extend(tool for tool in raw_tools if isinstance(tool, dict))

                next_cursor = page_result.get("nextCursor")
                if not isinstance(next_cursor, str) or not next_cursor:
                    break
                if next_cursor in seen_cursors:
                    error_msg = "tools/list returned a repeated nextCursor"
                    break
                seen_cursors.add(next_cursor)
                cursor = next_cursor
                req_id += 1
            else:
                error_msg = f"tools/list exceeded {_MAX_PAGES} pages"
    finally:
        with contextlib.suppress(OSError):
            proc.stdin.close()
        _terminate_process(proc)
        stdout_thread.join(timeout=0.5)
        stderr_thread.join(timeout=0.5)
        for thread, stream in ((stdout_thread, proc.stdout), (stderr_thread, proc.stderr)):
            # A blocked reader holds the buffer lock, so close() would hang.
            if not thread.is_alive():
                with contextlib.suppress(OSError):
                    stream.close()

    if error_msg is not None:
        return ProbeResult(
            name=label,
            command=list(cmd),
            ok=False,
            error=error_msg,
            model=profile.name,
        )

    return _score_probed_tools(label=label, cmd=cmd, tools=all_tools, model_name=profile.name)


def render_probe_text(result: ProbeResult) -> str:
    """Render a terminal summary for a single MCP server probe result."""
    lines: list[str] = [
        f"MCP Probe: {_sanitize(result.name)}",
        f"Command  : {' '.join(result.command)}",
        f"Model    : {result.model}",
    ]
    if not result.ok:
        lines.append(f"Error    : {_sanitize(result.error)}")
        return "\n".join(lines)

    lines.append(f"Tools: {result.tool_count}   Schema tokens: {result.schema_tokens:,}")

    if result.tools:
        shown = [(_sanitize(tool_name), tokens) for tool_name, tokens in result.tools[:10]]
        name_w = max(len("Tool"), *(len(tool_name) for tool_name, _ in shown))
        lines.append("")
        lines.append(f"Top Tools (showing {len(shown)} of {result.tool_count}):")
        lines.append(f"  {'Tool':<{name_w}}  {'Tokens':>8}")
        lines.append(f"  {'-' * name_w}  {'-' * 8}")
        for tool_name, tokens in shown:
            lines.append(f"  {tool_name:<{name_w}}  {tokens:>8,}")
        hidden = result.tool_count - len(shown)
        if hidden > 0:
            lines.append(f"  ... +{hidden} more tool(s)")

    lines.append("")
    if not result.diagnostics:
        lines.append("No schema findings.")
    else:
        lines.append(f"Findings ({len(result.diagnostics)}):")
        for diag in result.diagnostics:
            title, location = _sanitize(diag.title), _sanitize(diag.location)
            lines.append(f"  [{diag.rule_id}] {title} — {location}")

    return "\n".join(lines)
