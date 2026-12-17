"""Process table parsing and MCP server runtime grouping."""

from __future__ import annotations

import json
import re
import shlex
import shutil
import subprocess
import sys
from collections import defaultdict
from dataclasses import dataclass
from typing import Any

_HOST_NAMES: frozenset[str] = frozenset(
    {"claude", "codex", "gemini", "opencode", "opencode-cli", "cursor", "copilot", "windsurf", "agy"}
)
_HOST_NODE_ENTRIES: frozenset[str] = _HOST_NAMES | frozenset({"claude-code", "gemini-cli"})
# Tool-call shells plus the console host Windows attaches to every console process: never MCP.
_SHELL_NAMES: frozenset[str] = frozenset({"bash", "sh", "zsh", "pwsh", "powershell", "conhost"})
_SHELL_CMDLINE_MARKERS: tuple[str, ...] = ("chcp", "shell-snapshots")
_EXEC_EXTENSIONS: tuple[str, ...] = (".exe", ".cmd", ".bat", ".com", ".ps1", ".sh")
_NODE_SCRIPT_EXTENSIONS: tuple[str, ...] = (".exe", ".cmd", ".js", ".mjs", ".cjs", ".ts")
_PYTHON_EXE_RE: re.Pattern[str] = re.compile(r"^pythonw?(?:\d+(?:\.\d+)?)?$")

_UV_VALUE_FLAGS: frozenset[str] = frozenset(
    {
        "-C",
        "-p",
        "--directory",
        "--project",
        "--python",
        "--config-file",
        "--cache-dir",
        "--with",
        "--with-requirements",
        "--from",
        "--env-file",
        "--extra",
        "--group",
        "--only-group",
    }
)
_RUNNER_VALUE_FLAGS: frozenset[str] = frozenset(
    {
        "-p",
        "--package",
        "--from",
        "--with",
        "--python",
        "--index-url",
        "--extra-index-url",
        "--registry",
        "--cache",
        "--userconfig",
    }
)
_PYTHON_VALUE_FLAGS: frozenset[str] = frozenset({"-W", "-X"})

_CIM_QUERY = (
    "[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false); "
    "Get-CimInstance Win32_Process | "
    "Select-Object ProcessId,ParentProcessId,Name,CommandLine,WorkingSetSize | "
    "ConvertTo-Json -Compress"
)
_LIST_TIMEOUT_SECONDS = 30

# `cmd.exe [/d] [/s] /c <rest>` as Windows agents launch `.cmd` shims (npx.cmd, custom scripts).
_CMD_C_RE = re.compile(r'(?is)^\s*"?(?:[^"]*[\\/])?cmd(?:\.exe)?"?\s+(?:/\w\s+)*?/c\s+(.*)$')
# Absolute Windows executable path that may contain spaces (e.g. C:\Program Files\nodejs\npx.cmd).
_ABS_EXEC_RE = re.compile(r'(?i)^\s*"?([a-z]:\\[^"]*?\.(?:cmd|exe|bat|com))"?(?=\s|$)(.*)$')


@dataclass(frozen=True, slots=True)
class ProcessInfo:
    """Snapshot of a single OS process."""

    pid: int
    ppid: int
    name: str
    cmdline: str
    rss_bytes: int


@dataclass(frozen=True, slots=True)
class ServerUsage:
    """Aggregated runtime usage for one logical MCP server."""

    label: str
    instances: int
    sessions: int
    processes: int
    total_rss_bytes: int

    @property
    def avg_rss_bytes(self) -> int:
        """Average working set / RSS in bytes per server instance."""
        return self.total_rss_bytes // self.instances if self.instances else 0

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serializable representation."""
        return {
            "label": self.label,
            "instances": self.instances,
            "sessions": self.sessions,
            "processes": self.processes,
            "total_rss_bytes": self.total_rss_bytes,
            "avg_rss_bytes": self.avg_rss_bytes,
        }


@dataclass(slots=True)
class McpUsageReport:
    """Grouped runtime report of MCP processes across host sessions."""

    servers: list[ServerUsage]
    host_sessions: int
    platform: str

    @property
    def total_instances(self) -> int:
        """Total MCP server instances across all host sessions."""
        return sum(server.instances for server in self.servers)

    @property
    def total_processes(self) -> int:
        """Total processes in all tracked MCP server trees."""
        return sum(server.processes for server in self.servers)

    @property
    def total_rss_bytes(self) -> int:
        """Combined RSS / working set in bytes across all MCP servers."""
        return sum(server.total_rss_bytes for server in self.servers)

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serializable representation."""
        return {
            "platform": self.platform,
            "host_sessions": self.host_sessions,
            "total_instances": self.total_instances,
            "total_processes": self.total_processes,
            "total_rss_bytes": self.total_rss_bytes,
            "servers": [server.to_dict() for server in self.servers],
        }


def _strip_quotes(token: str) -> str:
    if len(token) >= 2 and token[0] == token[-1] and token[0] in ('"', "'"):
        return token[1:-1]
    return token


def _split_cmdline(cmdline: str) -> list[str]:
    stripped = cmdline.strip()
    if not stripped:
        return []
    # posix=False preserves Windows backslashes instead of treating them as escapes.
    try:
        tokens = shlex.split(stripped, posix=False)
    except ValueError:
        tokens = stripped.split()
    return [_strip_quotes(token) for token in tokens if token]


def _basename(path: str) -> str:
    parts = [part for part in re.split(r"[/\\]+", path.strip()) if part]
    return parts[-1] if parts else ""


def _exec_stem(path: str) -> str:
    base = _basename(path)
    low = base.lower()
    for ext in _EXEC_EXTENSIONS:
        if low.endswith(ext) and len(base) > len(ext):
            return base[: -len(ext)]
    return base


def _normalize_proc_name(name: str) -> str:
    base = _basename(name).lower()
    if base.endswith(".exe"):
        return base[:-4]
    return base


def _as_int(value: object, default: int = 0) -> int:
    if value is None or isinstance(value, bool):
        return default
    if isinstance(value, int):
        return value
    if isinstance(value, (float, str)):
        try:
            return int(value)
        except ValueError:
            return default
    return default


def parse_cim_json(text: str) -> list[ProcessInfo]:
    """Parse JSON produced by PowerShell Get-CimInstance Win32_Process."""
    stripped = text.strip()
    if not stripped:
        return []
    try:
        raw: object = json.loads(stripped)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"Invalid CIM JSON output: {exc}") from exc

    if raw is None:
        return []
    if isinstance(raw, dict):
        items: list[object] = [raw]
    elif isinstance(raw, list):
        items = raw
    else:
        raise RuntimeError(f"Unexpected CIM JSON root type: {type(raw).__name__}")

    procs: list[ProcessInfo] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        raw_pid: object = item.get("ProcessId")
        if raw_pid is None or isinstance(raw_pid, bool):
            continue
        if not isinstance(raw_pid, (int, float, str)):
            continue
        try:
            pid = int(raw_pid)
        except ValueError:
            continue
        ppid = _as_int(item.get("ParentProcessId"), 0)
        raw_name: object = item.get("Name")
        name = str(raw_name) if raw_name is not None else ""
        raw_cmd: object = item.get("CommandLine")
        cmdline = str(raw_cmd) if raw_cmd is not None else ""
        rss_bytes = max(0, _as_int(item.get("WorkingSetSize"), 0))
        procs.append(
            ProcessInfo(
                pid=pid,
                ppid=ppid,
                name=name,
                cmdline=cmdline,
                rss_bytes=rss_bytes,
            )
        )
    return procs


def parse_ps_output(text: str) -> list[ProcessInfo]:
    """Parse lines from `ps -axo pid=,ppid=,rss=,comm=,args=` (rss in KiB)."""
    procs: list[ProcessInfo] = []
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        parts = stripped.split(None, 4)
        if len(parts) < 4:
            continue
        try:
            pid = int(parts[0])
            ppid = int(parts[1])
            rss_kib = int(parts[2])
        except ValueError:
            continue
        name = parts[3]
        cmdline = parts[4] if len(parts) == 5 else ""
        procs.append(
            ProcessInfo(
                pid=pid,
                ppid=ppid,
                name=name,
                cmdline=cmdline,
                rss_bytes=max(0, rss_kib) * 1024,
            )
        )
    return procs


def is_host(proc: ProcessInfo) -> bool:
    """Return True if proc is a supported coding-agent host process."""
    norm = _normalize_proc_name(proc.name)
    if norm in _HOST_NAMES:
        return True
    if norm != "node":
        return False

    tokens = _split_cmdline(proc.cmdline)
    for token in tokens[1:]:
        if token.startswith("-"):
            continue
        for part in re.split(r"[/\\]+", token):
            if not part:
                continue
            low = part.lower()
            if low in _HOST_NODE_ENTRIES:
                return True
            for ext in _NODE_SCRIPT_EXTENSIONS:
                if low.endswith(ext) and low[: -len(ext)] in _HOST_NODE_ENTRIES:
                    return True
    return False


def _is_shell(proc: ProcessInfo) -> bool:
    if _normalize_proc_name(proc.name) in _SHELL_NAMES:
        return True
    lower_cmd = proc.cmdline.lower()
    return any(marker in lower_cmd for marker in _SHELL_CMDLINE_MARKERS)


def _first_positional(tokens: list[str], value_flags: frozenset[str]) -> str | None:
    idx = 0
    while idx < len(tokens):
        tok = tokens[idx]
        if tok == "--":
            return tokens[idx + 1] if idx + 1 < len(tokens) else None
        if tok in value_flags:
            idx += 2
            continue
        if tok.startswith("-"):
            idx += 1
            continue
        return tok
    return None


def _python_label(tokens: list[str], fallback: str) -> str:
    idx = 0
    while idx < len(tokens):
        tok = tokens[idx]
        if tok == "-m":
            return tokens[idx + 1] if idx + 1 < len(tokens) else fallback
        if tok == "-c":
            return fallback
        if tok in _PYTHON_VALUE_FLAGS:
            idx += 2
            continue
        if tok.startswith("-"):
            idx += 1
            continue
        return _basename(tok) or fallback
    return fallback


def _uv_label(tokens: list[str], fallback: str) -> str:
    idx = 0
    while idx < len(tokens):
        tok = tokens[idx]
        if tok in _UV_VALUE_FLAGS:
            idx += 2
            continue
        if tok.startswith("-"):
            idx += 1
            continue
        if tok != "run":
            return fallback
        rest = tokens[idx + 1 :]
        target_idx = 0
        while target_idx < len(rest):
            sub = rest[target_idx]
            if sub == "--":
                target_idx += 1
                break
            if sub in _UV_VALUE_FLAGS:
                target_idx += 2
                continue
            if sub.startswith("-"):
                target_idx += 1
                continue
            break
        if target_idx >= len(rest):
            return fallback
        target = rest[target_idx]
        if _PYTHON_EXE_RE.match(_exec_stem(target).lower()):
            return _python_label(rest[target_idx + 1 :], _exec_stem(target))
        return _basename(target) or fallback
    return fallback


def _label_from_tokens(tokens: list[str], depth: int = 0) -> str:
    if not tokens:
        return ""
    exe_stem = _exec_stem(tokens[0])
    exe = exe_stem.lower()
    args = tokens[1:]

    if exe == "cmd" and depth < 2:
        for idx, tok in enumerate(args):
            if tok.lower() == "/c" and idx + 1 < len(args):
                rest = args[idx + 1 :]
                if len(rest) == 1 and " " in rest[0]:
                    low_rest = rest[0].lower()
                    if not any(low_rest.endswith(ext) for ext in _EXEC_EXTENSIONS):
                        rest = _split_cmdline(rest[0])
                if rest:
                    return _label_from_tokens(rest, depth + 1)
        return exe_stem

    if exe in ("npx", "uvx", "bunx"):
        pkg = _first_positional(args, _RUNNER_VALUE_FLAGS)
        return pkg if pkg else exe_stem

    if exe == "pnpm":
        idx = 0
        while idx < len(args) and args[idx].startswith("-"):
            idx += 1
        if idx < len(args) and args[idx] == "dlx":
            pkg = _first_positional(args[idx + 1 :], _RUNNER_VALUE_FLAGS)
            if pkg:
                return pkg
        return exe_stem

    if _PYTHON_EXE_RE.match(exe):
        return _python_label(args, exe_stem)

    if exe == "uv":
        return _uv_label(args, exe_stem)

    return exe_stem


def _cmd_c_label(cmdline: str) -> str:
    """Label for `cmd /c ...` lines, undoing cmd caret escapes and the `/s` outer quote pair."""
    match = _CMD_C_RE.match(cmdline)
    if match is None:
        return ""
    inner = match.group(1).replace("^", "").strip()
    if len(inner) >= 2 and inner[0] == inner[-1] == '"':
        inner = inner[1:-1]
    exe = _ABS_EXEC_RE.match(inner)
    if exe is not None:
        return _label_from_tokens([exe.group(1), *_split_cmdline(exe.group(2))])
    return _label_from_tokens(_split_cmdline(inner))


def server_label(cmdline: str, name: str) -> str:
    """Derive a concise logical MCP server label from cmdline and process name."""
    cmd_label = _cmd_c_label(cmdline)
    if cmd_label:
        return cmd_label
    tokens = _split_cmdline(cmdline)
    if tokens:
        label = _label_from_tokens(tokens)
        if label:
            return label
    return _exec_stem(name)


def group_mcp_processes(procs: list[ProcessInfo], *, platform: str = "") -> McpUsageReport:
    """Group running MCP server process trees beneath coding-agent host sessions."""
    children: dict[int, list[ProcessInfo]] = defaultdict(list)
    host_pids: set[int] = set()

    for proc in procs:
        if proc.ppid != proc.pid:
            children[proc.ppid].append(proc)
        if is_host(proc):
            host_pids.add(proc.pid)

    instances_by_label: dict[str, int] = defaultdict(int)
    sessions_by_label: dict[str, set[int]] = defaultdict(set)
    processes_by_label: dict[str, int] = defaultdict(int)
    rss_by_label: dict[str, int] = defaultdict(int)

    for host_pid in host_pids:
        for child in children.get(host_pid, ()):
            if child.pid in host_pids or _is_shell(child):
                continue

            # Sum the child and its entire non-host descendant tree (cycle-safe).
            stack: list[ProcessInfo] = [child]
            visited: set[int] = {child.pid}
            tree_count = 0
            tree_rss = 0
            while stack:
                node = stack.pop()
                tree_count += 1
                tree_rss += node.rss_bytes
                for desc in children.get(node.pid, ()):
                    if desc.pid in host_pids or desc.pid in visited:
                        continue
                    visited.add(desc.pid)
                    stack.append(desc)

            label = server_label(child.cmdline, child.name)
            instances_by_label[label] += 1
            sessions_by_label[label].add(host_pid)
            processes_by_label[label] += tree_count
            rss_by_label[label] += tree_rss

    servers = [
        ServerUsage(
            label=label,
            instances=instances_by_label[label],
            sessions=len(sessions_by_label[label]),
            processes=processes_by_label[label],
            total_rss_bytes=rss_by_label[label],
        )
        for label in instances_by_label
    ]
    servers.sort(key=lambda item: (-item.total_rss_bytes, item.label))

    return McpUsageReport(
        servers=servers,
        host_sessions=len(host_pids),
        platform=platform or sys.platform,
    )


def list_processes() -> list[ProcessInfo]:
    """Query the live OS process table using platform-native CLI tools."""
    is_windows = sys.platform == "win32"
    if is_windows:
        shell = shutil.which("pwsh") or shutil.which("powershell.exe")
        if shell is None:
            raise RuntimeError("Neither 'pwsh' nor 'powershell.exe' was found on PATH.")
        cmd = [shell, "-NoProfile", "-NonInteractive", "-Command", _CIM_QUERY]
    else:
        ps_bin = shutil.which("ps")
        if ps_bin is None:
            raise RuntimeError("'ps' executable was not found on PATH.")
        cmd = [ps_bin, "-axo", "pid=,ppid=,rss=,comm=,args="]

    try:
        result = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=_LIST_TIMEOUT_SECONDS,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(
            f"Process listing timed out after {_LIST_TIMEOUT_SECONDS}s: {cmd[0]}"
        ) from exc
    except OSError as exc:
        raise RuntimeError(
            f"Failed to execute process listing command '{cmd[0]}': {exc}"
        ) from exc

    if result.returncode != 0:
        stderr = result.stderr.strip()
        detail = f": {stderr}" if stderr else ""
        raise RuntimeError(
            f"Process listing command '{cmd[0]}' exited with status {result.returncode}{detail}"
        )

    if is_windows:
        return parse_cim_json(result.stdout)
    return parse_ps_output(result.stdout)
