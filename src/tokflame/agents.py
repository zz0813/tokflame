"""Which coding agent loads which workspace file, and how each agent writes its MCP config.

The paths themselves live in `tokflame/data/agents.toml`. Paths are workspace-relative posix
paths. An empty agent tuple means "unknown owner": the file is counted for every agent found in
the workspace (see `SHARED`).
"""

from __future__ import annotations

import json
import posixpath
import re
import tomllib
from typing import Any

from tokflame.datafiles import load_data_file, str_tuple

SHARED = "*"

_DATA = load_data_file("agents.toml")
_FILE = "agents.toml"


def _agents_of(value: object, where: str) -> tuple[str, ...]:
    agents = str_tuple(value, where=f"{_FILE} {where}")
    unknown = [a for a in agents if a not in AGENT_IDS]
    if unknown:
        raise ValueError(f"tokflame data file: {_FILE} {where} names unknown agents {unknown}")
    return agents


AGENT_IDS: tuple[str, ...] = str_tuple(_DATA["agents"]["ids"], where=f"{_FILE} agents.ids")

# Root-level instruction files that the agent puts in context at session start.
_EAGER_RULE_FILES: dict[str, tuple[str, ...]] = {
    path: _agents_of(agents, f"eager_rule_files.{path}")
    for path, agents in _DATA["eager_rule_files"].items()
}

# How a rule folder's frontmatter decides when a file loads; see data/agents.toml.
ACTIVATIONS = frozenset({"cursor", "copilot", "windsurf", "cline"})


def _activation_of(entry: dict[str, Any]) -> str:
    value = str(entry.get("activation", ""))
    if value and value not in ACTIVATIONS:
        raise ValueError(f"tokflame data file: {_FILE} rule_dirs {entry['prefix']} has unknown activation {value!r}")
    return value


# Rule-file folders: (prefix, allowed suffixes, agents, activation)
_RULE_DIRS: tuple[tuple[str, tuple[str, ...], tuple[str, ...], str], ...] = tuple(
    (
        str(entry["prefix"]),
        str_tuple(entry["suffixes"], where=f"{_FILE} rule_dirs.suffixes"),
        _agents_of(entry["agents"], f"rule_dirs {entry['prefix']}"),
        _activation_of(entry),
    )
    for entry in _DATA["rule_dirs"]
)

# Basenames that, in a subfolder, are only read once the agent works in that folder.
_NESTED_RULE_NAMES: dict[str, tuple[str, ...]] = {
    name: _agents_of(agents, f"nested_rule_names.{name}")
    for name, agents in _DATA["nested_rule_names"].items()
}

# Files whose `@path` mentions pull other files into context.
IMPORT_CAPABLE_NAMES: frozenset[str] = frozenset(
    str_tuple(_DATA["imports"]["capable_names"], where=f"{_FILE} imports.capable_names")
)

# Markdown files where only the frontmatter description is listed up front.
_DESCRIPTION_DIRS: tuple[tuple[str, str, tuple[str, ...]], ...] = tuple(
    (str(e["prefix"]), str(e["kind"]), _agents_of(e["agents"], f"description_dirs {e['prefix']}"))
    for e in _DATA["description_dirs"]
)

# Skill folders as documented by each agent; see the comments in data/agents.toml.
_SKILL_DIRS: tuple[tuple[str, tuple[str, ...]], ...] = tuple(
    (str(e["prefix"]), _agents_of(e["agents"], f"skill_dirs {e['prefix']}"))
    for e in _DATA["skill_dirs"]
)

MCP_CONFIG_FILES: dict[str, tuple[str, ...]] = {
    path: _agents_of(agents, f"mcp_config_files.{path}")
    for path, agents in _DATA["mcp_config_files"].items()
}


def rule_file_info(path: str) -> tuple[tuple[str, ...], bool] | None:
    """(agents, eager) for an instruction file, or None when the path is not one.

    For a rule folder whose frontmatter decides when a file loads, `eager` is the default before
    the frontmatter is read; see `rule_activation` and `loads_at_session_start`.
    """
    if path in _EAGER_RULE_FILES:
        return _EAGER_RULE_FILES[path], True
    for prefix, suffixes, agents, _activation in _RULE_DIRS:
        if path.startswith(prefix) and path.endswith(suffixes):
            return agents, True
    base = posixpath.basename(path)
    if "/" in path and base in _NESTED_RULE_NAMES:
        return _NESTED_RULE_NAMES[base], False
    return None


def rule_activation(path: str) -> str:
    """Whose frontmatter rules decide when this rule-folder file loads ("" when always)."""
    for prefix, suffixes, _agents, activation in _RULE_DIRS:
        if path.startswith(prefix) and path.endswith(suffixes):
            return activation
    return ""


_FRONTMATTER_RE = re.compile(r"\A\ufeff?---[ \t]*\r?\n(.*?)\r?\n---[ \t]*(?:\r?\n|\Z)", re.DOTALL)
_FIELD_RE = re.compile(r"^([A-Za-z_][\w-]*)[ \t]*:(.*)$", re.MULTILINE)  # value is stripped by the parser
_INLINE_COMMENT_RE = re.compile(r"(?<![ \t])[ \t]+#.*$")


def _parse_frontmatter_value(raw: str) -> str:
    val = raw.strip()
    if not val:
        return ""
    if val[0] in ("'", '"'):
        quote = val[0]
        i = 1
        while i < len(val):
            ch = val[i]
            if quote == '"' and ch == "\\" and i + 1 < len(val):
                i += 2
                continue
            if ch == quote:
                rest = val[i + 1 :].strip()
                if not rest or rest.startswith("#"):
                    return val[1:i]
                break
            i += 1
        return val.strip("'\"")
    if val.startswith("#"):
        return ""
    return _INLINE_COMMENT_RE.sub("", val).strip()


def frontmatter_fields(content: str) -> dict[str, str]:
    """Top-level `key: value` pairs of a file's YAML frontmatter, values unquoted (no YAML parser)."""
    match = _FRONTMATTER_RE.match(content)
    if not match:
        return {}
    fields: dict[str, str] = {}
    for key, value in _FIELD_RE.findall(match.group(1)):
        fields[key] = _parse_frontmatter_value(value)
    return fields


def loads_at_session_start(activation: str, content: str) -> bool:
    """Whether a rule-folder file is in context from the first turn, by its agent's frontmatter rules."""
    if not activation:
        return True
    fields = frontmatter_fields(content)
    if activation == "cursor":
        return fields.get("alwaysApply", "").lower() == "true"
    if activation == "copilot":
        return fields.get("applyTo", "") in {"**", "**/*"}
    if activation == "windsurf":
        return fields.get("trigger", "always_on") in {"always_on", ""}
    if activation == "cline":
        return "paths" not in fields
    return True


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


# Agents that defer MCP tool schemas until used (tool search), by default on supported models.
MCP_TOOL_SEARCH_AGENTS: frozenset[str] = frozenset(
    _agents_of(_DATA["mcp_tool_search"]["agents"], "mcp_tool_search.agents")
)


def defers_mcp_tools(agents: tuple[str, ...] | list[str] | set[str]) -> bool:
    """True when every agent that reads an MCP config defers its tool schemas by default."""
    named = {a for a in agents if a != SHARED}
    return bool(named) and len(named) == len(set(agents)) and named <= MCP_TOOL_SEARCH_AGENTS


def is_mcp_config(path: str) -> bool:
    return path in MCP_CONFIG_FILES or path.endswith("/mcp.json")


def mcp_config_agents(path: str) -> tuple[str, ...]:
    return MCP_CONFIG_FILES.get(path, ())


def _strip_trailing_commas(text: str) -> str:
    out: list[str] = []
    i, n = 0, len(text)
    in_str = False
    while i < n:
        ch = text[i]
        if in_str:
            out.append(ch)
            if ch == "\\" and i + 1 < n:
                out.append(text[i + 1])
                i += 2
                continue
            if ch == '"':
                in_str = False
            i += 1
        elif ch == '"':
            in_str = True
            out.append(ch)
            i += 1
        elif ch == ",":
            j = i + 1
            while j < n and text[j] in " \t\r\n":
                j += 1
            if j < n and text[j] in "}]":
                i += 1
                continue
            out.append(ch)
            i += 1
        else:
            out.append(ch)
            i += 1
    return "".join(out)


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
    cleaned = _strip_trailing_commas("".join(out))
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
