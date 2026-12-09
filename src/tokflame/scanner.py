"""Workspace discovery and hierarchical token dissection across agent rules, skills, and MCP."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

from tokflame.diagnostics import RuleTargetText, compute_score_and_grade, run_diagnostics
from tokflame.models import FlameNode, ModelProfile, ScanReport
from tokflame.tokenizer import (
    DEFAULT_MODEL,
    active_tokenizer_backend,
    count_tokens,
    get_model_profile,
)

RULE_EXACT_PATHS: tuple[str, ...] = (
    "AGENTS.md",
    "CLAUDE.md",
    "GEMINI.md",
    ".cursorrules",
    ".windsurfrules",
    ".github/copilot-instructions.md",
    ".codex/instructions.md",
    ".codex/AGENTS.md",
    ".claude/CLAUDE.md",
)

MCP_CONFIG_PATHS: tuple[str, ...] = (
    ".mcp.json",
    "mcp.json",
    ".cursor/mcp.json",
    ".vscode/mcp.json",
    ".codex/mcp.json",
    "claude_desktop_config.json",
)

_IGNORE_DIRS: frozenset[str] = frozenset(
    {
        ".git",
        "node_modules",
        ".venv",
        "venv",
        "__pycache__",
        ".mypy_cache",
        ".pytest_cache",
        ".ruff_cache",
        "dist",
        "build",
    }
)

_HEADING_RE = re.compile(r"^(#{1,3})\s+(.+?)\s*$", re.M)
_FRONTMATTER_RE = re.compile(r"\A---\r?\n(.*?)\r?\n---\r?\n?(.*)\Z", re.S)


def scan_workspace(
    workspace_path: Path | str,
    *,
    model_name: str = DEFAULT_MODEL,
    probe_mcp: bool = False,
    probe_timeout_sec: float = 5.0,
) -> ScanReport:
    """Discover agent rules, skills, and MCP schemas in `workspace_path` and build a ScanReport."""
    root_dir = Path(workspace_path).resolve()
    if not root_dir.exists():
        raise FileNotFoundError(f"Workspace path does not exist: {root_dir}")

    files_map = _collect_workspace_files(root_dir)
    probed_tools: dict[str, list[dict[str, Any]]] = {}
    if probe_mcp:
        probed_tools = _probe_configured_mcp_servers(root_dir, files_map, timeout_sec=probe_timeout_sec)

    return analyze_workspace_files(
        workspace_label=root_dir.name or str(root_dir),
        files_map=files_map,
        model=get_model_profile(model_name),
        probed_mcp_tools=probed_tools,
    )


def analyze_workspace_files(
    *,
    workspace_label: str,
    files_map: dict[str, str],
    model: ModelProfile,
    probed_mcp_tools: dict[str, list[dict[str, Any]]] | None = None,
) -> ScanReport:
    """Core pure-function analyzer operating on normalized relative-path -> text mappings."""
    probed = probed_mcp_tools or {}
    targets: list[RuleTargetText] = []

    rules_surface = FlameNode(
        name="Agent Rules & Instructions",
        kind="surface",
        meta={"surface": "rules"},
    )
    skills_surface = FlameNode(
        name="Agent Skills (Frontmatter Eager / Body Lazy)",
        kind="surface",
        meta={"surface": "skills"},
    )
    mcp_surface = FlameNode(
        name="MCP Server Tool Schemas",
        kind="surface",
        meta={"surface": "mcp"},
    )

    # 1. Classify files into Rules, Skills, and MCP configs/snapshots
    skill_snapshots: dict[str, list[dict[str, Any]]] = {}
    snapshot_paths: dict[str, str] = {}
    mcp_configs: list[tuple[str, str]] = []

    for rel_path in sorted(files_map):
        content = files_map[rel_path]
        norm = rel_path.replace("\\", "/")

        if _is_skill_file(norm):
            skill_node, skill_targets = _dissect_skill_file(norm, content, model)
            skills_surface.children.append(skill_node)
            targets.extend(skill_targets)
        elif _is_mcp_tools_snapshot(norm):
            parsed = _try_parse_json(content)
            stem_name = Path(norm).stem.removesuffix(".mcp-tools").removesuffix(".tools")
            if isinstance(parsed, dict) and isinstance(parsed.get("tools"), list):
                srv_name = str(parsed.get("server") or stem_name)
                skill_snapshots[srv_name] = [t for t in parsed["tools"] if isinstance(t, dict)]
                snapshot_paths[srv_name] = norm
            elif isinstance(parsed, list):
                skill_snapshots[stem_name] = [t for t in parsed if isinstance(t, dict)]
                snapshot_paths[stem_name] = norm
        elif norm in MCP_CONFIG_PATHS or norm.endswith("/mcp.json"):
            mcp_configs.append((norm, content))
        elif _is_rule_file(norm):
            rule_node = _dissect_markdown_rule_file(norm, content, model)
            rules_surface.children.append(rule_node)
            targets.append(
                RuleTargetText(
                    location=norm,
                    category="rule_file",
                    text=content,
                    tokens=rule_node.total_tokens,
                    meta={},
                )
            )

    # 2. Dissect MCP configs + merged tool snapshots + live probes
    seen_servers: set[str] = set()
    for cfg_path, cfg_text in mcp_configs:
        cfg_json = _try_parse_json(cfg_text)
        if not isinstance(cfg_json, dict):
            continue
        servers_obj = (
            cfg_json.get("mcpServers")
            or cfg_json.get("servers")
            or (cfg_json if "tools" in cfg_json else {})
        )
        if not isinstance(servers_obj, dict):
            continue
        for srv_name, srv_def in servers_obj.items():
            if not isinstance(srv_def, dict):
                continue
            seen_servers.add(srv_name)
            inline_tools = srv_def.get("tools")
            tools_list: list[dict[str, Any]] = []
            if srv_name in probed:
                tools_list = probed[srv_name]
            elif isinstance(inline_tools, list):
                tools_list = [t for t in inline_tools if isinstance(t, dict)]
            elif srv_name in skill_snapshots:
                tools_list = skill_snapshots[srv_name]

            srv_node, srv_targets = _dissect_mcp_server(
                server_name=srv_name,
                config_path=cfg_path,
                server_def=srv_def,
                tools=tools_list,
                model=model,
            )
            mcp_surface.children.append(srv_node)
            targets.extend(srv_targets)
            targets.append(_server_config_target(cfg_path, srv_name, srv_def))

    # Include standalone tool-list snapshots even when `.mcp.json` isn't committed
    for srv_name, tools_list in sorted(skill_snapshots.items()):
        if srv_name in seen_servers:
            continue
        srv_node, srv_targets = _dissect_mcp_server(
            server_name=srv_name,
            config_path=snapshot_paths[srv_name],
            server_def={},
            tools=tools_list,
            model=model,
        )
        mcp_surface.children.append(srv_node)
        targets.extend(srv_targets)

    root = FlameNode(
        name=workspace_label,
        kind="workspace",
        path=workspace_label,
        children=[s for s in (mcp_surface, rules_surface, skills_surface) if s.children or s.total_lazy_tokens > 0],
    )
    root.sort_descending()

    diagnostics = run_diagnostics(root, targets)
    score, grade = compute_score_and_grade(root.total_tokens, model.context_window, diagnostics)
    surface_totals = {
        "mcp": mcp_surface.total_tokens,
        "rules": rules_surface.total_tokens,
        "skills_eager": skills_surface.total_tokens,
        "skills_lazy": skills_surface.total_lazy_tokens,
    }

    return ScanReport(
        workspace=workspace_label,
        model=model,
        root=root,
        diagnostics=diagnostics,
        score=score,
        grade=grade,
        tokenizer_backend=active_tokenizer_backend(),
        surface_totals=surface_totals,
    )


def _collect_workspace_files(root_dir: Path) -> dict[str, str]:
    collected: dict[str, str] = {}
    for current_root, dirs, files in os.walk(root_dir):
        dirs[:] = [d for d in sorted(dirs) if d not in _IGNORE_DIRS]
        rel_dir = Path(current_root).relative_to(root_dir)
        # Bound recursion depth to 5 levels so monorepos scan in milliseconds
        if len(rel_dir.parts) > 5:
            dirs[:] = []
            continue
        for fname in sorted(files):
            rel_path = (rel_dir / fname).as_posix() if rel_dir.parts else fname
            if (
                _is_rule_file(rel_path)
                or _is_skill_file(rel_path)
                or rel_path in MCP_CONFIG_PATHS
                or rel_path.endswith("/mcp.json")
                or _is_mcp_tools_snapshot(rel_path)
            ):
                full_path = Path(current_root) / fname
                try:
                    if full_path.stat().st_size <= 2_000_000:
                        # utf-8-sig strips a BOM (common on Windows) that breaks JSON and frontmatter parsing
                        collected[rel_path] = full_path.read_text(encoding="utf-8-sig", errors="replace")
                except OSError:
                    continue
    return collected


def _is_rule_file(norm_path: str) -> bool:
    if norm_path in RULE_EXACT_PATHS:
        return True
    if norm_path.startswith(".cursor/rules/") and norm_path.endswith((".mdc", ".md")):
        return True
    if norm_path.startswith(".claude/commands/") and norm_path.endswith(".md"):
        return True
    return norm_path.endswith(("/AGENTS.md", "/CLAUDE.md", "/GEMINI.md"))


def _is_skill_file(norm_path: str) -> bool:
    return norm_path.endswith("/SKILL.md") or norm_path == "SKILL.md"


def _is_mcp_tools_snapshot(norm_path: str) -> bool:
    return (
        norm_path.endswith((".mcp-tools.json", ".tools.json"))
        or (norm_path.startswith(".tokflame/mcp/")
        and norm_path.endswith(".json"))
    )


def _dissect_markdown_rule_file(norm_path: str, content: str, model: ModelProfile) -> FlameNode:
    matches = list(_HEADING_RE.finditer(content))
    if not matches:
        return FlameNode(
            name=norm_path,
            kind="rule_file",
            self_tokens=count_tokens(content, model),
            path=norm_path,
        )

    children: list[FlameNode] = []
    preamble = content[: matches[0].start()].strip()
    if preamble:
        children.append(
            FlameNode(
                name="(preamble)",
                kind="section",
                self_tokens=count_tokens(preamble, model),
                path=f"{norm_path}#preamble",
            )
        )

    for idx, match in enumerate(matches):
        start = match.start()
        end = matches[idx + 1].start() if idx + 1 < len(matches) else len(content)
        chunk = content[start:end]
        heading_title = match.group(2).strip()[:64]
        children.append(
            FlameNode(
                name=f"§ {heading_title}",
                kind="section",
                self_tokens=count_tokens(chunk, model),
                path=f"{norm_path}#{heading_title}",
            )
        )

    return FlameNode(
        name=norm_path,
        kind="rule_file",
        path=norm_path,
        children=children,
    )


def _dissect_skill_file(
    norm_path: str,
    content: str,
    model: ModelProfile,
) -> tuple[FlameNode, list[RuleTargetText]]:
    targets: list[RuleTargetText] = []
    fm_match = _FRONTMATTER_RE.match(content)
    parts = Path(norm_path).parts
    skill_name = parts[-2] if len(parts) >= 2 else "skill"

    if fm_match is None:
        # Missing frontmatter: entire file risks eager loading
        tok = count_tokens(content, model)
        node = FlameNode(
            name=f"skill:{skill_name}",
            kind="skill",
            self_tokens=tok,
            path=norm_path,
            meta={"has_frontmatter": False},
        )
        targets.append(
            RuleTargetText(
                location=norm_path,
                category="skill_frontmatter",
                text=content,
                tokens=tok,
                meta={"has_frontmatter": False},
            )
        )
        return node, targets

    frontmatter_raw, body_raw = fm_match.group(1), fm_match.group(2)
    fm_line_offset = content.count("\n", 0, fm_match.start(1))
    body_line_offset = content.count("\n", 0, fm_match.start(2))
    eager_tok = count_tokens(frontmatter_raw, model)
    lazy_tok = count_tokens(body_raw, model)
    node = FlameNode(
        name=f"skill:{skill_name}",
        kind="skill",
        self_tokens=eager_tok,
        lazy_tokens=lazy_tok,
        path=norm_path,
        meta={"has_frontmatter": True, "lazy_body_tokens": lazy_tok},
    )
    targets.append(
        RuleTargetText(
            location=norm_path,
            category="skill_frontmatter",
            text=frontmatter_raw,
            tokens=eager_tok,
            meta={"skill_name": skill_name},
            line_offset=fm_line_offset,
        )
    )
    if body_raw.strip():
        targets.append(
            RuleTargetText(
                location=norm_path,
                category="skill_body",
                text=body_raw,
                tokens=lazy_tok,
                meta={"skill_name": skill_name},
                line_offset=body_line_offset,
            )
        )
    return node, targets


def _dissect_mcp_server(
    *,
    server_name: str,
    config_path: str,
    server_def: dict[str, Any],
    tools: list[dict[str, Any]],
    model: ModelProfile,
) -> tuple[FlameNode, list[RuleTargetText]]:
    targets: list[RuleTargetText] = []
    is_lazy = bool(server_def.get("lazy") or server_def.get("defer_loading"))

    if not tools:
        # Unprobed server config entry: small placeholder metadata footprint
        stub_serialized = json.dumps({server_name: server_def}, ensure_ascii=False)
        return (
            FlameNode(
                name=f"mcp:{server_name} (config only)",
                kind="mcp_server",
                self_tokens=count_tokens(stub_serialized, model),
                path=f"{config_path}::{server_name}",
                meta={"unprobed": True, "lazy": is_lazy},
            ),
            targets,
        )

    tool_nodes: list[FlameNode] = []
    for tool in tools:
        t_name = str(tool.get("name", "unnamed_tool"))
        t_desc = str(tool.get("description", ""))
        schema = tool.get("inputSchema") or tool.get("parameters") or {}
        props = schema.get("properties") if isinstance(schema, dict) else {}
        if not isinstance(props, dict):
            props = {}

        prop_nodes: list[FlameNode] = []
        for prop_name, prop_schema in props.items():
            prop_json = json.dumps({prop_name: prop_schema}, ensure_ascii=False)
            p_tok = count_tokens(prop_json, model)
            prop_nodes.append(
                FlameNode(
                    name=f".{prop_name}",
                    kind="schema_prop",
                    self_tokens=0 if is_lazy else p_tok,
                    lazy_tokens=p_tok if is_lazy else 0,
                    path=f"{config_path}::{server_name}/{t_name}.{prop_name}",
                )
            )

        envelope_overhead = count_tokens(f'{{"name":"{t_name}","description":}}', model) + count_tokens(
            t_desc, model
        )
        t_loc = f"{config_path}::{server_name}/{t_name}"
        tool_nodes.append(
            FlameNode(
                name=t_name,
                kind="mcp_tool",
                self_tokens=0 if is_lazy else envelope_overhead,
                lazy_tokens=envelope_overhead if is_lazy else 0,
                path=t_loc,
                children=prop_nodes,
            )
        )

        raw_tool_json = json.dumps(tool, ensure_ascii=False)
        targets.append(
            RuleTargetText(
                location=t_loc,
                category="mcp_tool",
                text=raw_tool_json,
                tokens=count_tokens(raw_tool_json, model),
                meta={
                    "server_name": server_name,
                    "tool_name": t_name,
                    "description": t_desc,
                    "prop_names": list(props.keys()),
                    "lazy": is_lazy,
                },
            )
        )

    label = f"mcp:{server_name}" + (" [lazy]" if is_lazy else "")
    server_node = FlameNode(
        name=label,
        kind="mcp_server",
        path=f"{config_path}::{server_name}",
        meta={"tool_count": len(tool_nodes), "lazy": is_lazy},
        children=tool_nodes,
    )
    return server_node, targets


def _server_config_target(cfg_path: str, srv_name: str, srv_def: dict[str, Any]) -> RuleTargetText:
    """Launch definition of one configured MCP server, for runtime-duplication checks (TF007)."""
    is_remote = "url" in srv_def or str(srv_def.get("type", "")).lower() in {
        "http",
        "sse",
        "streamable-http",
    }
    raw_args = srv_def.get("args")
    args = [str(a) for a in raw_args] if isinstance(raw_args, list) else []
    transport = "http" if is_remote else ("stdio" if "command" in srv_def else "unknown")
    return RuleTargetText(
        location=f"{cfg_path}::{srv_name}",
        category="mcp_server_config",
        text=json.dumps(srv_def, ensure_ascii=False),
        tokens=0,
        meta={
            "server_name": srv_name,
            "command": str(srv_def.get("command", "")),
            "args": args,
            "transport": transport,
        },
    )


def _try_parse_json(raw: str) -> Any:
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return None


def _probe_configured_mcp_servers(
    root_dir: Path,
    files_map: dict[str, str],
    *,
    timeout_sec: float,
) -> dict[str, list[dict[str, Any]]]:
    """Optionally spawn stdio MCP servers (`--probe-mcp`) and query `tools/list`."""
    probed: dict[str, list[dict[str, Any]]] = {}
    for rel_path, raw in files_map.items():
        norm = rel_path.replace("\\", "/")
        if norm not in MCP_CONFIG_PATHS and not norm.endswith("/mcp.json"):
            continue
        parsed = _try_parse_json(raw)
        if not isinstance(parsed, dict):
            continue
        servers = parsed.get("mcpServers") or parsed.get("servers") or {}
        if not isinstance(servers, dict):
            continue
        for srv_name, srv_def in servers.items():
            if not isinstance(srv_def, dict) or "command" not in srv_def:
                continue
            raw_args = srv_def.get("args")
            arg_list = raw_args if isinstance(raw_args, list) else []
            cmd = [str(srv_def["command"]), *[str(a) for a in arg_list]]
            # Resolve launchers like `npx` to `npx.cmd` on Windows, which CreateProcess won't find bare
            cmd[0] = shutil.which(cmd[0]) or cmd[0]
            tools = _stdio_probe_tools_list(cmd, cwd=root_dir, timeout_sec=timeout_sec)
            if tools is not None:
                probed[srv_name] = tools
    return probed


def _stdio_probe_tools_list(
    cmd: list[str],
    *,
    cwd: Path,
    timeout_sec: float,
) -> list[dict[str, Any]] | None:
    """Perform minimal MCP JSON-RPC 2.0 `initialize` + `tools/list` over stdio."""
    init_msg = json.dumps(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "tokflame-probe", "version": "0.1.0"},
            },
        }
    )
    inited_msg = json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"})
    list_msg = json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
    payload = f"{init_msg}\n{inited_msg}\n{list_msg}\n"

    try:
        proc = subprocess.run(
            cmd,
            input=payload,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            cwd=cwd,
            timeout=timeout_sec,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None

    for line in proc.stdout.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        msg = _try_parse_json(line)
        if isinstance(msg, dict) and msg.get("id") == 2 and isinstance(msg.get("result"), dict):
            tools = msg["result"].get("tools")
            if isinstance(tools, list):
                return [t for t in tools if isinstance(t, dict)]
    return None
