"""Unit tests for tokflame.sessions discovery, parsing, math, and rendering."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from tokflame.models import ModelProfile
from tokflame.sessions import (
    SessionPricing,
    SessionUsage,
    _read_codex_cwd,
    build_codex_index,
    claude_project_key,
    find_sessions,
    load_session,
    parse_claude_session,
    parse_codex_session,
    price_session,
    render_session_list_text,
    render_session_text,
    searched_locations,
)
from tokflame.tokenizer import get_model_profile, resolve_pricing_profile

CLAUDE_PROFILE = ModelProfile(
    name="claude-4-sonnet",
    context_window=200_000,
    uncached_input_usd_per_m=3.00,
    cached_input_usd_per_m=0.30,
    output_usd_per_m=15.00,
    chars_per_token_prose=3.85,
    chars_per_token_code=3.15,
)

CODEX_PROFILE = ModelProfile(
    name="gpt-5-codex",
    context_window=272_000,
    uncached_input_usd_per_m=1.50,
    cached_input_usd_per_m=0.375,
    output_usd_per_m=6.00,
    chars_per_token_prose=4.0,
    chars_per_token_code=3.3,
)


def _write_jsonl(path: Path, lines: Sequence[str | dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    rendered = [item if isinstance(item, str) else json.dumps(item) for item in lines]
    path.write_text("\n".join(rendered) + "\n", encoding="utf-8")


def _fixed_pricing(usage: SessionUsage, profile: ModelProfile) -> SessionPricing:
    return price_session(usage, explicit=profile, resolve=lambda _: (profile, None))


class TestClaudeProjectKey(unittest.TestCase):
    """Verify Claude project directory key normalization."""

    def test_windows_path_with_dot(self) -> None:
        self.assertEqual(claude_project_key("E:\\Repo\\tok.flame"), "E--Repo-tok-flame")

    def test_dot_directory_and_slashes(self) -> None:
        self.assertEqual(claude_project_key(".claude\\worktrees"), "-claude-worktrees")
        self.assertEqual(claude_project_key("/home/user/my_app"), "-home-user-my-app")


class TestParseClaudeSession(unittest.TestCase):
    """Verify Claude Code JSONL parsing, deduplication, and subagent merging."""

    def test_dedupe_bad_lines_non_assistant_synthetic_and_subagents(self) -> None:
        secret_user = "SECRET_USER_MESSAGE_DO_NOT_LEAK"
        secret_asst = "SECRET_ASSISTANT_REPLY_DO_NOT_LEAK"

        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            session_path = (
                home / ".claude" / "projects" / "E--Repo-tok-flame" / "sess-1234abcd.jsonl"
            )
            _write_jsonl(
                session_path,
                [
                    "{not valid json",
                    "[1, 2, 3]",
                    "42",
                    {
                        "type": "user",
                        "cwd": "E:\\Repo\\tok.flame",
                        "timestamp": "2026-12-10T01:00:00.000Z",
                        "message": {
                            "content": secret_user,
                            "usage": {"input_tokens": 99999, "output_tokens": 99999},
                        },
                    },
                    {
                        "type": "system",
                        "timestamp": "2026-12-10T01:00:30.000Z",
                        "message": {"content": "system note"},
                    },
                    # Three records sharing msg_dup must count only once.
                    {
                        "type": "assistant",
                        "cwd": "E:\\Repo\\tok.flame",
                        "timestamp": "2026-12-10T01:01:00.000Z",
                        "message": {
                            "id": "msg_dup",
                            "model": "claude-sonnet-4-5",
                            "content": [{"type": "text", "text": secret_asst}],
                            "usage": {
                                "input_tokens": 100,
                                "cache_read_input_tokens": 4000,
                                "cache_creation_input_tokens": 900,
                                "output_tokens": 250,
                            },
                        },
                    },
                    {
                        "type": "assistant",
                        "timestamp": "2026-12-10T01:01:01.000Z",
                        "message": {
                            "id": "msg_dup",
                            "model": "claude-sonnet-4-5",
                            "content": [{"type": "tool_use", "name": "read"}],
                            "usage": {
                                "input_tokens": 100,
                                "cache_read_input_tokens": 4000,
                                "cache_creation_input_tokens": 900,
                                "output_tokens": 250,
                            },
                        },
                    },
                    {
                        "type": "assistant",
                        "timestamp": "2026-12-10T01:01:02.000Z",
                        "message": {
                            "id": "msg_dup",
                            "model": "claude-sonnet-4-5",
                            "usage": {
                                "input_tokens": 100,
                                "cache_read_input_tokens": 4000,
                                "cache_creation_input_tokens": 900,
                                "output_tokens": 250,
                            },
                        },
                    },
                    # Synthetic model must be skipped for model tracking; missing id counts.
                    {
                        "type": "assistant",
                        "timestamp": "2026-12-10T01:02:00.000Z",
                        "message": {
                            "model": "<synthetic>",
                            "usage": {
                                "input_tokens": 50,
                                "cache_read_input_tokens": None,
                                "cache_creation_input_tokens": "bad",
                                "output_tokens": True,
                            },
                        },
                    },
                    # Assistant without dict usage is ignored for request count.
                    {
                        "type": "assistant",
                        "timestamp": "2026-12-10T01:02:30.000Z",
                        "message": {"id": "msg_no_usage", "model": "<synthetic>", "usage": None},
                    },
                ],
            )

            sub_dir = session_path.with_suffix("") / "subagents"
            _write_jsonl(
                sub_dir / "agent-a.jsonl",
                [
                    # Duplicate id from main file must not double-count.
                    {
                        "type": "assistant",
                        "timestamp": "2026-12-10T01:01:30.000Z",
                        "message": {
                            "id": "msg_dup",
                            "model": "claude-haiku-4-5",
                            "usage": {
                                "input_tokens": 100,
                                "cache_read_input_tokens": 4000,
                                "cache_creation_input_tokens": 900,
                                "output_tokens": 250,
                            },
                        },
                    },
                    {
                        "type": "assistant",
                        "timestamp": "2026-12-10T01:03:00.000Z",
                        "message": {
                            "id": "msg_sub_1",
                            "model": "claude-haiku-4-5",
                            "usage": {
                                "input_tokens": 200,
                                "cache_read_input_tokens": 1000,
                                "cache_creation_input_tokens": 300,
                                "output_tokens": 150,
                            },
                        },
                    },
                ],
            )

            usage = parse_claude_session(session_path)
            self.assertEqual(usage.agent, "claude-code")
            self.assertEqual(usage.session_id, "sess-1234abcd")
            self.assertEqual(usage.path, str(session_path))
            self.assertEqual(usage.cwd, "E:\\Repo\\tok.flame")
            self.assertEqual(usage.model, "claude-sonnet-4-5")
            self.assertEqual(usage.started, "2026-12-10T01:00:00.000Z")
            self.assertEqual(usage.ended, "2026-12-10T01:03:00.000Z")
            self.assertEqual(usage.requests, 3)  # msg_dup + no-id + msg_sub_1
            self.assertEqual(usage.input_tokens, 350)  # 100 + 50 + 200
            self.assertEqual(usage.cache_read_tokens, 5000)  # 4000 + 0 + 1000
            self.assertEqual(usage.cache_write_tokens, 1200)  # 900 + 0 + 300
            self.assertEqual(usage.cache_write_1h_tokens, 0)
            self.assertEqual(usage.output_tokens, 400)  # 250 + 0 + 150
            self.assertEqual(usage.subagent_files, 1)
            self.assertEqual(usage.prompt_tokens, 6550)

            pricing = _fixed_pricing(usage, CLAUDE_PROFILE)
            rendered = render_session_text(usage, pricing)
            self.assertNotIn(secret_user, rendered)
            self.assertNotIn(secret_asst, rendered)
            self.assertNotIn("\x1b", rendered)
            self.assertIn("(+1 subagent transcript)", rendered)
            self.assertIn("6,550", rendered)
            self.assertNotIn("(1h:", rendered)
            self.assertIn("Cwd:             E:\\Repo\\tok.flame", rendered)

            rendered_list = render_session_list_text([(usage, pricing)])
            self.assertNotIn(secret_user, rendered_list)
            self.assertNotIn(secret_asst, rendered_list)
            self.assertNotIn("\x1b", rendered_list)
            self.assertIn("6,550", rendered_list)

    def test_claude_1h_cache_writes_parsing_capping_cost_and_render(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            session_path = Path(tmp) / "sess-1h.jsonl"
            _write_jsonl(
                session_path,
                [
                    {
                        "type": "assistant",
                        "timestamp": "2026-12-10T01:00:00Z",
                        "message": {
                            "id": "m1",
                            "model": "claude-opus-5-5",
                            "usage": {
                                "input_tokens": 100_000,
                                "cache_read_input_tokens": 500_000,
                                "cache_creation_input_tokens": 200_000,
                                "cache_creation": {
                                    "ephemeral_5m_input_tokens": 50_000,
                                    "ephemeral_1h_input_tokens": 150_000,
                                },
                                "output_tokens": 25_000,
                            },
                        },
                    },
                    # Over-reported 1h tokens are capped at cache_creation_input_tokens.
                    {
                        "type": "assistant",
                        "timestamp": "2026-12-10T01:05:00Z",
                        "message": {
                            "id": "m2",
                            "model": "claude-opus-5-5",
                            "usage": {
                                "input_tokens": 0,
                                "cache_read_input_tokens": 0,
                                "cache_creation_input_tokens": 100_000,
                                "cache_creation": {"ephemeral_1h_input_tokens": 180_000},
                                "output_tokens": 0,
                            },
                        },
                    },
                    # Non-dict cache_creation is ignored safely.
                    {
                        "type": "assistant",
                        "timestamp": "2026-12-10T01:06:00Z",
                        "message": {
                            "id": "m3",
                            "model": "claude-opus-5-5",
                            "usage": {
                                "input_tokens": 0,
                                "cache_read_input_tokens": 0,
                                "cache_creation_input_tokens": 50_000,
                                "cache_creation": "bad",
                                "output_tokens": 0,
                            },
                        },
                    },
                ],
            )
            usage = parse_claude_session(session_path)
            self.assertEqual(usage.cache_write_tokens, 350_000)
            self.assertEqual(usage.cache_write_1h_tokens, 250_000)  # 150_000 + min(180k, 100k)
            self.assertEqual(usage.prompt_tokens, 950_000)

            # Hand-computed cost with CLAUDE_PROFILE (input=3.00, cached=0.30, output=15.00):
            #   input:          100_000 * 3.00 / 1M        = 0.3000
            #   cache_read:     500_000 * 0.30 / 1M        = 0.1500
            #   cache_write 5m: 100_000 * 3.00 * 1.25 / 1M = 0.3750
            #   cache_write 1h: 250_000 * 3.00 * 2.00 / 1M = 1.5000
            #   output:          25_000 * 15.00 / 1M       = 0.3750
            #   total                                      = 2.7000
            self.assertEqual(usage.cost_usd(CLAUDE_PROFILE), 2.7)
            self.assertEqual(usage.to_dict(CLAUDE_PROFILE)["cache_write_1h_tokens"], 250_000)

            rendered = render_session_text(usage, _fixed_pricing(usage, CLAUDE_PROFILE))
            self.assertIn("cache write: 350,000 (1h: 250,000)", rendered)

    def test_per_request_pricing_main_and_subagent_models(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            session_path = Path(tmp) / "sess-mixed.jsonl"
            _write_jsonl(
                session_path,
                [
                    {
                        "type": "assistant",
                        "cwd": tmp,
                        "timestamp": "2026-12-10T01:00:00Z",
                        "message": {
                            "id": "m_main",
                            "model": "claude-opus-5-5",
                            "usage": {"input_tokens": 1_000_000, "output_tokens": 0},
                        },
                    }
                ],
            )
            sub_path = session_path.with_suffix("") / "subagents" / "agent-haiku.jsonl"
            _write_jsonl(
                sub_path,
                [
                    {
                        "type": "assistant",
                        "timestamp": "2026-12-10T01:01:00Z",
                        "message": {
                            "id": "m_sub",
                            "model": "claude-haiku-5-5",
                            "usage": {"input_tokens": 1_000_000, "output_tokens": 0},
                        },
                    }
                ],
            )

            usage = parse_claude_session(session_path)
            pricing = price_session(
                usage,
                explicit=None,
                resolve=lambda m: resolve_pricing_profile(m, fallback="claude-4-sonnet"),
            )
            # Opus 5.5 ($4.00/M) + Haiku 5.5 long-prompt rate ($0.50/M for >100K prompt) = $4.50.
            self.assertEqual(pricing.cost_usd, 4.50)
            self.assertEqual(pricing.primary_profile.name, "claude-opus-5-5")
            self.assertEqual(pricing.profile_names, ["claude-opus-5-5", "claude-haiku-5-5"])
            self.assertEqual(pricing.warnings, [])
            self.assertEqual(len(pricing.cost_by_model), 2)

            priced_dict = usage.to_dict_priced(pricing)
            self.assertEqual(priced_dict["cost_usd"], 4.50)
            self.assertEqual(priced_dict["pricing_profile"], "claude-opus-5-5")
            self.assertEqual(priced_dict["pricing_profiles"], ["claude-opus-5-5", "claude-haiku-5-5"])
            self.assertIsNone(priced_dict["pricing_warning"])
            self.assertEqual(len(priced_dict["cost_by_model"]), 2)

            rendered = render_session_text(usage, pricing)
            self.assertIn("Pricing profile: claude-opus-5-5, claude-haiku-5-5", rendered)
            self.assertIn("$4.5000", rendered)

    def test_haiku_5_5_short_and_long_prompt_rates(self) -> None:
        haiku = get_model_profile("claude-haiku-5-5")
        with tempfile.TemporaryDirectory() as tmp:
            long_path = Path(tmp) / "haiku-long.jsonl"
            _write_jsonl(
                long_path,
                [
                    {
                        "type": "assistant",
                        "timestamp": "2026-12-10T01:00:00Z",
                        "message": {
                            "id": "m_long",
                            "model": "claude-haiku-5-5",
                            "usage": {"input_tokens": 150_000, "output_tokens": 1_000},
                        },
                    }
                ],
            )
            short_path = Path(tmp) / "haiku-short.jsonl"
            _write_jsonl(
                short_path,
                [
                    {
                        "type": "assistant",
                        "timestamp": "2026-12-10T01:05:00Z",
                        "message": {
                            "id": "m_short",
                            "model": "claude-haiku-5-5",
                            "usage": {"input_tokens": 50_000, "output_tokens": 1_000},
                        },
                    }
                ],
            )

            long_usage = parse_claude_session(long_path)
            long_pricing = price_session(
                long_usage,
                explicit=None,
                resolve=lambda m: resolve_pricing_profile(m, fallback="claude-4-sonnet"),
            )
            expected_long = round(150_000 * 0.50 / 1e6 + 1_000 * 2.50 / 1e6, 4)
            self.assertEqual(long_pricing.cost_usd, expected_long)
            self.assertEqual(long_usage.cost_usd(haiku), expected_long)

            short_usage = parse_claude_session(short_path)
            short_pricing = price_session(
                short_usage,
                explicit=None,
                resolve=lambda m: resolve_pricing_profile(m, fallback="claude-4-sonnet"),
            )
            expected_short = round(50_000 * 0.10 / 1e6 + 1_000 * 0.50 / 1e6, 4)
            self.assertEqual(short_pricing.cost_usd, expected_short)
            self.assertEqual(short_usage.cost_usd(haiku), expected_short)

    def test_invalid_utf8_and_missing_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            raw_path = root / "bad-utf8.jsonl"
            raw_path.write_bytes(
                b"\xff\xfe not json\n"
                b'{"type":"assistant","timestamp":"2026-12-10T02:00:00Z",'
                b'"message":{"id":"m1","model":"claude-4","usage":'
                b'{"input_tokens":10,"output_tokens":5}}}\n'
            )
            usage = parse_claude_session(raw_path)
            self.assertEqual(usage.requests, 1)
            self.assertEqual(usage.input_tokens, 10)
            self.assertEqual(usage.output_tokens, 5)

            with self.assertRaises(OSError):
                parse_claude_session(root / "does-not-exist.jsonl")


class TestParseCodexSession(unittest.TestCase):
    """Verify Codex rollout JSONL parsing, dedupe of snapshots, and cached subtraction."""

    def test_codex_repeated_totals_null_info_and_cached_subtraction(self) -> None:
        secret_prompt = "SECRET_CODEX_PROMPT_TEXT"
        with tempfile.TemporaryDirectory() as tmp:
            log_path = Path(tmp) / "rollout-2026-12-10T01-00-00-abc.jsonl"
            _write_jsonl(
                log_path,
                [
                    {
                        "timestamp": "2026-12-10T01:00:00.000Z",
                        "type": "session_meta",
                        "payload": {"id": "codex-session-9999", "cwd": "E:\\Repo\\tok.flame"},
                    },
                    "corrupted line {{{",
                    {
                        "timestamp": "2026-12-10T01:00:05.000Z",
                        "type": "turn_context",
                        "payload": {"model": "gpt-5-codex", "prompt": secret_prompt},
                    },
                    {
                        "timestamp": "2026-12-10T01:00:10.000Z",
                        "type": "event_msg",
                        "payload": {"type": "token_count", "info": None},
                    },
                    # First real snapshot.
                    {
                        "timestamp": "2026-12-10T01:01:00.000Z",
                        "type": "event_msg",
                        "payload": {
                            "type": "token_count",
                            "info": {
                                "total_token_usage": {
                                    "input_tokens": 1000,
                                    "cached_input_tokens": 600,
                                    "cache_write_input_tokens": 0,
                                    "output_tokens": 120,
                                    "reasoning_output_tokens": 40,
                                    "total_tokens": 1120,
                                }
                            },
                        },
                    },
                    # Identical repeat must NOT increment requests.
                    {
                        "timestamp": "2026-12-10T01:01:05.000Z",
                        "type": "event_msg",
                        "payload": {
                            "type": "token_count",
                            "info": {
                                "total_token_usage": {
                                    "input_tokens": 1000,
                                    "cached_input_tokens": 600,
                                    "cache_write_input_tokens": 0,
                                    "output_tokens": 120,
                                    "reasoning_output_tokens": 40,
                                    "total_tokens": 1120,
                                }
                            },
                        },
                    },
                    # Second changed snapshot; becomes final cumulative total.
                    {
                        "timestamp": "2026-12-10T01:02:00.000Z",
                        "type": "event_msg",
                        "payload": {
                            "type": "token_count",
                            "info": {
                                "total_token_usage": {
                                    "input_tokens": 5000,
                                    "cached_input_tokens": 3500,
                                    "cache_write_input_tokens": 200,
                                    "output_tokens": 400,
                                    "reasoning_output_tokens": 100,
                                    "total_tokens": 5400,
                                }
                            },
                        },
                    },
                ],
            )

            usage = parse_codex_session(log_path)
            self.assertEqual(usage.agent, "codex")
            self.assertEqual(usage.session_id, "codex-session-9999")
            self.assertEqual(usage.cwd, "E:\\Repo\\tok.flame")
            self.assertEqual(usage.model, "gpt-5-codex")
            self.assertEqual(usage.started, "2026-12-10T01:00:00.000Z")
            self.assertEqual(usage.ended, "2026-12-10T01:02:00.000Z")
            self.assertEqual(usage.requests, 2)
            self.assertEqual(usage.input_tokens, 1500)  # 5000 - 3500
            self.assertEqual(usage.cache_read_tokens, 3500)
            self.assertEqual(usage.cache_write_tokens, 200)
            self.assertEqual(usage.cache_write_1h_tokens, 0)
            self.assertEqual(usage.output_tokens, 400)
            self.assertEqual(usage.subagent_files, 0)

            rendered = render_session_text(usage, _fixed_pricing(usage, CODEX_PROFILE))
            self.assertNotIn(secret_prompt, rendered)
            self.assertIn("codex-session-9999", rendered)
            self.assertIn("gpt-5-codex", rendered)

    def test_codex_model_switch_mid_session_buckets_sum_to_totals(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            log_path = Path(tmp) / "rollout-switch.jsonl"
            _write_jsonl(
                log_path,
                [
                    {
                        "timestamp": "2026-12-10T01:00:00Z",
                        "type": "session_meta",
                        "payload": {"id": "codex-switch", "cwd": tmp},
                    },
                    {
                        "timestamp": "2026-12-10T01:00:01Z",
                        "type": "turn_context",
                        "payload": {"model": "gpt-6.2-sol"},
                    },
                    {
                        "timestamp": "2026-12-10T01:01:00Z",
                        "type": "event_msg",
                        "payload": {
                            "type": "token_count",
                            "info": {
                                "total_token_usage": {
                                    "input_tokens": 1000,
                                    "cached_input_tokens": 400,
                                    "cache_write_input_tokens": 0,
                                    "output_tokens": 100,
                                    "total_tokens": 1100,
                                }
                            },
                        },
                    },
                    {
                        "timestamp": "2026-12-10T01:02:00Z",
                        "type": "event_msg",
                        "payload": {
                            "type": "token_count",
                            "info": {
                                "total_token_usage": {
                                    "input_tokens": 3000,
                                    "cached_input_tokens": 1900,
                                    "cache_write_input_tokens": 50,
                                    "output_tokens": 350,
                                    "total_tokens": 3350,
                                }
                            },
                        },
                    },
                    {
                        "timestamp": "2026-12-10T01:03:00Z",
                        "type": "turn_context",
                        "payload": {"model": "gpt-6.1-terra"},
                    },
                    {
                        "timestamp": "2026-12-10T01:04:00Z",
                        "type": "event_msg",
                        "payload": {
                            "type": "token_count",
                            "info": {
                                "total_token_usage": {
                                    "input_tokens": 6000,
                                    "cached_input_tokens": 4100,
                                    "cache_write_input_tokens": 150,
                                    "output_tokens": 600,
                                    "total_tokens": 6600,
                                }
                            },
                        },
                    },
                ],
            )
            usage = parse_codex_session(log_path)
            self.assertEqual(set(usage.buckets), {("gpt-6.2-sol", False), ("gpt-6.1-terra", False)})
            bucket_a = usage.buckets[("gpt-6.2-sol", False)]
            bucket_b = usage.buckets[("gpt-6.1-terra", False)]
            self.assertEqual((bucket_a.requests, bucket_a.input_tokens, bucket_a.cache_read_tokens, bucket_a.cache_write_tokens, bucket_a.output_tokens), (2, 1100, 1900, 50, 350))
            self.assertEqual((bucket_b.requests, bucket_b.input_tokens, bucket_b.cache_read_tokens, bucket_b.cache_write_tokens, bucket_b.output_tokens), (1, 800, 2200, 100, 250))

            self.assertEqual(sum(b.requests for b in usage.buckets.values()), usage.requests)
            self.assertEqual(sum(b.input_tokens for b in usage.buckets.values()), usage.input_tokens)
            self.assertEqual(sum(b.cache_read_tokens for b in usage.buckets.values()), usage.cache_read_tokens)
            self.assertEqual(sum(b.cache_write_tokens for b in usage.buckets.values()), usage.cache_write_tokens)
            self.assertEqual(sum(b.output_tokens for b in usage.buckets.values()), usage.output_tokens)

            pricing = price_session(
                usage,
                explicit=None,
                resolve=lambda m: resolve_pricing_profile(m, fallback="gpt-5-codex"),
            )
            self.assertEqual(pricing.primary_profile.name, "gpt-6.2-sol")
            self.assertEqual(pricing.profile_names, ["gpt-6.2-sol", "gpt-6.1-terra"])

    def test_codex_cached_exceeds_input_floors_at_zero_and_stem_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            log_path = Path(tmp) / "rollout-fallback-stem.jsonl"
            _write_jsonl(
                log_path,
                [
                    {
                        "timestamp": "2026-12-10T03:00:00Z",
                        "type": "event_msg",
                        "payload": {
                            "type": "token_count",
                            "info": {
                                "total_token_usage": {
                                    "input_tokens": 100,
                                    "cached_input_tokens": 250,
                                    "output_tokens": 10,
                                }
                            },
                        },
                    }
                ],
            )
            usage = parse_codex_session(log_path)
            self.assertEqual(usage.session_id, "rollout-fallback-stem")
            self.assertEqual(usage.input_tokens, 0)
            self.assertEqual(usage.cache_read_tokens, 250)
            self.assertEqual(usage.cache_write_1h_tokens, 0)
            self.assertEqual(usage.output_tokens, 10)
            self.assertEqual(usage.requests, 1)


class TestUsageMathAndSerialization(unittest.TestCase):
    """Verify hand-computed cache hit % and USD cost math plus to_dict()."""

    def test_hand_computed_hit_pct_cost_and_to_dict(self) -> None:
        # prompt_tokens = 100_000 + 700_000 + 200_000 = 1_000_000
        # cache_hit_pct = 700_000 / 1_000_000 * 100 = 70.0
        # cost with CLAUDE_PROFILE (uncached=3.00, cached=0.30, output=15.00):
        #   input:       100_000 * 3.00 / 1M          = 0.3000
        #   cache_read:  700_000 * 0.30 / 1M          = 0.2100
        #   cache_write: 200_000 * 3.00 * 1.25 / 1M   = 0.7500
        #   output:       50_000 * 15.00 / 1M         = 0.7500
        #   total                                     = 2.0100
        usage = SessionUsage(
            agent="claude-code",
            path="/tmp/s1.jsonl",
            session_id="s1",
            cwd="/tmp/proj",
            model="claude-4-sonnet",
            started="2026-12-10T01:00:00Z",
            ended="2026-12-10T01:10:00Z",
            requests=5,
            input_tokens=100_000,
            cache_read_tokens=700_000,
            cache_write_tokens=200_000,
            output_tokens=50_000,
            subagent_files=2,
        )
        self.assertEqual(usage.prompt_tokens, 1_000_000)
        self.assertEqual(usage.cache_hit_pct, 70.0)
        self.assertEqual(usage.cost_usd(CLAUDE_PROFILE), 2.01)

        without_profile = usage.to_dict()
        self.assertEqual(without_profile["cache_write_1h_tokens"], 0)
        self.assertEqual(without_profile["prompt_tokens"], 1_000_000)
        self.assertEqual(without_profile["cache_hit_pct"], 70.0)
        self.assertNotIn("cost_usd", without_profile)
        self.assertNotIn("pricing_profile", without_profile)

        with_profile = usage.to_dict(CLAUDE_PROFILE)
        self.assertEqual(with_profile["cost_usd"], 2.01)
        self.assertEqual(with_profile["pricing_profile"], "claude-4-sonnet")

    def test_zero_prompt_tokens_hit_pct(self) -> None:
        empty = SessionUsage(agent="codex", path="/tmp/e.jsonl", session_id="e")
        self.assertEqual(empty.prompt_tokens, 0)
        self.assertEqual(empty.cache_hit_pct, 0.0)
        self.assertEqual(empty.cost_usd(CODEX_PROFILE), 0.0)
        empty_pricing = price_session(
            empty,
            explicit=None,
            resolve=lambda m: resolve_pricing_profile(m, fallback="gpt-5-codex"),
        )
        self.assertEqual(empty_pricing.cost_usd, 0.0)
        self.assertEqual(empty_pricing.primary_profile.name, "gpt-5-codex")


class TestDiscoveryAndRendering(unittest.TestCase):
    """Verify session discovery, ordering, filtering, dispatch, and text rendering."""

    def test_find_sessions_ordering_cwd_agent_limit_and_missing_dirs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            target_cwd = str(home / "Work" / "tok.flame")
            other_cwd = str(home / "Work" / "other")

            # Missing dirs -> empty list, never raises.
            self.assertEqual(find_sessions(target_cwd, home=home), [])

            # Create Claude project dir with mismatched case to verify case-insensitive match.
            claude_dir = home / ".claude" / "projects" / claude_project_key(target_cwd).lower()
            c_old = claude_dir / "claude-old.jsonl"
            c_new = claude_dir / "claude-new.jsonl"
            c_sub = claude_dir / "claude-new" / "subagents" / "agent-1.jsonl"
            _write_jsonl(c_old, [{"type": "assistant", "timestamp": "2026-12-10T00:01:00Z"}])
            _write_jsonl(c_new, [{"type": "assistant", "timestamp": "2026-12-10T00:04:00Z"}])
            _write_jsonl(c_sub, [{"type": "assistant", "timestamp": "2026-12-10T00:05:00Z"}])

            # Create Codex rollouts (matching cwd and non-matching cwd).
            codex_day = home / ".codex" / "sessions" / "2026" / "12" / "10"
            x_match_mid = codex_day / "rollout-2026-12-10T00-02-00-mid.jsonl"
            x_other = codex_day / "rollout-2026-12-10T00-03-00-other.jsonl"
            x_match_newest = codex_day / "rollout-2026-12-10T00-06-00-top.jsonl"

            _write_jsonl(
                x_match_mid,
                [{"type": "session_meta", "payload": {"id": "x-mid", "cwd": target_cwd}}],
            )
            _write_jsonl(
                x_other,
                [{"type": "session_meta", "payload": {"id": "x-other", "cwd": other_cwd}}],
            )
            _write_jsonl(
                x_match_newest,
                [{"type": "session_meta", "payload": {"id": "x-top", "cwd": target_cwd}}],
            )

            # Set explicit deterministic mtimes.
            os.utime(c_old, (1_700_000_100, 1_700_000_100))
            os.utime(x_match_mid, (1_700_000_200, 1_700_000_200))
            os.utime(x_other, (1_700_000_300, 1_700_000_300))
            os.utime(c_new, (1_700_000_400, 1_700_000_400))
            os.utime(c_sub, (1_700_000_500, 1_700_000_500))
            os.utime(x_match_newest, (1_700_000_600, 1_700_000_600))

            # Auto: newest first, excluding x_other and subagent jsonl.
            all_found = find_sessions(target_cwd, home=home, agent="auto", limit=10)
            self.assertEqual(
                all_found,
                [
                    ("codex", x_match_newest),
                    ("claude-code", c_new),
                    ("codex", x_match_mid),
                    ("claude-code", c_old),
                ],
            )

            # Prebuilt Codex index returns identical results.
            index = build_codex_index(home)
            self.assertEqual([p for _, p, _ in index], [x_match_newest, x_other, x_match_mid])
            self.assertEqual(
                find_sessions(target_cwd, home=home, agent="auto", limit=10, codex_index=index),
                all_found,
            )

            # Limit respected.
            self.assertEqual(
                find_sessions(target_cwd, home=home, agent="auto", limit=2),
                [("codex", x_match_newest), ("claude-code", c_new)],
            )
            self.assertEqual(find_sessions(target_cwd, home=home, limit=0), [])

            # Agent filters.
            self.assertEqual(
                find_sessions(target_cwd, home=home, agent="claude-code", limit=10),
                [("claude-code", c_new), ("claude-code", c_old)],
            )
            self.assertEqual(
                find_sessions(target_cwd, home=home, agent="codex", limit=10),
                [("codex", x_match_newest), ("codex", x_match_mid)],
            )
            self.assertEqual(
                find_sessions(target_cwd, home=home, agent="codex", limit=1),
                [("codex", x_match_newest)],
            )

            # searched_locations reports expected paths.
            auto_locs = searched_locations(target_cwd, home=home, agent="auto")
            self.assertEqual(len(auto_locs), 2)
            self.assertIn(claude_project_key(target_cwd), auto_locs[0])
            self.assertIn("rollout-*.jsonl", auto_locs[1])
            self.assertEqual(
                len(searched_locations(target_cwd, home=home, agent="claude-code")), 1
            )
            self.assertEqual(len(searched_locations(target_cwd, home=home, agent="codex")), 1)

            # load_session dispatches cleanly and rejects unknown agent.
            loaded_codex = load_session("codex", x_match_newest)
            self.assertEqual(loaded_codex.session_id, "x-top")
            loaded_claude = load_session("claude-code", c_new)
            self.assertEqual(loaded_claude.session_id, "claude-new")
            with self.assertRaises(ValueError):
                load_session("unknown", c_new)

    def test_read_codex_cwd_stops_after_20_records(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "rollout-late-meta.jsonl"
            filler = [{"type": "event_msg", "payload": {"type": "other"}} for _ in range(20)]
            filler.append({"type": "session_meta", "payload": {"cwd": "/late/cwd"}})
            _write_jsonl(path, filler)
            self.assertIsNone(_read_codex_cwd(path))

    def test_render_text_and_list_text(self) -> None:
        self.assertEqual(render_session_list_text([]), "No sessions found.")

        u1 = SessionUsage(
            agent="claude-code",
            path="/fake/sess1.jsonl",
            session_id="abcdef1234567890",
            cwd="/fake/work",
            model="claude-4-sonnet",
            started="2026-12-10T01:00:00Z",
            ended="2026-12-10T01:15:30Z",
            requests=12,
            input_tokens=1000,
            cache_read_tokens=8000,
            cache_write_tokens=1000,
            output_tokens=500,
            subagent_files=2,
        )
        u2 = SessionUsage(
            agent="codex",
            path="/fake/rollout.jsonl",
            session_id="9876543210fedcba",
            model="gpt-5-codex",
            started="2026-12-09T20:00:00Z",
            ended="2026-12-09T20:30:45Z",
            requests=4,
            input_tokens=2000,
            cache_read_tokens=6000,
            cache_write_tokens=0,
            output_tokens=1000,
        )

        p1 = _fixed_pricing(u1, CLAUDE_PROFILE)
        p2 = _fixed_pricing(u2, CODEX_PROFILE)

        detail = render_session_text(u1, p1)
        self.assertIn("claude-code", detail)
        self.assertIn("abcdef1234567890", detail)
        self.assertIn("Cwd:             /fake/work", detail)
        self.assertIn("claude-4-sonnet", detail)
        self.assertIn("12 (+2 subagent transcripts)", detail)
        self.assertIn("10,000", detail)
        self.assertIn("80.00%", detail)
        self.assertIn(f"${u1.cost_usd(CLAUDE_PROFILE):.4f}", detail)
        self.assertNotIn("\x1b", detail)

        table = render_session_list_text([(u1, p1), (u2, p2)])
        self.assertIn("2026-12-10T01:15", table)
        self.assertIn("2026-12-09T20:30", table)
        self.assertIn("abcdef12", table)
        self.assertNotIn("abcdef1234567890", table)
        self.assertIn("98765432", table)
        self.assertIn("80.00%", table)
        self.assertIn("75.00%", table)
        self.assertNotIn("\x1b", table)


if __name__ == "__main__":
    unittest.main()
