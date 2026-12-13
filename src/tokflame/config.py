"""Project configuration (`.tokflame.toml` or `[tool.tokflame]` in pyproject.toml).

Example `.tokflame.toml`::

    [ignore]
    rules = ["TF004"]                 # drop these rules everywhere
    paths = ["docs/examples/**"]      # never scan files matching these globs

    [[ignore.finding]]                # drop one rule for matching files only
    rule = "TF006"
    path = "SECURITY.md"
"""

from __future__ import annotations

import fnmatch
import re
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from tokflame.models import Diagnostic

CONFIG_FILENAME = ".tokflame.toml"
KNOWN_RULES: frozenset[str] = frozenset(f"TF00{i}" for i in range(1, 9))

_IGNORE_KEYS = frozenset({"rules", "paths", "finding"})
_FINDING_KEYS = frozenset({"rule", "path"})


class ConfigError(ValueError):
    """Raised when a tokflame configuration file cannot be read or is invalid."""


@dataclass(frozen=True, slots=True)
class TokflameConfig:
    """Parsed ignore settings. An empty config ignores nothing."""

    ignore_rules: frozenset[str] = frozenset()
    ignore_paths: tuple[str, ...] = ()
    ignore_findings: tuple[tuple[str, str], ...] = ()
    source: str = ""

    def path_ignored(self, rel_path: str) -> bool:
        """True when a workspace-relative file should not be scanned at all."""
        return any(_glob_match(rel_path, pattern) for pattern in self.ignore_paths)

    def finding_ignored(self, diag: Diagnostic) -> bool:
        """True when a finding is switched off by `rules` or a matching `[[ignore.finding]]`."""
        if diag.rule_id in self.ignore_rules:
            return True
        files = _location_files(diag.location)
        return any(
            rule == diag.rule_id and any(_glob_match(f, pattern) for f in files)
            for rule, pattern in self.ignore_findings
        )


def load_config(root_dir: Path, explicit: Path | None = None) -> TokflameConfig:
    """Read `.tokflame.toml`, else `[tool.tokflame]` from pyproject.toml, else return an empty config."""
    if explicit is not None:
        return _parse_file(explicit, label=str(explicit), pyproject=explicit.name == "pyproject.toml")
    own = root_dir / CONFIG_FILENAME
    if own.is_file():
        return _parse_file(own, label=CONFIG_FILENAME, pyproject=False)
    pyproject = root_dir / "pyproject.toml"
    if pyproject.is_file():
        cfg = _parse_file(pyproject, label="pyproject.toml", pyproject=True)
        if cfg.source:
            return cfg
    return TokflameConfig()


def _parse_file(path: Path, *, label: str, pyproject: bool) -> TokflameConfig:
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8-sig"))
    except OSError as exc:
        raise ConfigError(f"{label}: cannot read file ({exc})") from exc
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"{label}: invalid TOML ({exc})") from exc
    if pyproject:
        tool = data.get("tool")
        section = tool.get("tokflame") if isinstance(tool, dict) else None
        if section is None:
            return TokflameConfig()
        return parse_config(section, label=f"{label} [tool.tokflame]", source=label)
    return parse_config(data, label=label, source=label)


def parse_config(data: Any, *, label: str = "config", source: str = "") -> TokflameConfig:
    """Validate an already-decoded config table."""
    if not isinstance(data, dict):
        raise ConfigError(f"{label}: expected a table")
    unknown = set(data) - {"ignore"}
    if unknown:
        raise ConfigError(f"{label}: unknown key(s) {', '.join(sorted(unknown))}; only [ignore] is supported")
    ignore = data.get("ignore", {})
    if not isinstance(ignore, dict):
        raise ConfigError(f"{label}: [ignore] must be a table")
    unknown = set(ignore) - _IGNORE_KEYS
    if unknown:
        raise ConfigError(
            f"{label}: unknown key(s) in [ignore]: {', '.join(sorted(unknown))} "
            f"(allowed: rules, paths, [[ignore.finding]])"
        )

    rules = _string_list(ignore.get("rules", []), f"{label}: ignore.rules")
    for rule in rules:
        _check_rule(rule, f"{label}: ignore.rules")
    paths = _string_list(ignore.get("paths", []), f"{label}: ignore.paths")

    raw_findings = ignore.get("finding", [])
    if not isinstance(raw_findings, list):
        raise ConfigError(f"{label}: [[ignore.finding]] must be an array of tables")
    findings: list[tuple[str, str]] = []
    for idx, entry in enumerate(raw_findings, start=1):
        where = f"{label}: ignore.finding #{idx}"
        if not isinstance(entry, dict):
            raise ConfigError(f"{where} must be a table")
        unknown = set(entry) - _FINDING_KEYS
        if unknown:
            raise ConfigError(f"{where}: unknown key(s) {', '.join(sorted(unknown))} (allowed: rule, path)")
        rule_id, glob = entry.get("rule"), entry.get("path")
        if not isinstance(rule_id, str) or not isinstance(glob, str) or not glob:
            raise ConfigError(f"{where} needs both `rule` and `path` as strings")
        _check_rule(rule_id, where)
        findings.append((rule_id, glob))

    return TokflameConfig(
        ignore_rules=frozenset(rules),
        ignore_paths=tuple(paths),
        ignore_findings=tuple(findings),
        source=source,
    )


def _string_list(value: Any, where: str) -> list[str]:
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise ConfigError(f"{where} must be a list of strings")
    return list(value)


def _check_rule(rule: str, where: str) -> None:
    if rule not in KNOWN_RULES:
        raise ConfigError(f"{where}: unknown rule {rule!r} (known: {', '.join(sorted(KNOWN_RULES))})")


def _location_files(location: str) -> list[str]:
    """File paths inside a finding location such as `a.md <-> b.md` or `.mcp.json::srv/tool`."""
    return [part.split("::", 1)[0].strip() for part in location.split("<->")]


def _glob_match(rel_path: str, pattern: str) -> bool:
    """Glob on posix paths; `*` and `**` both cross folders, a trailing `/**` also matches the folder."""
    norm = rel_path.replace("\\", "/").removeprefix("./")
    pat = pattern.replace("\\", "/").removeprefix("./")
    if fnmatch.fnmatchcase(norm, pat):
        return True
    if pat.endswith("/**") and (norm == pat[:-3] or norm.startswith(pat[:-2])):
        return True
    return bool(re.fullmatch(r"[^*?\[]+", pat)) and norm.startswith(pat.rstrip("/") + "/")
