"""`tokflame fix`: proposed edits that remove duplicated agent instructions.

Today it does one thing: make AGENTS.md the single source of instructions. When CLAUDE.md or
GEMINI.md repeats AGENTS.md, it proposes replacing the repeated lines with a one-line
`@AGENTS.md` import and keeping only the lines AGENTS.md doesn't have. When a file read by an
agent that already reads AGENTS.md (Cursor's .cursorrules, Copilot's instructions) repeats it,
it proposes removing the repeated lines, or the whole file when nothing else is left.

Nothing is written unless the caller asks (`--write`); by default the edits are shown as a
unified diff. MCP servers are not rewritten: their tool lists come from the server, so the
report lists the heaviest tools to disable or load lazily, with no automatic edit.
"""

from __future__ import annotations

import difflib
import re
from dataclasses import dataclass, field
from pathlib import Path

from tokflame.agents import IMPORT_CAPABLE_NAMES, rule_file_info
from tokflame.models import FlameNode
from tokflame.rules.tf002_duplicate_rule_files import MIN_OVERLAP, word_shingles

CANONICAL = "AGENTS.md"
IMPORT_LINE = "@AGENTS.md"
_HEADING_RE = re.compile(r"^\s{0,3}#{1,6}\s")
_MCP_TOP_TOOLS = 5


@dataclass(frozen=True, slots=True)
class FileEdit:
    """One proposed change: new content for a file, or None to delete it."""

    path: str
    before: str
    after: str | None
    reason: str

    def diff(self) -> str:
        after_lines = [] if self.after is None else self.after.splitlines(keepends=True)
        lines = difflib.unified_diff(
            self.before.splitlines(keepends=True),
            after_lines,
            fromfile=f"a/{self.path}",
            tofile="/dev/null" if self.after is None else f"b/{self.path}",
        )
        out = "".join(lines)
        return out if out.endswith("\n") else out + "\n"


@dataclass(slots=True)
class FixPlan:
    """Edits to apply plus notes on what was found but not edited."""

    edits: list[FileEdit] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


def _normalize(line: str) -> str:
    return " ".join(line.strip().lstrip("-*+").split()).lower()


def _overlap(a: str, b: str) -> float:
    sa, sb = word_shingles(a), word_shingles(b)
    if not sa or not sb:
        return 0.0
    return len(sa & sb) / len(sa | sb)


def _unique_lines(text: str, canonical: str) -> list[str]:
    """Lines of `text` that `canonical` doesn't have, with the headings they sit under.

    Top-level (`# `) headings are dropped: the file's title goes away with the import.
    """
    known = {_normalize(line) for line in canonical.splitlines() if line.strip()}
    out: list[str] = []
    pending_heading: str | None = None
    for raw in text.splitlines():
        line = raw.rstrip()
        if not line.strip():
            continue
        if _HEADING_RE.match(line):
            pending_heading = line
            continue
        if _normalize(line) in known or line.strip() == IMPORT_LINE:
            continue
        if pending_heading is not None:
            if out:
                out.append("")
            if not pending_heading.lstrip().startswith("# "):
                out.append(pending_heading)
                out.append("")
            pending_heading = None
        out.append(line)
    return out


def _count_own(lines: list[str]) -> int:
    return sum(1 for line in lines if line.strip() and not _HEADING_RE.match(line))


def _agents_reading_canonical() -> frozenset[str]:
    info = rule_file_info(CANONICAL)
    return frozenset(info[0]) if info else frozenset()


def plan_agents_md_fixes(files: dict[str, str]) -> FixPlan:
    """Proposed edits for root rule files that repeat AGENTS.md."""
    plan = FixPlan()
    canonical = files.get(CANONICAL)
    root_rules = sorted(p for p in files if (info := rule_file_info(p)) is not None and info[1])
    if canonical is None:
        dup_pairs = [
            (a, b)
            for i, a in enumerate(root_rules)
            for b in root_rules[i + 1 :]
            if _overlap(files[a], files[b]) >= MIN_OVERLAP
        ]
        if dup_pairs:
            names = ", ".join(f"{a} and {b}" for a, b in dup_pairs)
            plan.notes.append(
                f"{names} repeat each other, but there is no AGENTS.md to point them at. Move the "
                "shared part into AGENTS.md and run `tokflame fix` again."
            )
        return plan

    readers_of_canonical = _agents_reading_canonical()
    for path in root_rules:
        if path == CANONICAL:
            continue
        info = rule_file_info(path)
        assert info is not None
        agents = info[0]
        content = files[path]
        overlap = _overlap(content, canonical)
        if overlap < MIN_OVERLAP:
            continue
        unique = _unique_lines(content, canonical)
        name = path.rsplit("/", 1)[-1]
        if name in IMPORT_CAPABLE_NAMES:
            if content.strip().startswith(IMPORT_LINE) and not unique:
                continue
            body = [IMPORT_LINE]
            if unique:
                body += ["", *unique]
            after = "\n".join(body) + "\n"
            plan.edits.append(
                FileEdit(
                    path,
                    content,
                    after,
                    f"shares {overlap:.0%} with AGENTS.md; import it"
                    + (f" and keep the {own} lines AGENTS.md lacks" if (own := _count_own(unique)) else ""),
                )
            )
        elif agents and set(agents) <= readers_of_canonical:
            if unique:
                after = "\n".join(unique) + "\n"
                reason = (
                    f"{', '.join(agents)} already read AGENTS.md; remove the lines repeated from it"
                )
            else:
                after = None
                reason = f"{', '.join(agents)} already read AGENTS.md, and nothing else is left in it"
            plan.edits.append(FileEdit(path, content, after, reason))
        else:
            plan.notes.append(
                f"{path} shares {overlap:.0%} with AGENTS.md, but {', '.join(agents) or 'its agent'} "
                "neither reads AGENTS.md nor supports `@` imports; keep the two in sync by hand "
                "or with a symlink."
            )
    return plan


def mcp_notes(root: FlameNode, *, min_tokens: int) -> list[str]:
    """One note per heavy MCP server naming its most expensive tools."""
    notes: list[str] = []
    for surface in root.children:
        if surface.meta.get("surface") != "mcp":
            continue
        for server in surface.children:
            if server.total_tokens < min_tokens:
                continue
            tools = sorted(server.children, key=lambda t: -t.total_tokens)[:_MCP_TOP_TOOLS]
            name = server.name.removeprefix("mcp:")
            listed = ", ".join(f"{t.name} ({t.total_tokens:,})" for t in tools)
            notes.append(
                f"MCP server '{name}' costs {server.total_tokens:,} tokens per session; "
                f"heaviest tools: {listed}. No automatic edit: disable unused tools in the server's "
                "own settings or turn on your agent's deferred tool loading."
            )
    return notes


def apply_edits(base: Path, edits: list[FileEdit]) -> list[str]:
    """Write the edits under `base`; returns the paths changed."""
    changed: list[str] = []
    for edit in edits:
        target = base / edit.path
        if target.read_text(encoding="utf-8") != edit.before:
            raise RuntimeError(f"{edit.path} changed since it was read; run `tokflame fix` again")
        if edit.after is None:
            target.unlink()
        else:
            target.write_text(edit.after, encoding="utf-8")
        changed.append(edit.path)
    return changed


def render_plan_text(plan: FixPlan, *, write: bool) -> str:
    if not plan.edits and not plan.notes:
        return "Nothing to fix: no rule file repeats AGENTS.md.\n"
    parts: list[str] = []
    for edit in plan.edits:
        verb = "Delete" if edit.after is None else "Edit"
        parts.append(f"# {verb} {edit.path}: {edit.reason}\n{edit.diff()}")
    for note in plan.notes:
        parts.append(f"# Note: {note}\n")
    if plan.edits:
        if write:
            parts.append(f"Applied {len(plan.edits)} edit(s).\n")
        else:
            parts.append(
                f"Dry run: {len(plan.edits)} edit(s) shown, nothing written. "
                "Run `tokflame fix --write` to apply them.\n"
            )
    return "\n".join(parts)


__all__ = [
    "FileEdit",
    "FixPlan",
    "apply_edits",
    "mcp_notes",
    "plan_agents_md_fixes",
    "render_plan_text",
]
