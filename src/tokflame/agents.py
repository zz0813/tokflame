"""Which coding agent loads which workspace file, and how each agent writes its MCP config.

Paths are workspace-relative posix paths. An empty agent tuple means "unknown owner": the file
is counted for every agent found in the workspace (see `SHARED`).
"""

from __future__ import annotations

import json
import posixpath
import re
import tomllib
from typing import Any

SHARED = "*"

AGENT_IDS: tuple[str, ...] = (
    "claude-code",
    "codex",
    "gemini-cli",
    "opencode",
    "cursor",
    "copilot",
    "windsurf",
    "cline",
)

# Root-level instruction files that the agent puts in context at session start.
_EAGER_RULE_FILES: dict[str, tuple[str, ...]] = {
    "AGENTS.md": ("codex", "opencode", "cursor", "copilot"),
    "AGENTS.override.md": ("codex",),
    ".codex/AGENTS.md": ("codex",),
    ".codex/instructions.md": ("codex",),
    "CLAUDE.md": ("claude-code",),
    "CLAUDE.local.md": ("claude-code",),
    ".claude/CLAUDE.md": ("claude-code",),
    "GEMINI.md": ("gemini-cli",),
    ".cursorrules": ("cursor",),
    ".windsurfrules": ("windsurf",),
    ".github/copilot-instructions.md": ("copilot",),
    ".clinerules": ("cline",),
}

# Rule-file folders: (prefix, allowed suffixes, agents)
_RULE_DIRS: tuple[tuple[str, tuple[str, ...], tuple[str, ...]], ...] = (
    (".cursor/rules/", (".mdc", ".md"), ("cursor",)),
    (".windsurf/rules/", (".md",), ("windsurf",)),
    (".github/instructions/", (".instructions.md",), ("copilot",)),
    (".clinerules/", (".md",), ("cline",)),
)

# Basenames that, in a subfolder, are only read once the agent works in that folder.
_NESTED_RULE_NAMES: dict[str, tuple[str, ...]] = {
    "AGENTS.md": _EAGER_RULE_FILES["AGENTS.md"],
    "AGENTS.override.md": ("codex",),
    "CLAUDE.md": ("claude-code",),
    "CLAUDE.local.md": ("claude-code",),
    "GEMINI.md": ("gemini-cli",),
}

# Files whose `@path` mentions pull other files into context.
IMPORT_CAPABLE_NAMES: frozenset[str] = frozenset({"CLAUDE.md", "CLAUDE.local.md", "GEMINI.md"})

# Markdown files where only the frontmatter description is listed up front.
_DESCRIPTION_DIRS: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    (".claude/agents/", "agent", ("claude-code",)),
    (".claude/commands/", "command", ("claude-code",)),
)

# Skill folders as documented by each agent (checked 2026-12-13):
# Codex reads `.agents/skills`; Gemini CLI reads `.gemini/skills` and its alias
# `.agents/skills`; OpenCode reads `.opencode/skills`, `.claude/skills` and `.agents/skills`.
_SKILL_DIRS: tuple[tuple[str, tuple[str, ...]], ...] = (
    (".claude/skills/", ("claude-code", "opencode")),
    (".agents/skills/", ("codex", "gemini-cli", "opencode")),
    (".gemini/skills/", ("gemini-cli",)),
    (".opencode/skills/", ("opencode",)),
    (".opencode/skill/", ("opencode",)),
)

MCP_CONFIG_FILES: dict[str, tuple[str, ...]] = {
    ".mcp.json": ("claude-code",),
    ".cursor/mcp.json": ("cursor",),
    ".vscode/mcp.json": ("copilot",),
    ".codex/config.toml": ("codex",),
    ".codex/mcp.json": ("codex",),
    ".gemini/settings.json": ("gemini-cli",),
    "opencode.json": ("opencode",),
    "opencode.jsonc": ("opencode",),
    "mcp.json": (),
    "claude_desktop_config.json": (),
}


def rule_file_info(path: str) -> tuple[tuple[str, ...], bool] | None:
    """(agents, eager) for an instruction file, or None when the path is not one."""
    if path in _EAGER_RULE_FILES:
        return _EAGER_RULE_FILES[path], True
    for prefix, suffixes, agents in _RULE_DIRS:
        if path.startswith(prefix) and path.endswith(suffixes):
            return agents, True
    base = posixpath.basename(path)
    if "/" in path and base in _NESTED_RULE_NAMES:
        return _NESTED_RULE_NAMES[base], False
    return None


def description_file_info(path: str) -> tuple[str, tuple[str, ...]] | None:
    """(kind, agents) for subagent / slash-command definitions."""
    for prefix, kind, agents in _DESCRIPTION_DIRS:
        if path.startswith(prefix) and path.endswith(".md"):
            return kind, agents
    return None


def skill_agents(path: str) -> tuple[str, ...]:
    for prefix, agents in _SKILL_DIRS:
        if path.startswith(prefix):
            return agents
    return ()


def is_mcp_config(path: str) -> bool:
    return path in MCP_CONFIG_FILES or path.endswith("/mcp.json")


def mcp_config_agents(path: str) -> tuple[str, ...]:
    return MCP_CONFIG_FILES.get(path, ())


def parse_jsonc(raw: str) -> Any:
    """Parse JSON that may contain // and /* */ comments and trailing commas (VS Code, OpenCode)."""
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        pass
    out: list[str] = []
    i, n = 0, len(raw)
    in_str = False
    while i < n:
        ch = raw[i]
        if in_str:
            out.append(ch)
            if ch == "\\" and i + 1 < n:
                out.append(raw[i + 1])
                i += 2
                continue
            if ch == '"':
                in_str = False
            i += 1
        elif ch == '"':
            in_str = True
            out.append(ch)
            i += 1
        elif raw.startswith("//", i):
            end = raw.find("\n", i)
            i = n if end < 0 else end
        elif raw.startswith("/*", i):
            end = raw.find("*/", i + 2)
            i = n if end < 0 else end + 2
        else:
            out.append(ch)
            i += 1
    cleaned = re.sub(r",(\s*[}\]])", r"\1", "".join(out))
    try:
        return json.loads(cleaned)
    except json.JSONDecodeError:
        return None


def parse_mcp_servers(path: str, raw: str) -> dict[str, dict[str, Any]] | None:
    """Normalized `{name: {command, args, env, url, type, tools, lazy, ...}}` for one config file.

    Servers that the config switches off (`enabled = false`, `"disabled": true`) are left out.
    Returns None when the file does not parse or holds no server table.
    """
    if path.endswith(".toml"):
        try:
            data: Any = tomllib.loads(raw)
        except tomllib.TOMLDecodeError:
            return None
        table = data.get("mcp_servers") if isinstance(data, dict) else None
        return _normalize_servers(table) if isinstance(table, dict) else None

    data = parse_jsonc(raw)
    if not isinstance(data, dict):
        return None
    if posixpath.basename(path) in {"opencode.json", "opencode.jsonc"}:
        table = data.get("mcp")
        return _normalize_servers(table) if isinstance(table, dict) else None
    table = data.get("mcpServers") or data.get("servers")
    return _normalize_servers(table) if isinstance(table, dict) else None


def _normalize_servers(table: dict[str, Any]) -> dict[str, dict[str, Any]]:
    servers: dict[str, dict[str, Any]] = {}
    for name, raw_def in table.items():
        if not isinstance(raw_def, dict):
            continue
        if raw_def.get("enabled") is False or raw_def.get("disabled") is True:
            continue
        srv = dict(raw_def)
        command = srv.get("command")
        if isinstance(command, list):  # OpenCode: "command": ["npx", "-y", "pkg"]
            parts = [str(c) for c in command]
            srv["command"] = parts[0] if parts else ""
            srv["args"] = [*parts[1:], *(srv.get("args") or [])]
        if "httpUrl" in srv and "url" not in srv:  # Gemini CLI streamable HTTP
            srv["url"] = srv["httpUrl"]
        if "environment" in srv and "env" not in srv:  # OpenCode
            srv["env"] = srv["environment"]
        if str(srv.get("type", "")).lower() == "remote" and "url" in srv:
            srv["type"] = "http"
        servers[str(name)] = srv
    return servers


def is_remote_server(server_def: dict[str, Any]) -> bool:
    return "url" in server_def or str(server_def.get("type", "")).lower() in {
        "http",
        "sse",
        "streamable-http",
    }


_CODE_FENCE_BLOCK_RE = re.compile(r"^\s*(```|~~~).*?^\s*\1[^\n]*$", re.M | re.S)
_INLINE_CODE_RE = re.compile(r"`[^`\n]*`")
_IMPORT_RE = re.compile(r"(?:^|(?<=\s))@([^\s`'\"()<>\[\]{}]+)", re.M)


def import_targets(importer: str, content: str) -> list[str]:
    """Workspace-relative paths named by `@path` imports, outside code; may not exist."""
    text = _INLINE_CODE_RE.sub(" ", _CODE_FENCE_BLOCK_RE.sub(" ", content))
    base_dir = posixpath.dirname(importer)
    found: list[str] = []
    for m in _IMPORT_RE.finditer(text):
        ref = m.group(1).rstrip(".,;:!?")
        if not ref or ref.startswith(("~", "/")) or "://" in ref:
            continue
        rel = posixpath.normpath(posixpath.join(base_dir, ref))
        if rel.startswith("../") or rel == ".." or rel.startswith("/"):
            continue
        if rel not in found:
            found.append(rel)
    return found
