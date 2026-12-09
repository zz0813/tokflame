"""Before/after scan snapshot comparison for pull-request context regression gates."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from tokflame.models import DiffEntry, DiffReport, ScanReport


def diff_scan_dicts(
    base_data: dict[str, Any],
    head_data: dict[str, Any],
    *,
    base_label: str = "base",
    head_label: str = "head",
) -> DiffReport:
    """Compare two serialized `ScanReport.to_dict()` payloads."""
    base_summary = base_data.get("summary", {})
    head_summary = head_data.get("summary", {})
    before_cold = int(base_summary.get("cold_start_tokens", 0))
    after_cold = int(head_summary.get("cold_start_tokens", 0))
    before_score = int(base_summary.get("score", 100))
    after_score = int(head_summary.get("score", 100))

    base_nodes: dict[str, tuple[str, int]] = {}
    head_nodes: dict[str, tuple[str, int]] = {}
    _flatten_second_level(base_data.get("tree", {}), base_nodes)
    _flatten_second_level(head_data.get("tree", {}), head_nodes)

    entries: list[DiffEntry] = []
    for key in sorted(set(base_nodes) | set(head_nodes)):
        b_kind, b_tok = base_nodes.get(key, ("unknown", 0))
        h_kind, h_tok = head_nodes.get(key, (b_kind, 0))
        if b_tok != h_tok:
            entries.append(
                DiffEntry(
                    key=key,
                    kind=h_kind if h_kind != "unknown" else b_kind,
                    before_tokens=b_tok,
                    after_tokens=h_tok,
                )
            )

    entries.sort(key=lambda e: (-abs(e.delta_tokens), e.key))
    return DiffReport(
        base_label=base_label,
        head_label=head_label,
        before_cold_tokens=before_cold,
        after_cold_tokens=after_cold,
        before_score=before_score,
        after_score=after_score,
        entries=entries,
    )


def diff_scan_reports(base: ScanReport, head: ScanReport) -> DiffReport:
    """Compare two in-memory ScanReport instances."""
    return diff_scan_dicts(
        base.to_dict(),
        head.to_dict(),
        base_label=base.workspace,
        head_label=head.workspace,
    )


def diff_snapshot_files(base_path: Path | str, head_path: Path | str) -> DiffReport:
    """Load two JSON scan report snapshots from disk and compare them."""
    bp = Path(base_path)
    hp = Path(head_path)
    base_data = json.loads(bp.read_text(encoding="utf-8-sig"))
    head_data = json.loads(hp.read_text(encoding="utf-8-sig"))
    for p, data in ((bp, base_data), (hp, head_data)):
        if not isinstance(data, dict):
            raise ValueError(f"{p} is not a tokflame scan JSON object")
    return diff_scan_dicts(base_data, head_data, base_label=bp.name, head_label=hp.name)


def _flatten_second_level(
    tree: dict[str, Any],
    acc: dict[str, tuple[str, int]],
) -> None:
    for surface in tree.get("children", []):
        if not isinstance(surface, dict):
            continue
        for item in surface.get("children", []):
            if not isinstance(item, dict):
                continue
            key = str(item.get("path") or item.get("name") or "item")
            kind = str(item.get("kind", "node"))
            tok = int(item.get("tokens", 0))
            acc[key] = (kind, tok)
