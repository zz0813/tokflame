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

import contextlib
import difflib
import os
import posixpath
import re
import stat
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from tokflame.agents import (
    IMPORT_CAPABLE_NAMES,
    loads_at_session_start,
    rule_activation,
    rule_file_info,
)
from tokflame.models import FlameNode
from tokflame.rules.tf002_duplicate_rule_files import MIN_OVERLAP, word_shingles

CANONICAL = "AGENTS.md"
IMPORT_LINE = "@AGENTS.md"
_HEADING_RE = re.compile(r"^\s{0,3}#{1,6}\s")
_FENCE_OPEN_RE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
_YAML_KEY_RE = re.compile(r"^[A-Za-z_][\w-]*[ \t]*:")
_YAML_LINE_RE = re.compile(r"^(?:[A-Za-z_][\w-]*[ \t]*:.*|[ \t]+\S.*|-(?:[ \t].*)?)$")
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


def _import_line(path: str) -> str:
    return "@" + posixpath.relpath(CANONICAL, posixpath.dirname(path) or ".")


def _is_eager_rule_file(path: str, content: str) -> bool:
    info = rule_file_info(path)
    if info is None or not info[1]:
        return False
    activation = rule_activation(path)
    return not activation or loads_at_session_start(activation, content)


def _split_frontmatter(text: str) -> tuple[list[str], list[str]]:
    """Split a leading `--- ... ---` YAML frontmatter block from the remaining lines."""
    lines = text.splitlines()
    if len(lines) < 2 or lines[0].rstrip(" \t") != "---":
        return [], lines
    for idx in range(1, len(lines)):
        if lines[idx].rstrip(" \t") == "---":
            non_empty = [ln for ln in lines[1:idx] if ln.strip()]
            block = [ln for ln in non_empty if not ln.lstrip(" \t").startswith("#")]
            # A Markdown horizontal rule at the top is not frontmatter: only treat the block as
            # YAML when it is empty or comments only, or opens with a `key:` line and every line
            # looks like YAML.
            if (
                not block
                or (_YAML_KEY_RE.match(block[0]) and all(_YAML_LINE_RE.match(ln) for ln in block))
            ):
                return lines[: idx + 1], lines[idx + 1 :]
            return [], lines
    return [], lines


def _match_fence_open(line: str) -> tuple[str, int] | None:
    match = _FENCE_OPEN_RE.match(line)
    if match is None:
        return None
    fence, info = match.group(1), match.group(2)
    fence_char = fence[0]
    if fence_char == "`" and "`" in info:
        return None
    return fence_char, len(fence)


def _is_fence_close(line: str, fence_char: str, fence_len: int) -> bool:
    stripped_left = line.lstrip(" ")
    if len(line) - len(stripped_left) > 3:
        return False
    rest = stripped_left.rstrip(" \t")
    return len(rest) >= fence_len and set(rest) == {fence_char}


def _unique_body_lines(
    body_lines: list[str],
    known: set[str],
    import_line: str,
) -> list[str]:
    out: list[str] = []
    pending_heading: str | None = None
    idx = 0
    total = len(body_lines)
    while idx < total:
        raw = body_lines[idx]
        line = raw.rstrip()
        fence = _match_fence_open(line)
        if fence is not None:
            fence_char, fence_len = fence
            block = [line]
            idx += 1
            closed = False
            while idx < total:
                block_line = body_lines[idx].rstrip()
                block.append(block_line)
                idx += 1
                if _is_fence_close(block_line, fence_char, fence_len):
                    closed = True
                    break
            inner = block[1:-1] if closed else block[1:]
            inner_non_blank = [ln for ln in inner if ln.strip()]
            if inner_non_blank and all(_normalize(ln) in known for ln in inner_non_blank):
                continue
            if pending_heading is not None:
                if out:
                    out.append("")
                if not pending_heading.lstrip().startswith("# "):
                    out.append(pending_heading)
                    out.append("")
                pending_heading = None
            out.extend(block)
            continue

        idx += 1
        if not line.strip():
            continue
        if _HEADING_RE.match(line):
            pending_heading = line
            continue
        if _normalize(line) in known or line.strip() == import_line:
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


def _unique_lines(
    text: str,
    canonical: str,
    *,
    import_line: str = IMPORT_LINE,
) -> list[str]:
    """Lines of `text` that `canonical` doesn't have, with the headings they sit under.

    Leading YAML frontmatter is preserved verbatim at the start; fenced code blocks are
    handled as atomic units; top-level (`# `) headings are dropped.
    """
    frontmatter, body_lines = _split_frontmatter(text)
    known = {_normalize(line) for line in canonical.splitlines() if line.strip()}
    body = _unique_body_lines(body_lines, known, import_line)
    if frontmatter and body:
        return [*frontmatter, "", *body]
    if frontmatter:
        return list(frontmatter)
    return body


def _count_own(lines: list[str]) -> int:
    count = 0
    fence: tuple[str, int] | None = None
    for line in lines:
        if fence is not None:
            if _is_fence_close(line, fence[0], fence[1]):
                fence = None
            elif line.strip():
                count += 1
            continue
        opened = _match_fence_open(line)
        if opened is not None:
            fence = opened
            continue
        if line.strip() and not _HEADING_RE.match(line):
            count += 1
    return count


def _agents_reading_canonical() -> frozenset[str]:
    info = rule_file_info(CANONICAL)
    return frozenset(info[0]) if info else frozenset()


def plan_agents_md_fixes(files: dict[str, str]) -> FixPlan:
    """Proposed edits for root rule files that repeat AGENTS.md."""
    plan = FixPlan()
    canonical = files.get(CANONICAL)
    root_rules = sorted(p for p, text in files.items() if _is_eager_rule_file(p, text))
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

    known = {_normalize(line) for line in canonical.splitlines() if line.strip()}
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
        import_line = _import_line(path)
        frontmatter, body_lines = _split_frontmatter(content)
        unique_body = _unique_body_lines(body_lines, known, import_line)
        name = path.rsplit("/", 1)[-1]
        if name in IMPORT_CAPABLE_NAMES:
            body_text = "\n".join(body_lines).strip()
            if body_text.startswith(import_line) and not unique_body:
                continue
            body: list[str] = []
            if frontmatter:
                body.extend(frontmatter)
                body.append("")
            body.append(import_line)
            if unique_body:
                body.extend(["", *unique_body])
            after = "\n".join(body) + "\n"
            if after == content:
                continue
            own = _count_own(unique_body)
            plan.edits.append(
                FileEdit(
                    path,
                    content,
                    after,
                    f"shares {overlap:.0%} with AGENTS.md; import it"
                    + (f" and keep the {own} lines AGENTS.md lacks" if own else ""),
                )
            )
        elif agents and set(agents) <= readers_of_canonical:
            if unique_body:
                kept = [*frontmatter, "", *unique_body] if frontmatter else unique_body
                after = "\n".join(kept) + "\n"
                if after == content:
                    continue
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


def _is_symlink_or_junction(path: Path) -> bool:
    if path.is_symlink():
        return True
    is_junction = getattr(path, "is_junction", None)
    if callable(is_junction) and bool(is_junction()):
        return True
    mount_tag: int = getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", 0)
    symlink_tag: int = getattr(stat, "IO_REPARSE_TAG_SYMLINK", 0)
    if mount_tag or symlink_tag:
        try:
            reparse_tag: int = getattr(os.lstat(path), "st_reparse_tag", 0)
        except OSError:
            return False
        return reparse_tag != 0 and reparse_tag in (mount_tag, symlink_tag)
    return False


def traverses_link(base: Path, edit_path: str) -> bool:
    """True when `edit_path` (relative to `base`) is, or sits under, a symlink or junction."""
    cur = base
    for part in Path(edit_path).parts:
        cur = cur / part
        if _is_symlink_or_junction(cur):
            return True
    return False


def _validate_target(base: Path, real_base: Path, edit_path: str) -> Path:
    """The file an edit points at; refuses symlinks on the way and anything outside `base`."""
    target = base / edit_path
    if traverses_link(base, edit_path):
        raise RuntimeError(f"{edit_path} is or traverses a symlink; refusing to modify")
    resolved = target.resolve()
    if not resolved.is_relative_to(real_base) or resolved == real_base:
        raise RuntimeError(f"{edit_path} resolves outside {base}; refusing to modify")
    return target


def apply_edits(base: Path, edits: list[FileEdit]) -> list[str]:
    """Write the edits under `base`; returns the paths changed."""
    real_base = base.resolve()
    prepared: list[tuple[Path, FileEdit, bool, bool]] = []
    for edit in edits:
        target = _validate_target(base, real_base, edit.path)
        if not os.access(target, os.W_OK):
            raise RuntimeError(f"{edit.path} is read-only; refusing to modify")
        raw = target.read_bytes()
        has_bom = raw.startswith(b"\xef\xbb\xbf")
        has_crlf = raw.count(b"\r\n") * 2 > raw.count(b"\n")  # mostly CRLF: keep it that way
        try:
            decoded = raw.decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            raise RuntimeError(f"{edit.path} is not valid UTF-8; refusing to overwrite") from exc
        normalized = decoded.replace("\r\n", "\n").replace("\r", "\n")
        if normalized != edit.before and decoded != edit.before:
            raise RuntimeError(f"{edit.path} changed since it was read; run `tokflame fix` again")
        prepared.append((target, edit, has_bom, has_crlf))

    changed: list[str] = []
    for target, edit, has_bom, has_crlf in prepared:
        if edit.after is None:
            target.unlink()
        else:
            out_text = edit.after
            if has_crlf:
                out_text = out_text.replace("\n", "\r\n")
            encoding = "utf-8-sig" if has_bom else "utf-8"
            # Replace the file instead of writing through it: a hard link to AGENTS.md would
            # otherwise be overwritten too, and an interrupted write can't leave a cut-off file.
            # mkstemp opens the new file with O_EXCL, so a planted `.tokflame-tmp` link is never followed.
            fd, tmp_name = tempfile.mkstemp(
                dir=target.parent, prefix=f".{target.name}.", suffix=".tokflame-tmp"
            )
            tmp = Path(tmp_name)
            try:
                with os.fdopen(fd, "wb") as handle:
                    handle.write(out_text.encode(encoding))
                with contextlib.suppress(OSError):
                    os.chmod(tmp, stat.S_IMODE(target.lstat().st_mode))
                os.replace(tmp, target)
            finally:
                tmp.unlink(missing_ok=True)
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
