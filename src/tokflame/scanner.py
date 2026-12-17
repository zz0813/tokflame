"""Workspace discovery and hierarchical token dissection across agent rules, skills, and MCP."""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from tokflame.agents import (
    AGENT_IDS,
    IMPORT_CAPABLE_NAMES,
    SHARED,
    defers_mcp_tools,
    description_file_info,
    import_targets,
    is_mcp_config,
    is_remote_server,
    loads_at_session_start,
    mcp_config_agents,
    parse_mcp_servers,
    rule_activation,
    rule_file_info,
    skill_agents,
)
from tokflame.config import TokflameConfig, load_config
from tokflame.diagnostics import RuleTargetText, compute_score_and_grade, run_diagnostics
from tokflame.models import FlameNode, ModelProfile, ScanReport
from tokflame.tokenizer import (
    DEFAULT_MODEL,
    active_tokenizer_backend,
    count_tokens,
    get_model_profile,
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

_MAX_FILE_BYTES = 2_000_000
_MAX_IMPORT_DEPTH = 5

_HEADING_RE = re.compile(r"^(#{1,3})\s+(.+?)\s*$", re.M)
_FRONTMATTER_RE = re.compile(r"\A\ufeff?---[ \t]*\r?\n(.*?)\r?\n---[ \t]*(?:\r?\n|\Z)(.*)\Z", re.S)


@dataclass(slots=True)
class McpServerEntry:
    """One configured MCP server, normalized across agent config formats."""

    config_path: str
    name: str
    definition: dict[str, Any]
    agents: tuple[str, ...]

    @property
    def location(self) -> str:
        return f"{self.config_path}::{self.name}"

    def launch_command(self) -> list[str] | None:
        """argv for a stdio server, or None for remote / incomplete entries."""
        if is_remote_server(self.definition) or not self.definition.get("command"):
            return None
        raw_args = self.definition.get("args")
        args = [str(a) for a in raw_args] if isinstance(raw_args, list) else []
        return [str(self.definition["command"]), *args]

    def launch_env(self) -> dict[str, str] | None:
        env = self.definition.get("env")
        if not isinstance(env, dict):
            return None
        return {str(k): str(v) for k, v in env.items()}


@dataclass(slots=True)
class _AgentLedger:
    """Eager tokens per workspace item and which agents load each item."""

    tokens: dict[str, int] = field(default_factory=dict)
    agents: dict[str, set[str]] = field(default_factory=dict)

    def add(self, key: str, tokens: int, agents: tuple[str, ...] | set[str]) -> None:
        self.tokens[key] = self.tokens.get(key, 0) + tokens
        self.agents.setdefault(key, set()).update(agents or {SHARED})

    def per_agent(self) -> dict[str, int]:
        present = {a for owners in self.agents.values() for a in owners if a != SHARED}
        totals: dict[str, int] = {}
        for agent in (a for a in AGENT_IDS if a in present):
            totals[agent] = sum(
                tok
                for key, tok in self.tokens.items()
                if agent in self.agents[key] or SHARED in self.agents[key]
            )
        return totals


def scan_workspace(
    workspace_path: Path | str,
    *,
    model_name: str = DEFAULT_MODEL,
    probe_mcp: bool = False,
    probe_timeout_sec: float = 30.0,
    config: TokflameConfig | None = None,
) -> ScanReport:
    """Discover agent rules, skills, and MCP schemas in `workspace_path` and build a ScanReport.

    Reads `.tokflame.toml` (or `[tool.tokflame]` in pyproject.toml) unless `config` is given;
    raises `tokflame.config.ConfigError` when that file is invalid.
    """
    root_dir = Path(workspace_path).resolve()
    if not root_dir.exists():
        raise FileNotFoundError(f"Workspace path does not exist: {root_dir}")

    cfg = config if config is not None else load_config(root_dir)
    files_map = collect_workspace_files(root_dir, cfg)
    probed_tools: dict[str, list[dict[str, Any]]] = {}
    if probe_mcp:
        probed_tools = _probe_configured_mcp_servers(root_dir, files_map, timeout_sec=probe_timeout_sec)

    return analyze_workspace_files(
        workspace_label=root_dir.name or str(root_dir),
        files_map=files_map,
        model=get_model_profile(model_name),
        probed_mcp_tools=probed_tools,
        config=cfg,
    )


def list_mcp_servers(files_map: dict[str, str]) -> list[McpServerEntry]:
    """Every enabled MCP server defined in the workspace's agent config files."""
    entries: list[McpServerEntry] = []
    for rel_path in sorted(files_map):
        norm = rel_path.replace("\\", "/")
        if not is_mcp_config(norm):
            continue
        servers = parse_mcp_servers(norm, files_map[rel_path])
        if not servers:
            continue
        agents = mcp_config_agents(norm)
        for name, definition in servers.items():
            entries.append(McpServerEntry(norm, name, definition, agents))
    return entries


def analyze_workspace_files(
    *,
    workspace_label: str,
    files_map: dict[str, str],
    model: ModelProfile,
    probed_mcp_tools: dict[str, list[dict[str, Any]]] | None = None,
    config: TokflameConfig | None = None,
) -> ScanReport:
    """Core pure-function analyzer operating on normalized relative-path -> text mappings.

    Files that only an `@import` reaches (e.g. `docs/arch.md` named in CLAUDE.md) must be in
    `files_map` to be counted; `scan_workspace` reads them from disk.
    """
    probed = probed_mcp_tools or {}
    cfg = config or TokflameConfig()
    files = {
        p.replace("\\", "/"): text
        for p, text in files_map.items()
        if not cfg.path_ignored(p.replace("\\", "/"))
    }
    targets: list[RuleTargetText] = []
    ledger = _AgentLedger()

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

    # 1. Classify files into rules, skills / descriptions, and MCP tool snapshots
    snapshots: dict[str, list[dict[str, Any]]] = {}
    snapshot_paths: dict[str, str] = {}
    rule_nodes: dict[str, tuple[FlameNode, tuple[str, ...]]] = {}
    has_root_agents_md = "AGENTS.md" in files

    for norm in sorted(files):
        content = files[norm]
        rule_info = rule_file_info(norm)
        desc_info = description_file_info(norm)

        if _is_skill_file(norm):
            skill_node, skill_targets = _dissect_frontmatter_file(
                norm, content, model, label=f"skill:{_skill_name(norm)}", kind="skill", whole_file_fallback=True
            )
            skills_surface.children.append(skill_node)
            targets.extend(skill_targets)
            ledger.add(norm, skill_node.total_tokens, skill_agents(norm))
        elif desc_info is not None:
            kind, owners = desc_info
            stem = Path(norm).stem
            desc_node, desc_targets = _dissect_frontmatter_file(
                norm, content, model, label=f"{kind}:{stem}", kind=kind, whole_file_fallback=False
            )
            skills_surface.children.append(desc_node)
            targets.extend(desc_targets)
            ledger.add(norm, desc_node.total_tokens, owners)
        elif _is_mcp_tools_snapshot(norm):
            parsed = _try_parse_json(content)
            stem_name = Path(norm).stem.removesuffix(".mcp-tools").removesuffix(".tools")
            if isinstance(parsed, dict) and isinstance(parsed.get("tools"), list):
                srv_name = str(parsed.get("server") or stem_name)
                snapshots[srv_name] = [t for t in parsed["tools"] if isinstance(t, dict)]
                snapshot_paths[srv_name] = norm
            elif isinstance(parsed, list):
                snapshots[stem_name] = [t for t in parsed if isinstance(t, dict)]
                snapshot_paths[stem_name] = norm
        elif rule_info is not None and not is_mcp_config(norm):
            owners, eager = rule_info
            if norm == "CLAUDE.md" and not has_root_agents_md:
                owners = (*owners, "opencode")  # OpenCode falls back to CLAUDE.md
            rule_node = _dissect_markdown_rule_file(norm, content, model)
            activation = rule_activation(norm) if eager else ""
            if activation and not loads_at_session_start(activation, content):
                eager = False
                _make_lazy(rule_node)
                rule_node.meta["loaded"] = "when its frontmatter conditions match"
            elif not eager:
                _make_lazy(rule_node)
                rule_node.meta["loaded"] = "when the agent works in this folder"
            rule_node.meta["agents"] = sorted(owners)
            rules_surface.children.append(rule_node)
            targets.append(
                RuleTargetText(
                    location=norm,
                    category="rule_file",
                    text=content,
                    tokens=rule_node.total_tokens or rule_node.total_lazy_tokens,
                    meta={"lazy": not eager, "agents": sorted(owners)},
                )
            )
            if eager:
                ledger.add(norm, rule_node.total_tokens, owners)
                rule_nodes[norm] = (rule_node, owners)

    # 2. `@path` imports in CLAUDE.md / GEMINI.md: counted once, for the agents that load the importer
    imported_seen: set[str] = set()
    for norm, (rule_node, owners) in sorted(rule_nodes.items()):
        if Path(norm).name not in IMPORT_CAPABLE_NAMES:
            continue
        for imp_path, depth in _resolve_imports(norm, files):
            if imp_path in rule_nodes or imp_path in imported_seen:
                ledger.add(imp_path, 0, owners)
                rule_node.children.append(
                    FlameNode(
                        name=f"@{imp_path} (counted once)",
                        kind="import",
                        path=imp_path,
                        meta={"import": True, "depth": depth},
                    )
                )
                continue
            imported_seen.add(imp_path)
            imp_text = files[imp_path]
            imp_tokens = count_tokens(imp_text, model)
            ledger.add(imp_path, imp_tokens, owners)
            rule_node.children.append(
                FlameNode(
                    name=f"@{imp_path}",
                    kind="import",
                    self_tokens=imp_tokens,
                    path=imp_path,
                    meta={"import": True, "depth": depth},
                )
            )
            targets.append(
                RuleTargetText(
                    location=imp_path,
                    category="rule_file",
                    text=imp_text,
                    tokens=imp_tokens,
                    meta={"imported_by": norm, "agents": sorted(owners)},
                )
            )

    # 3. MCP servers from every agent's config, with live probes > inline tools > snapshots
    unmeasured: list[str] = []
    seen_servers: set[str] = set()
    # MCP schema tokens inside each agent's cold start that its tool search may load on demand
    deferrable: dict[str, int] = {}
    for entry in list_mcp_servers(files):
        srv_def = entry.definition
        seen_servers.add(entry.name)
        inline_tools = srv_def.get("tools")
        tools_list: list[dict[str, Any]] = []
        if entry.name in probed:
            tools_list = probed[entry.name]
        elif isinstance(inline_tools, list):
            tools_list = [t for t in inline_tools if isinstance(t, dict)]
        elif entry.name in snapshots:
            tools_list = snapshots[entry.name]

        srv_node, srv_targets = _dissect_mcp_server(
            server_name=entry.name,
            config_path=entry.config_path,
            server_def=srv_def,
            tools=tools_list,
            model=model,
        )
        srv_node.meta["agents"] = sorted(entry.agents) or [SHARED]
        mcp_surface.children.append(srv_node)
        targets.extend(srv_targets)
        targets.append(_server_config_target(entry.config_path, entry.name, srv_def))
        ledger.add(entry.location, srv_node.total_tokens, entry.agents)
        if srv_node.total_tokens:
            for agent in entry.agents:
                if defers_mcp_tools((agent,)):
                    deferrable[agent] = deferrable.get(agent, 0) + srv_node.total_tokens
        if srv_node.meta.get("unprobed") and not srv_node.meta.get("lazy"):
            unmeasured.append(entry.location)
            targets.append(
                RuleTargetText(
                    location=entry.location,
                    category="mcp_unmeasured",
                    text="",
                    tokens=0,
                    meta={"server_name": entry.name, "remote": is_remote_server(srv_def)},
                )
            )

    # Standalone tool-list snapshots count even when no committed config names the server
    for srv_name, tools_list in sorted(snapshots.items()):
        if srv_name in seen_servers:
            continue
        srv_node, srv_targets = _dissect_mcp_server(
            server_name=srv_name,
            config_path=snapshot_paths[srv_name],
            server_def={},
            tools=tools_list,
            model=model,
        )
        srv_node.meta["agents"] = [SHARED]
        mcp_surface.children.append(srv_node)
        targets.extend(srv_targets)
        ledger.add(f"{snapshot_paths[srv_name]}::{srv_name}", srv_node.total_tokens, ())

    root = FlameNode(
        name=workspace_label,
        kind="workspace",
        path=workspace_label,
        children=[s for s in (mcp_surface, rules_surface, skills_surface) if s.children or s.total_lazy_tokens > 0],
    )
    root.sort_descending()

    agent_totals = ledger.per_agent()
    cold_start = max(agent_totals.values()) if agent_totals else root.total_tokens
    all_findings = run_diagnostics(root, targets)
    diagnostics = [d for d in all_findings if not cfg.finding_ignored(d)]
    score, grade = compute_score_and_grade(cold_start, model.context_window, diagnostics)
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
        agent_cold_start=agent_totals,
        deferrable_mcp_tokens={a: t for a, t in deferrable.items() if a in agent_totals},
        unmeasured_mcp_servers=unmeasured,
        suppressed_count=len(all_findings) - len(diagnostics),
        config_source=cfg.source,
    )


def collect_workspace_files(root_dir: Path, config: TokflameConfig | None = None) -> dict[str, str]:
    """Read every agent-relevant file under `root_dir`, plus files reached by `@` imports."""
    cfg = config or TokflameConfig()
    collected: dict[str, str] = {}
    # Imports are resolved, so compare them with the resolved root: on macOS the temp folder
    # /var/... is really /private/var/..., and Windows may give a short 8.3 path
    real_root = root_dir.resolve()
    for current_root, dirs, files in os.walk(root_dir):
        dirs[:] = [d for d in sorted(dirs) if d not in _IGNORE_DIRS]
        rel_dir = Path(current_root).relative_to(root_dir)
        # Bound recursion depth to 5 levels so monorepos scan in milliseconds
        if len(rel_dir.parts) > 5:
            dirs[:] = []
            continue
        for fname in sorted(files):
            rel_path = (rel_dir / fname).as_posix() if rel_dir.parts else fname
            if _is_relevant_path(rel_path) and not cfg.path_ignored(rel_path):
                text = _read_text(Path(current_root) / fname)
                if text is not None:
                    collected[rel_path] = text

    # Follow `@path` imports breadth-first so imported files are analyzed like any other text
    queue = [p for p in sorted(collected) if Path(p).name in IMPORT_CAPABLE_NAMES]
    depth = {p: 0 for p in queue}
    while queue:
        importer = queue.pop(0)
        if depth[importer] >= _MAX_IMPORT_DEPTH:
            continue
        for rel in import_targets(importer, collected[importer]):
            if rel in collected or cfg.path_ignored(rel):
                continue
            full = (root_dir / rel).resolve()
            if not full.is_relative_to(real_root) or not full.is_file():
                continue
            text = _read_text(full)
            if text is None:
                continue
            collected[rel] = text
            depth[rel] = depth[importer] + 1
            queue.append(rel)
    return collected


def _read_text(path: Path) -> str | None:
    try:
        if path.stat().st_size > _MAX_FILE_BYTES:
            return None
        # utf-8-sig strips a BOM (common on Windows) that breaks JSON and frontmatter parsing
        return path.read_text(encoding="utf-8-sig", errors="replace")
    except OSError:
        return None


def _resolve_imports(importer: str, files: dict[str, str]) -> list[tuple[str, int]]:
    """Imported paths (depth-first, depth >= 1) that exist in `files`, without cycles."""
    found: list[tuple[str, int]] = []
    seen = {importer}

    def walk(path: str, depth: int) -> None:
        if depth > _MAX_IMPORT_DEPTH:
            return
        for rel in import_targets(path, files[path]):
            if rel in seen or rel not in files:
                continue
            seen.add(rel)
            found.append((rel, depth))
            walk(rel, depth + 1)

    walk(importer, 1)
    return found


def _is_relevant_path(rel_path: str) -> bool:
    return (
        rule_file_info(rel_path) is not None
        or description_file_info(rel_path) is not None
        or _is_skill_file(rel_path)
        or is_mcp_config(rel_path)
        or _is_mcp_tools_snapshot(rel_path)
    )


def _is_skill_file(norm_path: str) -> bool:
    return norm_path.endswith("/SKILL.md") or norm_path == "SKILL.md"


def _skill_name(norm_path: str) -> str:
    parts = Path(norm_path).parts
    return parts[-2] if len(parts) >= 2 else "skill"


def _is_mcp_tools_snapshot(norm_path: str) -> bool:
    return (
        norm_path.endswith((".mcp-tools.json", ".tools.json"))
        or (norm_path.startswith(".tokflame/mcp/")
        and norm_path.endswith(".json"))
    )


def _make_lazy(node: FlameNode) -> None:
    node.lazy_tokens += node.self_tokens
    node.self_tokens = 0
    for child in node.children:
        _make_lazy(child)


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


def _dissect_frontmatter_file(
    norm_path: str,
    content: str,
    model: ModelProfile,
    *,
    label: str,
    kind: str,
    whole_file_fallback: bool,
) -> tuple[FlameNode, list[RuleTargetText]]:
    """Frontmatter is listed on every turn; the body loads only when the skill/agent/command runs."""
    targets: list[RuleTargetText] = []
    fm_match = _FRONTMATTER_RE.match(content)
    name = label.split(":", 1)[-1]

    if fm_match is None and whole_file_fallback:
        # Missing frontmatter: entire file risks eager loading
        tok = count_tokens(content, model)
        node = FlameNode(
            name=label,
            kind=kind,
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

    if fm_match is None:
        # Subagents / commands without frontmatter: the first line serves as the description
        first_line = next((ln for ln in content.splitlines() if ln.strip()), "")
        cut = content.find(first_line) + len(first_line)
        frontmatter_raw, body_raw = first_line, content[cut:]
        fm_line_offset = content.count("\n", 0, max(0, cut - len(first_line)))
        body_line_offset = content.count("\n", 0, cut)
    else:
        frontmatter_raw, body_raw = fm_match.group(1), fm_match.group(2)
        fm_line_offset = content.count("\n", 0, fm_match.start(1))
        body_line_offset = content.count("\n", 0, fm_match.start(2))
    eager_tok = count_tokens(frontmatter_raw, model)
    lazy_tok = count_tokens(body_raw, model)
    node = FlameNode(
        name=label,
        kind=kind,
        self_tokens=eager_tok,
        lazy_tokens=lazy_tok,
        path=norm_path,
        meta={"has_frontmatter": fm_match is not None, "lazy_body_tokens": lazy_tok},
    )
    targets.append(
        RuleTargetText(
            location=norm_path,
            category="skill_frontmatter",
            text=frontmatter_raw,
            tokens=eager_tok,
            meta={"skill_name": name},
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
                meta={"skill_name": name},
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
        # Configured but never measured: its schemas are unknown, so it counts 0 and TF008 says so
        return (
            FlameNode(
                name=f"mcp:{server_name} (not measured)",
                kind="mcp_server",
                path=f"{config_path}::{server_name}",
                meta={"unprobed": True, "lazy": is_lazy, "server_name": server_name},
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
        meta={"tool_count": len(tool_nodes), "lazy": is_lazy, "server_name": server_name},
        children=tool_nodes,
    )
    return server_node, targets


def _server_config_target(cfg_path: str, srv_name: str, srv_def: dict[str, Any]) -> RuleTargetText:
    """Launch definition of one configured MCP server, for runtime-duplication checks (TF007)."""
    raw_args = srv_def.get("args")
    args = [str(a) for a in raw_args] if isinstance(raw_args, list) else []
    transport = "http" if is_remote_server(srv_def) else ("stdio" if "command" in srv_def else "unknown")
    # Inline tools are checked as their own targets; leave them out so one problem is reported once
    launch_def = {k: v for k, v in srv_def.items() if k != "tools"}
    return RuleTargetText(
        location=f"{cfg_path}::{srv_name}",
        category="mcp_server_config",
        text=json.dumps(launch_def, ensure_ascii=False),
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
    """Spawn configured stdio MCP servers (`--probe-mcp`) and read their `tools/list`."""
    from tokflame.probe import probe_server  # probe imports this module

    probed: dict[str, list[dict[str, Any]]] = {}
    for entry in list_mcp_servers(files_map):
        cmd = entry.launch_command()
        if cmd is None or entry.name in probed:
            continue
        result = probe_server(
            cmd,
            name=entry.name,
            timeout_sec=timeout_sec,
            env=entry.launch_env(),
            cwd=root_dir,
        )
        if result.ok:
            probed[entry.name] = result.raw_tools
    return probed
