"""Compare tokflame's zero-dependency estimator with tiktoken's `o200k_base` encoding.

Usage:
    pip install tiktoken
    python scripts/tokenizer_accuracy.py                  # table on stdout
    python scripts/tokenizer_accuracy.py --format markdown
    python scripts/tokenizer_accuracy.py --max-total-error 10 --max-category-error 25

The corpus is built from files in this repository (Markdown docs, Python source), the
built-in demo workspace (agent rule files, SKILL.md, MCP tool schemas) and a few fixed
samples (Traditional Chinese, Japanese, base64). Nothing is downloaded except the
encoding file that tiktoken fetches on first use.

Only `o200k_base` (OpenAI) is measured. Anthropic and Google do not publish their
tokenizers, so the estimator's Claude and Gemini counts are not checked here.

Exit codes: 0 within limits, 1 a limit was exceeded, 2 tiktoken or its encoding is missing.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from tokflame.fixtures import build_demo_workspace_files
from tokflame.tokenizer import count_tokens

REPO_ROOT = Path(__file__).resolve().parents[1]

_CJK_SAMPLES: tuple[str, ...] = (
    "請在送出合併請求之前執行完整的單元測試與型別檢查，並確認沒有任何密鑰或個人資料出現在測試資料中。",
    "這個專案使用台灣時區記錄每日的交易紀錄，所有時間戳記都必須轉換成協調世界時之後再寫入資料庫。",
    "如果工具回傳的結果超過一萬個字元，請先摘要重點，再把完整內容存成檔案，避免占滿上下文視窗。",
    "変更をコミットする前に、すべてのテストが通ることを確認してください。設定ファイルは手で編集しないこと。",
)


@dataclass(frozen=True, slots=True)
class Sample:
    category: str
    name: str
    text: str


@dataclass(frozen=True, slots=True)
class CategoryResult:
    category: str
    samples: int
    chars: int
    exact: int
    estimate: int
    worst_sample: str
    worst_error_pct: float

    @property
    def error_pct(self) -> float:
        return _pct(self.estimate, self.exact)


def _pct(estimate: int, exact: int) -> float:
    return 0.0 if exact == 0 else (estimate - exact) * 100.0 / exact


def _mcp_tool_texts(files: dict[str, str]) -> list[Sample]:
    """Each MCP tool definition in the demo workspace, serialized as an agent would receive it."""
    out: list[Sample] = []
    for path, raw in sorted(files.items()):
        if not path.endswith("mcp.json"):
            continue
        data: Any = json.loads(raw)
        for server, definition in sorted((data.get("mcpServers") or {}).items()):
            for tool in definition.get("tools") or []:
                # Same serialization the scanner counts (scanner.py, json.dumps with default separators)
                text = json.dumps(tool, ensure_ascii=False)
                out.append(Sample("mcp-json-schema", f"{server}/{tool.get('name', '?')}", text))
    return out


def build_corpus(repo_root: Path = REPO_ROOT) -> list[Sample]:
    samples: list[Sample] = []
    demo = build_demo_workspace_files()
    for demo_path, text in sorted(demo.items()):
        if demo_path.endswith(".md"):
            samples.append(Sample("agent-rules-and-skills", f"demo:{demo_path}", text))
    samples.extend(_mcp_tool_texts(demo))

    for path in sorted([repo_root / "README.md", *(repo_root / "docs").glob("*.md")]):
        if path.is_file():
            rel = path.relative_to(repo_root).as_posix()
            samples.append(Sample("markdown-docs", rel, path.read_text(encoding="utf-8")))

    for path in sorted((repo_root / "src" / "tokflame").glob("*.py")):
        rel = path.relative_to(repo_root).as_posix()
        samples.append(Sample("python-code", rel, path.read_text(encoding="utf-8")))

    for i, text in enumerate(_CJK_SAMPLES, 1):
        samples.append(Sample("cjk-text", f"cjk-{i}", text))

    for size in (600, 3_000, 20_000):
        blob = b"".join(hashlib.sha256(f"{size}-{i}".encode()).digest() for i in range(size // 32 + 1))
        samples.append(Sample("base64-blob", f"base64-{size}B", base64.b64encode(blob[:size]).decode()))
    return samples


def measure(samples: list[Sample], exact_count: Callable[[str], int]) -> list[CategoryResult]:
    grouped: dict[str, list[tuple[Sample, int, int]]] = {}
    for sample in samples:
        exact = exact_count(sample.text)
        estimate = count_tokens(sample.text, prefer_heuristic=True)
        grouped.setdefault(sample.category, []).append((sample, exact, estimate))

    results: list[CategoryResult] = []
    for category, rows in grouped.items():
        worst = max(rows, key=lambda r: abs(_pct(r[2], r[1])))
        results.append(
            CategoryResult(
                category=category,
                samples=len(rows),
                chars=sum(len(r[0].text) for r in rows),
                exact=sum(r[1] for r in rows),
                estimate=sum(r[2] for r in rows),
                worst_sample=worst[0].name,
                worst_error_pct=_pct(worst[2], worst[1]),
            )
        )
    return results


def total_error_pct(results: list[CategoryResult]) -> float:
    return _pct(sum(r.estimate for r in results), sum(r.exact for r in results))


def render(results: list[CategoryResult], fmt: str) -> str:
    header = ("Category", "Samples", "Chars", "o200k_base", "Estimate", "Error", "Worst sample")
    rows = [
        (
            r.category,
            str(r.samples),
            f"{r.chars:,}",
            f"{r.exact:,}",
            f"{r.estimate:,}",
            f"{r.error_pct:+.1f}%",
            f"{r.worst_sample} ({r.worst_error_pct:+.1f}%)",
        )
        for r in results
    ]
    exact_total = sum(r.exact for r in results)
    est_total = sum(r.estimate for r in results)
    rows.append(
        (
            "TOTAL",
            str(sum(r.samples for r in results)),
            f"{sum(r.chars for r in results):,}",
            f"{exact_total:,}",
            f"{est_total:,}",
            f"{total_error_pct(results):+.1f}%",
            "",
        )
    )
    if fmt == "markdown":
        lines = ["| " + " | ".join(header) + " |", "|" + "---|" * len(header)]
        lines += ["| " + " | ".join(row) + " |" for row in rows]
        return "\n".join(lines)
    widths = [max(len(h), *(len(row[i]) for row in rows)) for i, h in enumerate(header)]
    lines = ["  ".join(h.ljust(widths[i]) for i, h in enumerate(header))]
    lines += ["  ".join(cell.ljust(widths[i]) for i, cell in enumerate(row)) for row in rows]
    return "\n".join(lines)


def _load_encoder() -> Callable[[str], int] | None:
    try:
        import tiktoken  # type: ignore[import-not-found]

        enc = tiktoken.get_encoding("o200k_base")
    except Exception as exc:  # any failure means "cannot measure here"
        print(f"tiktoken o200k_base is not available: {exc}", file=sys.stderr)
        return None
    return lambda text: len(enc.encode(text, disallowed_special=()))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--format", choices=("text", "markdown"), default="text")
    parser.add_argument("--max-total-error", type=float, default=None, help="fail above this |%%| overall")
    parser.add_argument("--max-category-error", type=float, default=None, help="fail above this |%%| per category")
    args = parser.parse_args(argv)

    exact_count = _load_encoder()
    if exact_count is None:
        return 2
    results = measure(build_corpus(), exact_count)
    print(render(results, args.format))

    failed = False
    total = total_error_pct(results)
    if args.max_total_error is not None and abs(total) > args.max_total_error:
        print(f"FAIL: total error {total:+.1f}% exceeds ±{args.max_total_error}%", file=sys.stderr)
        failed = True
    if args.max_category_error is not None:
        for r in results:
            if abs(r.error_pct) > args.max_category_error:
                print(
                    f"FAIL: {r.category} error {r.error_pct:+.1f}% exceeds ±{args.max_category_error}%",
                    file=sys.stderr,
                )
                failed = True
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
