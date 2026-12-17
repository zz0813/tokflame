from __future__ import annotations

import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from typing import Any
from unittest.mock import patch

from tokflame.cli import main
from tokflame.rebuilds import find_rebuilds, read_claude_requests, render_rebuilds_text
from tokflame.sessions import claude_project_key, parse_claude_session
from tokflame.tokenizer import get_model_profile


def _assistant(
    msg_id: str,
    ts: str,
    *,
    read: int,
    write: int,
    inp: int = 5,
    model: str = "claude-sonnet-4-5",
    write_1h: int = 0,
) -> dict[str, Any]:
    usage: dict[str, Any] = {
        "input_tokens": inp,
        "cache_read_input_tokens": read,
        "cache_creation_input_tokens": write,
        "output_tokens": 50,
    }
    if write_1h:
        usage["cache_creation"] = {"ephemeral_1h_input_tokens": write_1h}
    return {
        "type": "assistant",
        "timestamp": ts,
        "message": {"id": msg_id, "model": model, "usage": usage},
    }


def _session() -> list[dict[str, Any]]:
    return [
        # 1: session start writes the whole prefix (not a rebuild)
        _assistant("m1", "2026-12-10T10:00:00Z", read=0, write=20_000),
        # same API response logged twice
        _assistant("m1", "2026-12-10T10:00:00Z", read=0, write=20_000),
        # 2: normal turn
        _assistant("m2", "2026-12-10T10:01:00Z", read=20_000, write=1_000),
        # 3: idle 12 minutes: 5m cache expired
        _assistant("m3", "2026-12-10T10:13:00Z", read=0, write=21_500),
        # 4: normal
        _assistant("m4", "2026-12-10T10:14:00Z", read=21_500, write=800),
        # 5: model switched
        _assistant("m5", "2026-12-10T10:15:00Z", read=0, write=22_400, model="claude-opus-4-1"),
        {"type": "system", "subtype": "compact_boundary", "timestamp": "2026-12-10T10:16:00Z"},
        # 6: after compaction the prefix is shorter and new
        _assistant("m6", "2026-12-10T10:16:30Z", read=4_000, write=6_000, model="claude-opus-4-1"),
        # 7: prefix changed mid-way, within TTL, same model
        _assistant("m7", "2026-12-10T10:17:00Z", read=3_000, write=8_000, model="claude-opus-4-1"),
        # 8: small write, not a rebuild
        _assistant("m8", "2026-12-10T10:18:00Z", read=11_000, write=500, model="claude-opus-4-1"),
        {"type": "assistant", "message": {"id": "s", "model": "<synthetic>", "usage": {}}},
    ]


def _write(path: Path, records: list[dict[str, Any]]) -> None:
    path.write_text("\n".join(json.dumps(r) for r in records) + "\n", encoding="utf-8")


class RebuildTimelineTests(unittest.TestCase):
    def test_reads_requests_dedupes_and_marks_compaction(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "s.jsonl"
            _write(path, _session())
            reqs = read_claude_requests(path)
        self.assertEqual([r.index for r in reqs], list(range(1, 9)))
        self.assertEqual([r.compacted_before for r in reqs].index(True), 5)
        self.assertEqual(reqs[0].prompt_tokens, 20_005)

    def test_finds_rebuilds_with_reasons_and_extra_cost(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "s.jsonl"
            _write(path, _session())
            reqs = read_claude_requests(path)
        sonnet = get_model_profile("claude-4-sonnet")
        timeline = find_rebuilds(reqs, lambda _m: sonnet)
        by_index = {r.request.index: r for r in timeline.rebuilds}
        self.assertEqual(sorted(by_index), [3, 5, 6, 7])
        self.assertTrue(by_index[3].reason.startswith("cache expired: idle 12m00s"))
        self.assertEqual(by_index[5].reason, "model switched: claude-sonnet-4-5 -> claude-opus-4-1")
        self.assertEqual(by_index[6].reason, "conversation compacted")
        self.assertEqual(by_index[7].reason, "prefix changed after the first 3,000 tokens")
        # Request 3 could have read the 21,000 cached tokens of request 2 (20,000 read + 1,000 write).
        lost = 21_000
        self.assertEqual(by_index[3].lost_tokens, lost)
        per_token = (sonnet.uncached_input_usd_per_m * 1.25 - sonnet.cached_input_usd_per_m) / 1e6
        self.assertAlmostEqual(by_index[3].extra_cost_usd, lost * per_token)
        self.assertAlmostEqual(
            timeline.extra_cost_usd, sum(r.extra_cost_usd for r in timeline.rebuilds)
        )

    def test_one_hour_ttl_is_not_called_expired_at_twelve_minutes(self) -> None:
        records = [
            _assistant("a", "2026-12-10T10:00:00Z", read=0, write=20_000, write_1h=20_000),
            _assistant("b", "2026-12-10T10:12:00Z", read=0, write=20_000, write_1h=20_000),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "s.jsonl"
            _write(path, records)
            reqs = read_claude_requests(path)
        sonnet = get_model_profile("claude-4-sonnet")
        (rebuild,) = find_rebuilds(reqs, lambda _m: sonnet).rebuilds
        self.assertTrue(rebuild.reason.startswith("whole prefix written again"))
        per_token = (sonnet.uncached_input_usd_per_m * 2.0 - sonnet.cached_input_usd_per_m) / 1e6
        self.assertAlmostEqual(rebuild.extra_cost_usd, rebuild.lost_tokens * per_token)

    def test_one_hour_ttl_persists_across_read_only_turns_and_resets_on_5m_write(self) -> None:
        sonnet = get_model_profile("claude-4-sonnet")
        records = [
            _assistant("r0", "2026-12-10T10:00:00Z", read=0, write=20_000, write_1h=20_000),
            _assistant("r1", "2026-12-10T10:01:00Z", read=20_000, write=0),
            _assistant("r2", "2026-12-10T10:11:00Z", read=0, write=20_000, write_1h=20_000),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "ttl.jsonl"
            _write(path, records)
            reqs = read_claude_requests(path)
        (rebuild,) = find_rebuilds(reqs, lambda _m: sonnet).rebuilds
        self.assertEqual(rebuild.request.index, 3)
        self.assertFalse(rebuild.reason.startswith("cache expired"), rebuild.reason)
        self.assertTrue(rebuild.reason.startswith("whole prefix written again"))

        reset_records = [
            _assistant("r0", "2026-12-10T10:00:00Z", read=0, write=20_000, write_1h=20_000),
            _assistant("r1", "2026-12-10T10:01:00Z", read=20_000, write=500, write_1h=0),
            _assistant("r2", "2026-12-10T10:11:00Z", read=0, write=20_500, write_1h=0),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "ttl_reset.jsonl"
            _write(path, reset_records)
            reset_reqs = read_claude_requests(path)
        (reset_rebuild,) = find_rebuilds(reset_reqs, lambda _m: sonnet).rebuilds
        self.assertEqual(reset_rebuild.reason, "cache expired: idle 10m00s (TTL 5m)")

    def test_uncached_previous_request_is_not_reported_as_rebuild(self) -> None:
        sonnet = get_model_profile("claude-4-sonnet")
        records = [
            _assistant("r0", "2026-12-10T10:00:00Z", inp=20_000, read=0, write=0),
            _assistant("r1", "2026-12-10T10:01:00Z", inp=100, read=0, write=20_000),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "first_cache.jsonl"
            _write(path, records)
            reqs = read_claude_requests(path)
        timeline = find_rebuilds(reqs, lambda _m: sonnet)
        self.assertEqual(timeline.rebuilds, [])

    def test_mixed_timezone_and_backwards_timestamps_yield_none_gap(self) -> None:
        sonnet = get_model_profile("claude-4-sonnet")
        mixed = [
            _assistant("r0", "2026-12-10T10:00:00", read=0, write=20_000),
            _assistant("r1", "2026-12-10T10:12:00Z", read=0, write=20_000),
        ]
        backwards = [
            _assistant("r0", "2026-12-10T10:12:00Z", read=0, write=20_000),
            _assistant("r1", "2026-12-10T10:05:00Z", read=0, write=20_000),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            p1, p2 = Path(tmp) / "mixed.jsonl", Path(tmp) / "backwards.jsonl"
            _write(p1, mixed)
            _write(p2, backwards)
            (r_mixed,) = find_rebuilds(read_claude_requests(p1), lambda _m: sonnet).rebuilds
            timeline_back = find_rebuilds(read_claude_requests(p2), lambda _m: sonnet)
        self.assertIsNone(r_mixed.gap_seconds)
        self.assertFalse(r_mixed.reason.startswith("cache expired"))
        (r_back,) = timeline_back.rebuilds
        self.assertIsNone(r_back.gap_seconds)
        rendered = render_rebuilds_text(timeline_back, session_cost_usd=1.0)
        self.assertNotIn("-", rendered.split("GAP")[0])
        self.assertIn("  -  ", rendered)

    def test_bom_prefixed_jsonl_preserves_first_record(self) -> None:
        records = [
            _assistant("m1", "2026-12-10T10:00:00Z", read=0, write=20_000),
            _assistant("m2", "2026-12-10T10:01:00Z", read=20_000, write=500),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "bom.jsonl"
            payload = "\n".join(json.dumps(r) for r in records) + "\n"
            path.write_text(payload, encoding="utf-8-sig")
            reqs = read_claude_requests(path)
            usage = parse_claude_session(path)
        self.assertEqual(len(reqs), 2)
        self.assertEqual(reqs[0].cache_write_tokens, 20_000)
        self.assertEqual(usage.requests, 2)
        self.assertEqual(usage.cache_write_tokens, 20_500)

    def test_render_text_with_and_without_rebuilds(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "s.jsonl"
            _write(path, _session())
            reqs = read_claude_requests(path)
        sonnet = get_model_profile("claude-4-sonnet")
        text = render_rebuilds_text(find_rebuilds(reqs, lambda _m: sonnet), session_cost_usd=1.0)
        self.assertIn("Cache rebuilds:  4 in 8 requests", text)
        self.assertIn("conversation compacted", text)
        self.assertIn("10:13:00", text)
        empty = render_rebuilds_text(
            find_rebuilds(reqs[:2], lambda _m: sonnet), session_cost_usd=1.0
        )
        self.assertIn("none in 2 requests", empty)

    def test_trace_latest_shows_rebuilds_in_text_and_json(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            project = home / "proj"
            project.mkdir()
            log_dir = home / ".claude" / "projects" / claude_project_key(str(project))
            log_dir.mkdir(parents=True)
            _write(log_dir / "s.jsonl", _session())

            def run(*argv: str) -> tuple[int, str]:
                out = io.StringIO()
                with (
                    patch.object(Path, "home", return_value=home),
                    patch("tokflame.cli.os.getcwd", return_value=str(project)),
                    redirect_stdout(out),
                    redirect_stderr(io.StringIO()),
                ):
                    rc = main(["trace", *argv])
                return rc, out.getvalue()

            rc, out = run("--latest", "--no-color")
            self.assertEqual(rc, 0)
            self.assertIn("Cache rebuilds:  4 in 8 requests", out)
            rc, out = run("--latest", "--format", "json")
            self.assertEqual(rc, 0)
            data = json.loads(out)["cache_rebuilds"]
            self.assertEqual(data["rebuild_count"], 4)
            self.assertEqual([r["request_index"] for r in data["rebuilds"]], [3, 5, 6, 7])


if __name__ == "__main__":
    unittest.main()
