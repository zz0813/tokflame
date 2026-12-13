"""Core typed data models for tokflame reports, flame trees, and cache simulations."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any


class Severity(StrEnum):
    """Diagnostic severity levels aligned with CI & SARIF reporting."""

    ERROR = "error"
    WARNING = "warning"
    INFO = "info"


@dataclass(frozen=True, slots=True)
class ModelProfile:
    """Context window limits and USD per-1M-token pricing for an agent model."""

    name: str
    context_window: int
    uncached_input_usd_per_m: float
    cached_input_usd_per_m: float
    output_usd_per_m: float
    chars_per_token_prose: float = 3.95
    chars_per_token_code: float = 3.25
    long_prompt_threshold: int = 0
    long_uncached_input_usd_per_m: float = 0.0
    long_cached_input_usd_per_m: float = 0.0
    long_output_usd_per_m: float = 0.0


@dataclass(slots=True)
class FlameNode:
    """Hierarchical node in a context-window icicle/flamegraph tree."""

    name: str
    kind: str
    self_tokens: int = 0
    lazy_tokens: int = 0
    path: str = ""
    meta: dict[str, Any] = field(default_factory=dict)
    children: list[FlameNode] = field(default_factory=list)

    @property
    def total_tokens(self) -> int:
        """Total eager cold-start tokens carried by this node and its descendants."""
        return self.self_tokens + sum(child.total_tokens for child in self.children)

    @property
    def total_lazy_tokens(self) -> int:
        """On-demand (progressive disclosure) tokens below this node."""
        return self.lazy_tokens + sum(child.total_lazy_tokens for child in self.children)

    def sort_descending(self) -> None:
        """Recursively sort children by eager token weight descending, then name."""
        for child in self.children:
            child.sort_descending()
        self.children.sort(key=lambda n: (-n.total_tokens, -n.total_lazy_tokens, n.name))

    def to_dict(self) -> dict[str, Any]:
        """Serialize to JSON-ready dictionary."""
        return {
            "name": self.name,
            "kind": self.kind,
            "tokens": self.total_tokens,
            "self_tokens": self.self_tokens,
            "lazy_tokens": self.total_lazy_tokens,
            "path": self.path,
            "meta": self.meta,
            "children": [child.to_dict() for child in self.children],
        }


@dataclass(frozen=True, slots=True)
class Diagnostic:
    """Actionable context-efficiency or MCP security finding."""

    rule_id: str
    severity: Severity
    title: str
    message: str
    location: str
    wasted_tokens: int = 0
    remediation: str = ""
    line: int = 1

    def to_dict(self) -> dict[str, Any]:
        return {
            "rule_id": self.rule_id,
            "severity": self.severity.value,
            "title": self.title,
            "message": self.message,
            "location": self.location,
            "line": self.line,
            "wasted_tokens": self.wasted_tokens,
            "remediation": self.remediation,
        }


@dataclass(slots=True)
class ScanReport:
    """Complete cold-start context profile of a repository or workspace."""

    workspace: str
    model: ModelProfile
    root: FlameNode
    diagnostics: list[Diagnostic]
    score: int
    grade: str
    tokenizer_backend: str
    surface_totals: dict[str, int] = field(default_factory=dict)
    # Eager tokens each detected agent loads at session start; empty when no agent was recognized
    agent_cold_start: dict[str, int] = field(default_factory=dict)
    # Part of an agent's cold start that is MCP schemas its tool search may load only on demand
    deferrable_mcp_tokens: dict[str, int] = field(default_factory=dict)
    unmeasured_mcp_servers: list[str] = field(default_factory=list)
    suppressed_count: int = 0
    config_source: str = ""

    @property
    def cold_start_tokens(self) -> int:
        """Heaviest single agent session; agents never load each other's files."""
        if self.agent_cold_start:
            return max(self.agent_cold_start.values())
        return self.root.total_tokens

    @property
    def workspace_total_tokens(self) -> int:
        """Every eager item in the workspace summed across all agents."""
        return self.root.total_tokens

    @property
    def lazy_pool_tokens(self) -> int:
        return self.root.total_lazy_tokens

    @property
    def context_utilization_pct(self) -> float:
        if self.model.context_window <= 0:
            return 0.0
        return round((self.cold_start_tokens / self.model.context_window) * 100.0, 2)

    @property
    def reclaimable_tokens(self) -> int:
        return min(self.cold_start_tokens, sum(d.wasted_tokens for d in self.diagnostics))

    def _uncached_100_turn_usd(self, tokens: int) -> float:
        return round((tokens * 100 / 1_000_000.0) * self.model.uncached_input_usd_per_m, 4)

    def _cached_100_turn_usd(self, tokens: int) -> float:
        first = (tokens / 1_000_000.0) * self.model.uncached_input_usd_per_m
        rest = (tokens * 99 / 1_000_000.0) * self.model.cached_input_usd_per_m
        return round(first + rest, 4)

    @property
    def cold_cost_per_100_turns_usd(self) -> float:
        """Cost of re-sending the whole cold-start prefix on 100 turns with no prompt cache."""
        return self._uncached_100_turn_usd(self.cold_start_tokens)

    @property
    def cached_cost_per_100_turns_usd(self) -> float:
        """Same prefix, written once and read from the prompt cache on the other 99 turns."""
        return self._cached_100_turn_usd(self.cold_start_tokens)

    @property
    def reclaimable_uncached_100_turn_usd(self) -> float:
        """What the reclaimable tokens alone cost over 100 turns with no prompt cache."""
        return self._uncached_100_turn_usd(self.reclaimable_tokens)

    @property
    def reclaimable_cached_100_turn_usd(self) -> float:
        return self._cached_100_turn_usd(self.reclaimable_tokens)

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": "1.0",
            "report_type": "scan",
            "workspace": self.workspace,
            "tokenizer_backend": self.tokenizer_backend,
            "model": {
                "name": self.model.name,
                "context_window": self.model.context_window,
                "uncached_input_usd_per_m": self.model.uncached_input_usd_per_m,
                "cached_input_usd_per_m": self.model.cached_input_usd_per_m,
            },
            "summary": {
                "cold_start_tokens": self.cold_start_tokens,
                "lazy_pool_tokens": self.lazy_pool_tokens,
                "context_utilization_pct": self.context_utilization_pct,
                "reclaimable_tokens": self.reclaimable_tokens,
                "score": self.score,
                "grade": self.grade,
                "uncached_100_turn_usd": self.cold_cost_per_100_turns_usd,
                "cached_100_turn_usd": self.cached_cost_per_100_turns_usd,
                "reclaimable_uncached_100_turn_usd": self.reclaimable_uncached_100_turn_usd,
                "reclaimable_cached_100_turn_usd": self.reclaimable_cached_100_turn_usd,
                "surface_totals": self.surface_totals,
                "workspace_total_tokens": self.workspace_total_tokens,
                "agent_cold_start_tokens": self.agent_cold_start,
                "agent_deferrable_mcp_tokens": self.deferrable_mcp_tokens,
                "unmeasured_mcp_servers": self.unmeasured_mcp_servers,
                "suppressed_findings": self.suppressed_count,
                "config_source": self.config_source,
            },
            "diagnostics": [d.to_dict() for d in self.diagnostics],
            "tree": self.root.to_dict(),
        }


@dataclass(frozen=True, slots=True)
class CacheBustEvent:
    """Pinpointed prefix KV-cache invalidation or sudden context cliff between turns."""

    turn_index: int
    bust_offset_tokens: int
    invalidated_tokens: int
    reason_code: str
    summary: str
    avoidable_cost_usd: float
    remediation: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "turn_index": self.turn_index,
            "bust_offset_tokens": self.bust_offset_tokens,
            "invalidated_tokens": self.invalidated_tokens,
            "reason_code": self.reason_code,
            "summary": self.summary,
            "avoidable_cost_usd": round(self.avoidable_cost_usd, 6),
            "remediation": self.remediation,
        }


@dataclass(frozen=True, slots=True)
class TurnCacheMetrics:
    """Per-turn context occupancy and prefix KV-cache retention metrics."""

    turn_index: int
    label: str
    total_prompt_tokens: int
    cached_prefix_tokens: int
    uncached_prompt_tokens: int
    output_tokens: int
    cache_hit_pct: float
    turn_cost_usd: float
    dominant_addition: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "turn_index": self.turn_index,
            "label": self.label,
            "total_prompt_tokens": self.total_prompt_tokens,
            "cached_prefix_tokens": self.cached_prefix_tokens,
            "uncached_prompt_tokens": self.uncached_prompt_tokens,
            "output_tokens": self.output_tokens,
            "cache_hit_pct": round(self.cache_hit_pct, 2),
            "turn_cost_usd": round(self.turn_cost_usd, 6),
            "dominant_addition": self.dominant_addition,
        }


@dataclass(slots=True)
class TraceReport:
    """Multi-turn session transcript and prompt-cache simulation report."""

    source: str
    model: ModelProfile
    turns: list[TurnCacheMetrics]
    busts: list[CacheBustEvent]
    root: FlameNode
    score: int
    grade: str

    @property
    def total_prompt_tokens(self) -> int:
        return sum(t.total_prompt_tokens for t in self.turns)

    @property
    def total_cached_tokens(self) -> int:
        return sum(t.cached_prefix_tokens for t in self.turns)

    @property
    def overall_cache_hit_pct(self) -> float:
        eligible = sum(t.total_prompt_tokens for t in self.turns[1:])
        if eligible <= 0:
            return 100.0
        cached = sum(t.cached_prefix_tokens for t in self.turns[1:])
        return round((cached / eligible) * 100.0, 2)

    @property
    def peak_context_tokens(self) -> int:
        return max((t.total_prompt_tokens for t in self.turns), default=0)

    @property
    def total_cost_usd(self) -> float:
        return round(sum(t.turn_cost_usd for t in self.turns), 4)

    @property
    def avoidable_bust_cost_usd(self) -> float:
        return round(sum(b.avoidable_cost_usd for b in self.busts), 4)

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": "1.0",
            "report_type": "trace",
            "source": self.source,
            "model": {
                "name": self.model.name,
                "context_window": self.model.context_window,
            },
            "summary": {
                "turn_count": len(self.turns),
                "total_prompt_tokens": self.total_prompt_tokens,
                "total_cached_tokens": self.total_cached_tokens,
                "overall_cache_hit_pct": self.overall_cache_hit_pct,
                "peak_context_tokens": self.peak_context_tokens,
                "peak_utilization_pct": round(
                    (self.peak_context_tokens / max(1, self.model.context_window)) * 100.0, 2
                ),
                "total_cost_usd": self.total_cost_usd,
                "avoidable_bust_cost_usd": self.avoidable_bust_cost_usd,
                "bust_count": len(self.busts),
                "score": self.score,
                "grade": self.grade,
            },
            "turns": [t.to_dict() for t in self.turns],
            "busts": [b.to_dict() for b in self.busts],
            "tree": self.root.to_dict(),
        }


@dataclass(frozen=True, slots=True)
class DiffEntry:
    """Per-node or per-surface token delta between two scan snapshots."""

    key: str
    kind: str
    before_tokens: int
    after_tokens: int

    @property
    def delta_tokens(self) -> int:
        return self.after_tokens - self.before_tokens

    def to_dict(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "kind": self.kind,
            "before_tokens": self.before_tokens,
            "after_tokens": self.after_tokens,
            "delta_tokens": self.delta_tokens,
        }


@dataclass(slots=True)
class DiffReport:
    """Before/after cold-start budget comparison for pull-request regression checks."""

    base_label: str
    head_label: str
    before_cold_tokens: int
    after_cold_tokens: int
    before_score: int
    after_score: int
    entries: list[DiffEntry]

    @property
    def delta_cold_tokens(self) -> int:
        return self.after_cold_tokens - self.before_cold_tokens

    @property
    def delta_score(self) -> int:
        return self.after_score - self.before_score

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": "1.0",
            "report_type": "diff",
            "base": self.base_label,
            "head": self.head_label,
            "before_cold_tokens": self.before_cold_tokens,
            "after_cold_tokens": self.after_cold_tokens,
            "delta_cold_tokens": self.delta_cold_tokens,
            "before_score": self.before_score,
            "after_score": self.after_score,
            "delta_score": self.delta_score,
            "entries": [e.to_dict() for e in self.entries],
        }
