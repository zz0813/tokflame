"""TF007: stdio MCP servers that every agent session starts its own copy of."""

from __future__ import annotations

import re

from tokflame.models import Diagnostic, FlameNode, Severity
from tokflame.rules.base import Rule, RuleTargetText

_SHARED_BACKEND_MARKERS: tuple[str, ...] = (
    "--cdp-endpoint",
    "http://localhost",
    "http://127.0.0.1",
    "postgres://",
    "postgresql://",
    "mysql://",
    "mongodb://",
    "redis://",
)
_LAUNCHERS: frozenset[str] = frozenset({"npx", "uvx", "bunx"})
_MANY_STDIO_SERVERS = 5
_DUPLICATION_FIX = (
    "Run this server once as a shared HTTP/SSE server and point agents at its URL, "
    "or enable it only in projects that need it."
)


def _command_stem(command: str) -> str:
    base = re.split(r"[\\/]", command.strip())[-1].lower()
    return re.sub(r"\.(?:cmd|exe|bat)$", "", base)


def check(root: FlameNode, targets: list[RuleTargetText]) -> list[Diagnostic]:
    """TF007: stdio MCP servers that every agent session spawns its own copy of."""
    findings: list[Diagnostic] = []
    stdio_per_config: dict[str, int] = {}
    for target in targets:
        if target.category != "mcp_server_config" or target.meta.get("transport") != "stdio":
            continue
        cfg_path = target.location.split("::", 1)[0]
        stdio_per_config[cfg_path] = stdio_per_config.get(cfg_path, 0) + 1
        name = str(target.meta.get("server_name", ""))
        raw_args = target.meta.get("args")
        args = [str(a) for a in raw_args] if isinstance(raw_args, list) else []
        stem = _command_stem(str(target.meta.get("command", "")))
        joined = " ".join(args).lower()

        backend = next((m for m in _SHARED_BACKEND_MARKERS if m in joined), None)
        if backend is not None:
            message = (
                f"MCP server '{name}' connects to a shared backend ('{backend}'), yet every agent "
                f"session spawns its own stdio client process for it."
            )
        elif stem in _LAUNCHERS or (stem == "pnpm" and args[:1] == ["dlx"]):
            message = (
                f"MCP server '{name}' starts through the '{stem}' launcher, so every agent "
                f"session also pays for the launcher process tree on top of the server."
            )
        else:
            continue
        findings.append(
            Diagnostic(
                rule_id="TF007",
                severity=Severity.INFO,
                title="Per-Session MCP Process Duplication",
                message=message,
                location=target.location,
                remediation=_DUPLICATION_FIX,
            )
        )

    for cfg_path, count in sorted(stdio_per_config.items()):
        if count >= _MANY_STDIO_SERVERS:
            findings.append(
                Diagnostic(
                    rule_id="TF007",
                    severity=Severity.INFO,
                    title="Per-Session MCP Process Duplication",
                    message=(
                        f"'{cfg_path}' defines {count} stdio MCP servers; each agent session "
                        f"spawns {count} server processes (more with launchers)."
                    ),
                    location=cfg_path,
                    remediation=(
                        "Move rarely used servers to the projects that need them, and serve "
                        "heavy shared ones once over HTTP/SSE."
                    ),
                )
            )
    return findings


RULE = Rule("TF007", "MCP server process started again by every agent session", check)
