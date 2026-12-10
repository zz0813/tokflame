"""Discovery, parsing, and plain-text rendering of real agent session usage logs."""

from __future__ import annotations

import json
import os
import re
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from tokflame.models import ModelProfile

_NON_ALNUM_RE = re.compile(r"[^A-Za-z0-9]")
_CACHE_WRITE_5M_MULTIPLIER = 1.25
_CACHE_WRITE_1H_MULTIPLIER = 2.0
_TOKENS_PER_MILLION = 1_000_000.0
_VALID_AGENTS: frozenset[str] = frozenset({"auto", "claude-code", "codex"})


@dataclass(slots=True)
class SessionUsage:
    """Measured token usage and metadata extracted from an agent session log."""

    agent: str
    path: str
    session_id: str
    cwd: str = ""
    model: str = ""
    started: str = ""
    ended: str = ""
    requests: int = 0
    input_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    cache_write_1h_tokens: int = 0
    output_tokens: int = 0
    subagent_files: int = 0

    @property
    def prompt_tokens(self) -> int:
        """Total prompt tokens (uncached input + cache read + cache write)."""
        return self.input_tokens + self.cache_read_tokens + self.cache_write_tokens

    @property
    def cache_hit_pct(self) -> float:
        """Percentage of prompt tokens served from cache, rounded to 2 decimals."""
        prompt = self.prompt_tokens
        if prompt <= 0:
            return 0.0
        return round(self.cache_read_tokens / prompt * 100.0, 2)

    def cost_usd(self, profile: ModelProfile) -> float:
        """Estimated USD cost (5-minute cache writes at 1.25x, 1-hour writes at 2x)."""
        write_1h = min(max(0, self.cache_write_1h_tokens), max(0, self.cache_write_tokens))
        write_5m = max(0, self.cache_write_tokens - write_1h)
        total = (
            self.input_tokens * profile.uncached_input_usd_per_m
            + self.cache_read_tokens * profile.cached_input_usd_per_m
            + write_5m * profile.uncached_input_usd_per_m * _CACHE_WRITE_5M_MULTIPLIER
            + write_1h * profile.uncached_input_usd_per_m * _CACHE_WRITE_1H_MULTIPLIER
            + self.output_tokens * profile.output_usd_per_m
        ) / _TOKENS_PER_MILLION
        return round(total, 4)

    def to_dict(self, profile: ModelProfile | None = None) -> dict[str, Any]:
        """Serialize usage fields plus derived metrics (and cost if profile given)."""
        data: dict[str, Any] = {
            "agent": self.agent,
            "path": self.path,
            "session_id": self.session_id,
            "cwd": self.cwd,
            "model": self.model,
            "started": self.started,
            "ended": self.ended,
            "requests": self.requests,
            "input_tokens": self.input_tokens,
            "cache_read_tokens": self.cache_read_tokens,
            "cache_write_tokens": self.cache_write_tokens,
            "cache_write_1h_tokens": self.cache_write_1h_tokens,
            "output_tokens": self.output_tokens,
            "subagent_files": self.subagent_files,
            "prompt_tokens": self.prompt_tokens,
            "cache_hit_pct": self.cache_hit_pct,
        }
        if profile is not None:
            data["cost_usd"] = self.cost_usd(profile)
            data["pricing_profile"] = profile.name
        return data


def _as_int(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        return 0
    return value if value > 0 else 0


def _normalize_cwd(cwd: str) -> str:
    return os.path.normcase(os.path.normpath(cwd))


def _validate_agent(agent: str) -> None:
    if agent not in _VALID_AGENTS:
        raise ValueError(f"Unsupported agent {agent!r}; expected one of auto, claude-code, codex")


def _iter_jsonl_dicts(path: Path) -> Iterator[dict[str, Any]]:
    # Stream line-by-line so message content never accumulates in memory.
    with path.open("r", encoding="utf-8", errors="replace") as handle:
        for raw_line in handle:
            line = raw_line.strip()
            if not line:
                continue
            try:
                parsed: object = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(parsed, dict):
                yield parsed


def _update_time_bounds(record: dict[str, Any], started: str, ended: str) -> tuple[str, str]:
    ts = record.get("timestamp")
    if isinstance(ts, str) and ts:
        if not started or ts < started:
            started = ts
        if not ended or ts > ended:
            ended = ts
    return started, ended


def _safe_mtime(path: Path) -> float | None:
    try:
        return path.stat().st_mtime
    except OSError:
        return None


def _read_codex_cwd(path: Path) -> str | None:
    try:
        for record in _iter_jsonl_dicts(path):
            if record.get("type") == "session_meta":
                payload = record.get("payload")
                if isinstance(payload, dict):
                    rec_cwd = payload.get("cwd")
                    if isinstance(rec_cwd, str):
                        return rec_cwd
                return None
    except OSError:
        return None
    return None


def claude_project_key(cwd: str) -> str:
    """Convert a working directory path into Claude Code's project directory key."""
    return _NON_ALNUM_RE.sub("-", cwd)


def parse_claude_session(path: Path) -> SessionUsage:
    """Parse a Claude Code JSONL transcript and any sibling subagent transcripts."""
    subagents_dir = path.with_suffix("") / "subagents"
    subagent_paths: list[Path] = []
    if subagents_dir.is_dir():
        subagent_paths = sorted(p for p in subagents_dir.glob("*.jsonl") if p.is_file())

    cwd = ""
    main_model = ""
    subagent_model = ""
    started = ""
    ended = ""
    requests = 0
    input_tokens = 0
    cache_read_tokens = 0
    cache_write_tokens = 0
    cache_write_1h_tokens = 0
    output_tokens = 0
    seen_ids: set[str] = set()

    for is_main, file_path in [(True, path), *((False, p) for p in subagent_paths)]:
        for record in _iter_jsonl_dicts(file_path):
            started, ended = _update_time_bounds(record, started, ended)

            rec_cwd = record.get("cwd")
            if not cwd and isinstance(rec_cwd, str) and rec_cwd:
                cwd = rec_cwd

            if record.get("type") != "assistant":
                continue
            message = record.get("message")
            if not isinstance(message, dict):
                continue

            rec_model = message.get("model")
            if isinstance(rec_model, str) and rec_model and rec_model != "<synthetic>":
                if is_main:
                    main_model = rec_model
                else:
                    subagent_model = rec_model

            usage = message.get("usage")
            if not isinstance(usage, dict):
                continue

            # One API response emits multiple assistant blocks sharing message.id and usage.
            msg_id = message.get("id")
            if isinstance(msg_id, str) and msg_id:
                if msg_id in seen_ids:
                    continue
                seen_ids.add(msg_id)

            requests += 1
            input_tokens += _as_int(usage.get("input_tokens"))
            cache_read_tokens += _as_int(usage.get("cache_read_input_tokens"))
            cache_write = _as_int(usage.get("cache_creation_input_tokens"))
            cache_creation = usage.get("cache_creation")
            write_1h = (
                _as_int(cache_creation.get("ephemeral_1h_input_tokens"))
                if isinstance(cache_creation, dict)
                else 0
            )
            cache_write_tokens += cache_write
            cache_write_1h_tokens += min(write_1h, cache_write)
            output_tokens += _as_int(usage.get("output_tokens"))

    return SessionUsage(
        agent="claude-code",
        path=str(path),
        session_id=path.stem,
        cwd=cwd,
        model=main_model or subagent_model,
        started=started,
        ended=ended,
        requests=requests,
        input_tokens=input_tokens,
        cache_read_tokens=cache_read_tokens,
        cache_write_tokens=cache_write_tokens,
        cache_write_1h_tokens=cache_write_1h_tokens,
        output_tokens=output_tokens,
        subagent_files=len(subagent_paths),
    )


def parse_codex_session(path: Path) -> SessionUsage:
    """Parse a Codex rollout JSONL log into cumulative SessionUsage totals."""
    session_id = path.stem
    cwd = ""
    model = ""
    started = ""
    ended = ""
    requests = 0
    last_key: tuple[int, int, int, int, int, int] | None = None
    last_usage: tuple[int, int, int, int] | None = None

    for record in _iter_jsonl_dicts(path):
        started, ended = _update_time_bounds(record, started, ended)

        rec_type = record.get("type")
        payload = record.get("payload")
        if not isinstance(payload, dict):
            continue

        if rec_type == "session_meta":
            meta_id = payload.get("id")
            if isinstance(meta_id, str) and meta_id:
                session_id = meta_id
            meta_cwd = payload.get("cwd")
            if isinstance(meta_cwd, str) and meta_cwd:
                cwd = meta_cwd
        elif rec_type == "turn_context":
            turn_model = payload.get("model")
            if isinstance(turn_model, str) and turn_model:
                model = turn_model
        elif rec_type == "event_msg" and payload.get("type") == "token_count":
            info = payload.get("info")
            if not isinstance(info, dict):
                continue
            total = info.get("total_token_usage")
            if not isinstance(total, dict):
                continue

            raw_in = _as_int(total.get("input_tokens"))
            cached = _as_int(total.get("cached_input_tokens"))
            cache_write = _as_int(total.get("cache_write_input_tokens"))
            output = _as_int(total.get("output_tokens"))
            reasoning = _as_int(total.get("reasoning_output_tokens"))
            total_tok = _as_int(total.get("total_tokens"))

            # Codex re-emits unchanged total_token_usage snapshots between API calls.
            key = (raw_in, cached, cache_write, output, reasoning, total_tok)
            if key != last_key:
                requests += 1
                last_key = key

            # Codex input_tokens includes cached_input_tokens; reasoning is inside output_tokens.
            last_usage = (max(0, raw_in - cached), cached, cache_write, output)

    if last_usage is not None:
        input_tokens, cache_read_tokens, cache_write_tokens, output_tokens = last_usage
    else:
        input_tokens = cache_read_tokens = cache_write_tokens = output_tokens = 0

    return SessionUsage(
        agent="codex",
        path=str(path),
        session_id=session_id,
        cwd=cwd,
        model=model,
        started=started,
        ended=ended,
        requests=requests,
        input_tokens=input_tokens,
        cache_read_tokens=cache_read_tokens,
        cache_write_tokens=cache_write_tokens,
        cache_write_1h_tokens=0,
        output_tokens=output_tokens,
        subagent_files=0,
    )


def find_sessions(
    cwd: str, *, home: Path, agent: str = "auto", limit: int = 10
) -> list[tuple[str, Path]]:
    """Find newest-first (agent, path) session logs matching cwd under home."""
    _validate_agent(agent)
    if limit <= 0:
        return []

    found: list[tuple[float, str, Path]] = []

    if agent in ("auto", "claude-code"):
        projects_dir = home / ".claude" / "projects"
        if projects_dir.is_dir():
            target_key = claude_project_key(cwd).lower()
            try:
                entries = list(projects_dir.iterdir())
            except OSError:
                entries = []
            for entry in entries:
                if not entry.is_dir() or entry.name.lower() != target_key:
                    continue
                for candidate in entry.glob("*.jsonl"):
                    if not candidate.is_file():
                        continue
                    mtime = _safe_mtime(candidate)
                    if mtime is not None:
                        found.append((mtime, "claude-code", candidate))

    if agent in ("auto", "codex"):
        codex_dir = home / ".codex" / "sessions"
        if codex_dir.is_dir():
            codex_candidates: list[tuple[float, Path]] = []
            for candidate in codex_dir.rglob("rollout-*.jsonl"):
                if not candidate.is_file():
                    continue
                mtime = _safe_mtime(candidate)
                if mtime is not None:
                    codex_candidates.append((mtime, candidate))
            codex_candidates.sort(key=lambda item: (item[0], str(item[1])), reverse=True)

            target_cwd = _normalize_cwd(cwd)
            matched_codex = 0
            for mtime, candidate in codex_candidates:
                rec_cwd = _read_codex_cwd(candidate)
                if rec_cwd is not None and _normalize_cwd(rec_cwd) == target_cwd:
                    found.append((mtime, "codex", candidate))
                    matched_codex += 1
                    if matched_codex >= limit:
                        break

    found.sort(key=lambda item: (item[0], str(item[2])), reverse=True)
    return [(item_agent, item_path) for _, item_agent, item_path in found[:limit]]


def searched_locations(cwd: str, *, home: Path, agent: str = "auto") -> list[str]:
    """Return human-readable paths/globs inspected by find_sessions."""
    _validate_agent(agent)
    locations: list[str] = []
    if agent in ("auto", "claude-code"):
        locations.append(str(home / ".claude" / "projects" / claude_project_key(cwd) / "*.jsonl"))
    if agent in ("auto", "codex"):
        locations.append(str(home / ".codex" / "sessions" / "**" / "rollout-*.jsonl"))
    return locations


def load_session(agent: str, path: Path) -> SessionUsage:
    """Dispatch session parsing to the parser matching agent."""
    if agent == "claude-code":
        return parse_claude_session(path)
    if agent == "codex":
        return parse_codex_session(path)
    raise ValueError(f"Unsupported agent {agent!r}; expected claude-code or codex")


def render_session_text(usage: SessionUsage, profile: ModelProfile) -> str:
    """Render a plain-text summary block for one measured session."""
    if usage.started and usage.ended:
        time_range = (
            usage.started if usage.started == usage.ended else f"{usage.started} .. {usage.ended}"
        )
    else:
        time_range = usage.started or usage.ended or "(unknown)"

    requests_str = f"{usage.requests:,}"
    if usage.subagent_files > 0:
        noun = "transcript" if usage.subagent_files == 1 else "transcripts"
        requests_str = f"{requests_str} (+{usage.subagent_files} subagent {noun})"

    cache_write_str = (
        f"{usage.cache_write_tokens:,} (1h: {usage.cache_write_1h_tokens:,})"
        if usage.cache_write_1h_tokens > 0
        else f"{usage.cache_write_tokens:,}"
    )
    prompt_str = (
        f"{usage.prompt_tokens:,} "
        f"(uncached: {usage.input_tokens:,}, "
        f"cache read: {usage.cache_read_tokens:,}, "
        f"cache write: {cache_write_str})"
    )

    lines = [
        f"Session Usage ({usage.agent})",
        f"  Session ID:      {usage.session_id}",
        f"  Path:            {usage.path}",
        f"  Model:           {usage.model or '(unknown)'}",
        f"  Pricing profile: {profile.name}",
        f"  Time range:      {time_range}",
        f"  Requests:        {requests_str}",
        f"  Prompt tokens:   {prompt_str}",
        f"  Output tokens:   {usage.output_tokens:,}",
        f"  Cache hit rate:  {usage.cache_hit_pct:.2f}%",
        f"  Estimated cost:  ${usage.cost_usd(profile):.4f}",
    ]
    return "\n".join(lines)


def render_session_list_text(rows: list[tuple[SessionUsage, ModelProfile]]) -> str:
    """Render a plain-text table of recent sessions."""
    if not rows:
        return "No sessions found."

    headers = ("ENDED", "AGENT", "REQS", "PROMPT TOK", "HIT %", "COST", "SESSION")
    right_align = {2, 3, 4, 5}
    table_rows: list[tuple[str, ...]] = [
        (
            usage.ended[:16] if usage.ended else "-",
            usage.agent,
            f"{usage.requests:,}",
            f"{usage.prompt_tokens:,}",
            f"{usage.cache_hit_pct:.2f}%",
            f"${usage.cost_usd(profile):.4f}",
            usage.session_id[:8],
        )
        for usage, profile in rows
    ]

    widths = [
        max(len(headers[i]), *(len(row[i]) for row in table_rows)) for i in range(len(headers))
    ]

    def _fmt(cells: tuple[str, ...]) -> str:
        parts = [
            cells[i].rjust(widths[i]) if i in right_align else cells[i].ljust(widths[i])
            for i in range(len(cells))
        ]
        return "  ".join(parts).rstrip()

    sep = "  ".join("-" * width for width in widths)
    lines = [_fmt(headers), sep, *(_fmt(row) for row in table_rows)]
    return "\n".join(lines)
