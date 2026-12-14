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
from tokflame.sessions import claude_project_key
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
        # Request 3 could have read the whole 21,005-token prefix of request 2.
        lost = 21_005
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
