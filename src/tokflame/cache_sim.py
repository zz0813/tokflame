"""Deterministic multi-turn session parser and Longest-Common-Prefix KV-cache simulator."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from tokflame.diagnostics import score_to_grade
from tokflame.models import (
    CacheBustEvent,
    FlameNode,
    ModelProfile,
    TraceReport,
    TurnCacheMetrics,
)
from tokflame.tokenizer import DEFAULT_MODEL, count_tokens, get_model_profile

_BASE64_HEAVY_MARKERS: tuple[str, ...] = (
    "data:image/",
    "iVBORw0KGgo",
    "/9j/4AAQSkZJRg",
)


@dataclass(frozen=True, slots=True)
class PromptBlock:
    """Normalized atomic block in a turn's ordered LLM prompt prefix."""

    kind: str  # "system" | "tools" | "user" | "assistant" | "tool_result" | "image"
    label: str
    content: str
    tokens: int
    digest: str


def analyze_trace_file(
    trace_path: Path | str,
    *,
    model_name: str = DEFAULT_MODEL,
) -> TraceReport:
    """Load a JSONL session transcript file and simulate turn-by-turn prefix caching."""
    path = Path(trace_path)
    raw_lines = path.read_text(encoding="utf-8-sig", errors="replace").splitlines()
    return analyze_trace_lines(raw_lines, source_label=path.name, model=get_model_profile(model_name))


def analyze_trace_lines(
    lines: list[str],
    *,
    source_label: str,
    model: ModelProfile,
) -> TraceReport:
    """Parse JSONL transcript records and compute prefix KV-cache retention & busts."""
    records: list[dict[str, Any]] = []
    for line_no, raw in enumerate(lines, start=1):
        stripped = raw.strip()
        if not stripped:
            continue
        try:
            parsed = json.loads(stripped)
        except json.JSONDecodeError as exc:
            raise ValueError(f"line {line_no}: invalid JSON ({exc.msg})") from exc
        if isinstance(parsed, dict):
            records.append(parsed)

    turn_snapshots = _normalize_records_to_turns(records, model)
    if not turn_snapshots:
        empty_root = FlameNode(name=source_label, kind="trace")
        return TraceReport(
            source=source_label,
            model=model,
            turns=[],
            busts=[],
            root=empty_root,
            score=100,
            grade="A+",
        )

    turn_metrics: list[TurnCacheMetrics] = []
    busts: list[CacheBustEvent] = []
    prev_blocks: list[PromptBlock] = []
    prev_total_tokens = 0

    for idx, (turn_label, blocks, output_tokens) in enumerate(turn_snapshots, start=1):
        total_prompt = sum(b.tokens for b in blocks)

        if idx == 1:
            cached_tokens = 0
        else:
            cached_tokens, bust_event = _simulate_lcp_against_previous(
                turn_index=idx,
                prev_blocks=prev_blocks,
                curr_blocks=blocks,
                prev_total_tokens=prev_total_tokens,
                model=model,
            )
            if bust_event is not None:
                busts.append(bust_event)

        uncached_tokens = max(0, total_prompt - cached_tokens)

        # Also detect massive single-turn uncached tool/image cliffs (>= 22,000 tokens added in 1 turn)
        added_blocks = blocks[len(prev_blocks) :] if len(blocks) > len(prev_blocks) else blocks[-1:]
        dominant = max(added_blocks, key=lambda b: b.tokens) if added_blocks else None
        if idx > 1 and dominant is not None and dominant.tokens >= 22_000:
            is_image = dominant.kind == "image" or any(m in dominant.content for m in _BASE64_HEAVY_MARKERS)
            reason = "RAW_IMAGE_OR_BINARY_CLIFF" if is_image else "UNTRUNCATED_TOOL_OUTPUT_SPILL"
            avoidable_tokens = round(dominant.tokens * (0.92 if is_image else 0.85))
            avoidable_usd = (
                avoidable_tokens * max(1, len(turn_snapshots) - idx + 1) / 1_000_000.0
            ) * model.cached_input_usd_per_m + (
                avoidable_tokens / 1_000_000.0
            ) * model.uncached_input_usd_per_m
            busts.append(
                CacheBustEvent(
                    turn_index=idx,
                    bust_offset_tokens=max(0, total_prompt - dominant.tokens),
                    invalidated_tokens=avoidable_tokens,
                    reason_code=reason,
                    summary=(
                        f"Turn {idx} injected {dominant.tokens:,} uncached tokens via "
                        f"'{dominant.label}' ({reason.lower().replace('_', ' ')})."
                    ),
                    avoidable_cost_usd=avoidable_usd,
                    remediation=(
                        "Delegate bulk screenshot/OCR inspection to an isolated subagent returning "
                        "compact text."
                        if is_image
                        else "Cap tool stdout/search output with `maxChars` or spill large outputs to "
                        "disk and read bounded slices."
                    ),
                )
            )

        hit_pct = 0.0 if idx == 1 or total_prompt == 0 else (cached_tokens / total_prompt) * 100.0
        turn_usd = (
            (cached_tokens / 1_000_000.0) * model.cached_input_usd_per_m
            + (uncached_tokens / 1_000_000.0) * model.uncached_input_usd_per_m
            + (output_tokens / 1_000_000.0) * model.output_usd_per_m
        )

        turn_metrics.append(
            TurnCacheMetrics(
                turn_index=idx,
                label=turn_label,
                total_prompt_tokens=total_prompt,
                cached_prefix_tokens=cached_tokens,
                uncached_prompt_tokens=uncached_tokens,
                output_tokens=output_tokens,
                cache_hit_pct=hit_pct,
                turn_cost_usd=turn_usd,
                dominant_addition=f"{dominant.kind}:{dominant.label} (+{dominant.tokens:,} tok)"
                if dominant
                else "",
            )
        )

        prev_blocks = blocks
        prev_total_tokens = total_prompt

    flame_root = _build_trace_flame_tree(source_label, turn_snapshots[-1][1])
    score = _score_trace(turn_metrics, busts, model)
    return TraceReport(
        source=source_label,
        model=model,
        turns=turn_metrics,
        busts=busts,
        root=flame_root,
        score=score,
        grade=score_to_grade(score),
    )


def _make_block(kind: str, label: str, content: str, model: ModelProfile, explicit_tokens: int | None = None) -> PromptBlock:
    tok = explicit_tokens if explicit_tokens is not None and explicit_tokens > 0 else count_tokens(content, model)
    digest = hashlib.sha256(f"{kind}\0{content}".encode("utf-8", errors="replace")).hexdigest()[:16]
    return PromptBlock(kind=kind, label=label, content=content, tokens=tok, digest=digest)


def _normalize_records_to_turns(
    records: list[dict[str, Any]],
    model: ModelProfile,
) -> list[tuple[str, list[PromptBlock], int]]:
    """Support both full-turn snapshots (`segments` / `messages`) and incremental event JSONL logs."""
    if not records:
        return []

    # Format A: Explicit per-turn request snapshots (`segments` or OpenAI/Anthropic `messages`)
    if "segments" in records[0] or "messages" in records[0]:
        turns: list[tuple[str, list[PromptBlock], int]] = []
        for idx, rec in enumerate(records, start=1):
            label = str(rec.get("label") or rec.get("turn_id") or f"Turn {idx}")
            out_tok = int(rec.get("output_tokens", 180))
            blocks: list[PromptBlock] = []

            if isinstance(rec.get("segments"), list):
                for seg in rec["segments"]:
                    if not isinstance(seg, dict):
                        continue
                    blocks.append(
                        _make_block(
                            kind=str(seg.get("kind", "user")),
                            label=str(seg.get("name") or seg.get("label") or seg.get("kind", "block")),
                            content=str(seg.get("content", "")),
                            model=model,
                            explicit_tokens=int(seg["tokens"]) if "tokens" in seg else None,
                        )
                    )
            else:
                if "system" in rec:
                    sys_raw = rec["system"]
                    sys_txt = sys_raw if isinstance(sys_raw, str) else json.dumps(sys_raw, ensure_ascii=False)
                    blocks.append(_make_block("system", "system_prompt", sys_txt, model))
                if isinstance(rec.get("tools"), list):
                    tools_names = ",".join(
                        str(t.get("name") or t.get("function", {}).get("name", "?"))
                        for t in rec["tools"]
                        if isinstance(t, dict)
                    )
                    tools_txt = json.dumps(rec["tools"], ensure_ascii=False)
                    blocks.append(_make_block("tools", f"tools[{tools_names[:48]}]", tools_txt, model))
                for m_idx, msg in enumerate(rec.get("messages", [])):
                    if not isinstance(msg, dict):
                        continue
                    role = str(msg.get("role", "user"))
                    raw_c = msg.get("content", "")
                    txt = raw_c if isinstance(raw_c, str) else json.dumps(raw_c, ensure_ascii=False)
                    kind = "tool_result" if role == "tool" else role
                    blocks.append(_make_block(kind, f"{role}_{m_idx + 1}", txt, model))

            turns.append((label, blocks, out_tok))
        return turns

    # Format B: Incremental Claude Code / Codex CLI append-only event stream
    accumulated: list[PromptBlock] = []
    incremental_turns: list[tuple[str, list[PromptBlock], int]] = []
    pending_request = False  # prompt blocks appended since the last assistant reply
    for rec in records:
        ev_type = str(rec.get("type") or rec.get("role") or "event")
        content_obj = rec.get("content") or rec.get("message") or rec.get("payload") or ""
        txt = content_obj if isinstance(content_obj, str) else json.dumps(content_obj, ensure_ascii=False)
        label = str(rec.get("name") or rec.get("tool_name") or ev_type)
        if ev_type in {"system", "tools"}:
            accumulated.append(_make_block(ev_type, label, txt, model))
            pending_request = True
        elif ev_type in {"user", "tool_result", "tool"}:
            kind = "tool_result" if ev_type in {"tool", "tool_result"} else "user"
            accumulated.append(_make_block(kind, label, txt, model))
            pending_request = True
        elif ev_type == "assistant":
            out_tok = count_tokens(txt, model)
            incremental_turns.append((f"Turn {len(incremental_turns) + 1}", list(accumulated), out_tok))
            accumulated.append(_make_block("assistant", "assistant_reply", txt, model))
            pending_request = False

    # A trailing request with no reply yet is still a real prompt the model will receive
    if pending_request:
        incremental_turns.append((f"Turn {len(incremental_turns) + 1}", list(accumulated), 0))
    return incremental_turns


def _simulate_lcp_against_previous(
    *,
    turn_index: int,
    prev_blocks: list[PromptBlock],
    curr_blocks: list[PromptBlock],
    prev_total_tokens: int,
    model: ModelProfile,
) -> tuple[int, CacheBustEvent | None]:
    """Walk blocks from offset 0 to compute exact cached prefix tokens and diagnose any bust."""
    cached = 0
    limit = min(len(prev_blocks), len(curr_blocks))

    for i in range(limit):
        pb = prev_blocks[i]
        cb = curr_blocks[i]
        if pb.digest == cb.digest:
            cached += cb.tokens
            continue

        # Partial prefix match inside the diverging block (e.g. timestamp near end of system prompt)
        partial_cached = _shared_prefix_tokens(pb, cb)
        bust_offset = cached + partial_cached
        invalidated = max(0, prev_total_tokens - bust_offset)
        if invalidated < 250:
            return bust_offset, None

        reason_code, summary, remediation = _classify_divergence(turn_index, i, pb, cb, invalidated)
        delta_rate = max(0.0, model.uncached_input_usd_per_m - model.cached_input_usd_per_m)
        avoidable_usd = (invalidated / 1_000_000.0) * delta_rate

        return (
            bust_offset,
            CacheBustEvent(
                turn_index=turn_index,
                bust_offset_tokens=bust_offset,
                invalidated_tokens=invalidated,
                reason_code=reason_code,
                summary=summary,
                avoidable_cost_usd=avoidable_usd,
                remediation=remediation,
            ),
        )

    # If curr_blocks truncated history (compaction or dropped prefix)
    if len(curr_blocks) < len(prev_blocks) and cached < prev_total_tokens - 500:
        invalidated = prev_total_tokens - cached
        delta_rate = max(0.0, model.uncached_input_usd_per_m - model.cached_input_usd_per_m)
        return (
            cached,
            CacheBustEvent(
                turn_index=turn_index,
                bust_offset_tokens=cached,
                invalidated_tokens=invalidated,
                reason_code="HISTORY_COMPACTION_RESET",
                summary=(
                    f"Turn {turn_index} truncated or compacted message history at token {cached:,}, "
                    f"resetting {invalidated:,} cached prefix tokens."
                ),
                avoidable_cost_usd=(invalidated / 1_000_000.0) * delta_rate,
                remediation=(
                    "Compact less aggressively at phase boundaries rather than mid-loop, or keep "
                    "system + tool prefix byte-identical across compactions."
                ),
            ),
        )

    return cached, None


def _shared_prefix_tokens(pb: PromptBlock, cb: PromptBlock) -> int:
    if pb.kind != cb.kind or not pb.content or not cb.content:
        return 0
    max_len = min(len(pb.content), len(cb.content))
    shared_chars = 0
    while shared_chars < max_len and pb.content[shared_chars] == cb.content[shared_chars]:
        shared_chars += 1
    if shared_chars < 64:
        return 0
    ratio = shared_chars / max(1, len(cb.content))
    # KV-cache pages typically align on 128-token blocks
    aligned = (round(cb.tokens * ratio) // 128) * 128
    return max(0, min(pb.tokens, cb.tokens, aligned))


def _same_items_reordered(before: str, after: str) -> bool:
    """True when both blocks are JSON arrays holding the same items in a different order."""
    try:
        a, b = json.loads(before), json.loads(after)
    except json.JSONDecodeError:
        return False
    if not isinstance(a, list) or not isinstance(b, list):
        return False
    return sorted(json.dumps(x, sort_keys=True) for x in a) == sorted(
        json.dumps(x, sort_keys=True) for x in b
    )


def _classify_divergence(
    turn_index: int,
    block_index: int,
    pb: PromptBlock,
    cb: PromptBlock,
    invalidated: int,
) -> tuple[str, str, str]:
    if pb.kind == "tools" or cb.kind == "tools":
        if pb.content != cb.content and _same_items_reordered(pb.content, cb.content):
            return (
                "MCP_TOOL_ORDER_DRIFT",
                (
                    f"Turn {turn_index} busted {invalidated:,} cached tokens: MCP tool list order "
                    f"mutated ('{pb.label}' -> '{cb.label}') with identical content."
                ),
                "Sort MCP servers and `tools/list` entries deterministically by tool name before serialization.",
            )
        return (
            "TOOL_SCHEMA_MUTATION",
            (
                f"Turn {turn_index} busted {invalidated:,} cached tokens: active tool schema block "
                f"changed mid-session at block #{block_index + 1} ('{cb.label}')."
            ),
            "Avoid toggling MCP tools or mutating schemas mid-session; use a stable router tool instead.",
        )

    if pb.kind == "system" or cb.kind == "system":
        return (
            "DYNAMIC_SYSTEM_PREFIX",
            (
                f"Turn {turn_index} busted {invalidated:,} cached tokens: system prompt mutated "
                f"in '{cb.label}' (e.g. live timestamp, cwd, or mode toggle)."
            ),
            "Freeze system instructions at session start and pass volatile clock/state changes in user metadata.",
        )

    return (
        "HISTORY_PREFIX_REWRITE",
        (
            f"Turn {turn_index} rewrote prior transcript block #{block_index + 1} "
            f"('{pb.label}' -> '{cb.label}'), invalidating {invalidated:,} cached tokens."
        ),
        "Keep prior conversation turns append-only so LLM prefix KV caches stay warm across turns.",
    )


def _build_trace_flame_tree(source_label: str, final_blocks: list[PromptBlock]) -> FlameNode:
    groups: dict[str, FlameNode] = {}
    group_titles = {
        "system": "System & Agent Rules",
        "tools": "Injected MCP & Built-in Tool Schemas",
        "user": "User Prompts",
        "assistant": "Assistant Reasoning & Tool Calls",
        "tool_result": "Tool Execution Outputs",
        "image": "Embedded Images & Binary Blobs",
    }

    for idx, blk in enumerate(final_blocks, start=1):
        g_key = blk.kind if blk.kind in group_titles else "user"
        if g_key not in groups:
            groups[g_key] = FlameNode(
                name=group_titles[g_key],
                kind="surface",
                meta={"surface": g_key},
            )
        groups[g_key].children.append(
            FlameNode(
                name=f"#{idx} {blk.label}",
                kind=blk.kind,
                self_tokens=blk.tokens,
                path=f"{source_label}::block[{idx}]",
            )
        )

    root = FlameNode(
        name=f"{source_label} (Final Turn Context)",
        kind="trace",
        path=source_label,
        children=list(groups.values()),
    )
    root.sort_descending()
    return root


def _score_trace(
    turns: list[TurnCacheMetrics],
    busts: list[CacheBustEvent],
    model: ModelProfile,
) -> int:
    penalty = 0.0
    if len(turns) > 1:
        eligible = sum(t.total_prompt_tokens for t in turns[1:])
        cached = sum(t.cached_prefix_tokens for t in turns[1:])
        hit_ratio = (cached / eligible) if eligible > 0 else 1.0
        if hit_ratio < 0.85:
            penalty += min(45.0, (0.85 - hit_ratio) * 90.0)

    peak = max((t.total_prompt_tokens for t in turns), default=0)
    if peak / max(1, model.context_window) > 0.75:
        penalty += 12.0

    penalty += min(40.0, len(busts) * 9.0)
    return max(0, min(100, round(100.0 - penalty)))
