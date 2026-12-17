"""Prompt-cache rebuilds in a real Claude Code session, request by request.

Claude Code writes one JSONL transcript per session under ~/.claude/projects/. Each API
response carries the provider's own usage numbers: uncached input, tokens read from the
prompt cache and tokens written to it. When a request reads far less from the cache than the
previous request sent, the cached prefix was lost and had to be written again. This module
finds those requests, says the most likely reason from what the transcript shows, and prices
the extra cost of writing the prefix again instead of reading it.

Only the main transcript is read: subagents run their own conversations with their own caches.
Codex logs are not covered: OpenAI reports cached input but no cache writes, so a rebuild cannot
be told apart from a prefix that was never cached.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import datetime
from itertools import pairwise
from pathlib import Path
from typing import Any

from tokflame.models import ModelProfile

# Anthropic's prompt cache lives 5 minutes by default, or 1 hour when written with the 1h TTL.
_TTL_5M_SECONDS = 5 * 60
_TTL_1H_SECONDS = 60 * 60
# Below this many tokens a cache write is noise (Anthropic's minimum cacheable prompt is 1,024
# tokens for most models).
_MIN_REBUILD_TOKENS = 1_024
# A request is a rebuild when it reads less than this share of what it could have read.
_REBUILD_READ_SHARE = 0.5
_WRITE_5M_MULTIPLIER = 1.25
_WRITE_1H_MULTIPLIER = 2.0


@dataclass(frozen=True, slots=True)
class RequestUsage:
    """Provider-reported usage of one API request in a session transcript."""

    index: int
    timestamp: str
    model: str
    input_tokens: int
    cache_read_tokens: int
    cache_write_tokens: int
    cache_write_1h_tokens: int
    compacted_before: bool

    @property
    def prompt_tokens(self) -> int:
        return self.input_tokens + self.cache_read_tokens + self.cache_write_tokens


@dataclass(frozen=True, slots=True)
class CacheRebuild:
    """One request that wrote again a prefix the previous request had cached."""

    request: RequestUsage
    gap_seconds: float | None
    lost_tokens: int
    reason: str
    extra_cost_usd: float

    def to_dict(self) -> dict[str, Any]:
        r = self.request
        return {
            "request_index": r.index,
            "timestamp": r.timestamp,
            "model": r.model,
            "gap_seconds": None if self.gap_seconds is None else round(self.gap_seconds, 1),
            "prompt_tokens": r.prompt_tokens,
            "cache_read_tokens": r.cache_read_tokens,
            "cache_write_tokens": r.cache_write_tokens,
            "lost_tokens": self.lost_tokens,
            "reason": self.reason,
            "extra_cost_usd": round(self.extra_cost_usd, 4),
        }


@dataclass(frozen=True, slots=True)
class RebuildTimeline:
    """All requests of a session and the cache rebuilds found among them."""

    requests: list[RequestUsage]
    rebuilds: list[CacheRebuild]

    @property
    def extra_cost_usd(self) -> float:
        return sum(r.extra_cost_usd for r in self.rebuilds)

    def to_dict(self) -> dict[str, Any]:
        return {
            "requests": len(self.requests),
            "rebuild_count": len(self.rebuilds),
            "rebuild_extra_cost_usd": round(self.extra_cost_usd, 4),
            "rebuilds": [r.to_dict() for r in self.rebuilds],
        }


def _as_int(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        return 0
    return max(0, value)


def _iter_records(path: Path) -> Iterator[dict[str, Any]]:
    with path.open("r", encoding="utf-8-sig", errors="replace") as handle:
        for raw in handle:
            line = raw.strip()
            if not line:
                continue
            try:
                parsed: object = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(parsed, dict):
                yield parsed


def _is_compaction(record: dict[str, Any]) -> bool:
    # Claude Code marks /compact (manual or automatic) with a compact_boundary system record and
    # a user record flagged isCompactSummary.
    return record.get("subtype") == "compact_boundary" or record.get("isCompactSummary") is True


def read_claude_requests(path: Path) -> list[RequestUsage]:
    """Per-request usage from a Claude Code main transcript, in order, one entry per API call."""
    out: list[RequestUsage] = []
    seen: set[str] = set()
    compacted = False
    for record in _iter_records(path):
        if _is_compaction(record):
            compacted = True
            continue
        if record.get("type") != "assistant":
            continue
        message = record.get("message")
        if not isinstance(message, dict):
            continue
        usage = message.get("usage")
        if not isinstance(usage, dict):
            continue
        msg_id = message.get("id")
        if isinstance(msg_id, str) and msg_id:
            # One API response is logged as several assistant records sharing id and usage.
            if msg_id in seen:
                continue
            seen.add(msg_id)
        model = message.get("model")
        if not isinstance(model, str) or model == "<synthetic>":
            continue
        cache_write = _as_int(usage.get("cache_creation_input_tokens"))
        creation = usage.get("cache_creation")
        write_1h = (
            _as_int(creation.get("ephemeral_1h_input_tokens")) if isinstance(creation, dict) else 0
        )
        ts = record.get("timestamp")
        out.append(
            RequestUsage(
                index=len(out) + 1,
                timestamp=ts if isinstance(ts, str) else "",
                model=model,
                input_tokens=_as_int(usage.get("input_tokens")),
                cache_read_tokens=_as_int(usage.get("cache_read_input_tokens")),
                cache_write_tokens=cache_write,
                cache_write_1h_tokens=min(write_1h, cache_write),
                compacted_before=compacted,
            )
        )
        compacted = False
    return out


def _parse_ts(value: str) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def _format_gap(seconds: float) -> str:
    if seconds < 60:
        return f"{seconds:.0f}s"
    minutes, secs = divmod(int(seconds), 60)
    if minutes < 60:
        return f"{minutes}m{secs:02d}s"
    hours, minutes = divmod(minutes, 60)
    return f"{hours}h{minutes:02d}m"


def _gap_seconds(prev_ts: str, cur_ts: str) -> float | None:
    t_prev, t_cur = _parse_ts(prev_ts), _parse_ts(cur_ts)
    if t_prev is None or t_cur is None:
        return None
    prev_aware = t_prev.tzinfo is not None and t_prev.tzinfo.utcoffset(t_prev) is not None
    cur_aware = t_cur.tzinfo is not None and t_cur.tzinfo.utcoffset(t_cur) is not None
    if prev_aware != cur_aware:
        return None
    gap = (t_cur - t_prev).total_seconds()
    return None if gap < 0 else gap


def _reason(
    prev: RequestUsage,
    cur: RequestUsage,
    gap: float | None,
    ttl_seconds: int = _TTL_5M_SECONDS,
) -> str:
    if gap is not None and gap > ttl_seconds:
        return f"cache expired: idle {_format_gap(gap)} (TTL {ttl_seconds // 60}m)"
    if cur.model != prev.model:
        return f"model switched: {prev.model} -> {cur.model}"
    if cur.compacted_before:
        return "conversation compacted"
    if cur.cache_read_tokens > 0:
        return f"prefix changed after the first {cur.cache_read_tokens:,} tokens"
    return "whole prefix written again (tool list, system prompt, effort level or fast mode changed)"


def find_rebuilds(
    requests: list[RequestUsage],
    resolve: Callable[[str], ModelProfile],
) -> RebuildTimeline:
    """Find requests that wrote again a prefix the previous request had cached."""
    rebuilds: list[CacheRebuild] = []
    ttl_1h = False
    for prev, cur in pairwise(requests):
        if prev.cache_write_1h_tokens > 0:
            ttl_1h = True
        elif prev.cache_write_tokens > 0:
            ttl_1h = False
        could_read = min(prev.cache_read_tokens + prev.cache_write_tokens, cur.prompt_tokens)
        lost = could_read - cur.cache_read_tokens
        if (
            cur.cache_write_tokens < _MIN_REBUILD_TOKENS
            or lost < _MIN_REBUILD_TOKENS
            or cur.cache_read_tokens >= _REBUILD_READ_SHARE * could_read
        ):
            continue
        lost = min(lost, cur.cache_write_tokens)
        gap = _gap_seconds(prev.timestamp, cur.timestamp)
        ttl_seconds = _TTL_1H_SECONDS if ttl_1h else _TTL_5M_SECONDS
        profile = resolve(cur.model)
        multiplier = _WRITE_1H_MULTIPLIER if cur.cache_write_1h_tokens else _WRITE_5M_MULTIPLIER
        per_token = (
            profile.uncached_input_usd_per_m * multiplier - profile.cached_input_usd_per_m
        ) / 1_000_000.0
        rebuilds.append(
            CacheRebuild(
                request=cur,
                gap_seconds=gap,
                lost_tokens=lost,
                reason=_reason(prev, cur, gap, ttl_seconds),
                extra_cost_usd=lost * per_token,
            )
        )
    return RebuildTimeline(requests=requests, rebuilds=rebuilds)


def render_rebuilds_text(timeline: RebuildTimeline, *, session_cost_usd: float) -> str:
    """Plain-text table of cache rebuilds for `trace --latest`."""
    n = len(timeline.rebuilds)
    if n == 0:
        return (
            f"Cache rebuilds:  none in {len(timeline.requests):,} requests "
            "(main transcript; subagents keep their own caches)"
        )
    share = (
        f" ({timeline.extra_cost_usd / session_cost_usd:.0%} of the session cost)"
        if session_cost_usd > 0
        else ""
    )
    lines = [
        f"Cache rebuilds:  {n} in {len(timeline.requests):,} requests, "
        f"~${timeline.extra_cost_usd:.4f} extra{share}",
        "",
    ]
    headers = ("REQ", "TIME", "GAP", "LOST TOK", "EXTRA", "REASON")
    rows = [
        (
            str(r.request.index),
            r.request.timestamp[11:19]
            if len(r.request.timestamp) >= 19
            else r.request.timestamp or "-",
            _format_gap(r.gap_seconds) if r.gap_seconds is not None else "-",
            f"{r.lost_tokens:,}",
            f"${r.extra_cost_usd:.4f}",
            r.reason,
        )
        for r in timeline.rebuilds
    ]
    widths = [max(len(h), *(len(row[i]) for row in rows)) for i, h in enumerate(headers)]
    right = {0, 2, 3, 4}

    def fmt(cells: tuple[str, ...]) -> str:
        return "  ".join(
            c.rjust(widths[i]) if i in right else c.ljust(widths[i]) for i, c in enumerate(cells)
        ).rstrip()

    lines.append("  " + fmt(headers))
    lines.extend("  " + fmt(row) for row in rows)
    lines.append("")
    lines.append(
        "  LOST TOK: prefix tokens the previous request had cached that this one wrote again. "
        "EXTRA: their write price minus the cache-read price."
    )
    return "\n".join(lines)
