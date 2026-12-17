"""Compare tokflame's zero-dependency estimator with tiktoken's `o200k_base` encoding.

Usage:
    pip install tiktoken
    python scripts/tokenizer_accuracy.py                  # table on stdout
    python scripts/tokenizer_accuracy.py --format markdown
    python scripts/tokenizer_accuracy.py --max-total-error 10 --max-category-error 25

The corpus is built from files in this repository (Markdown docs, Python source), the
built-in demo workspace (agent rule files, SKILL.md, MCP tool schemas) and a few fixed
samples (Traditional and Simplified Chinese, Japanese, Korean, base64, hex ids). Rows marked
"(held out)" are samples the estimator was not tuned on. Nothing is downloaded except the
encoding file that tiktoken fetches on first use.

Only `o200k_base` (OpenAI) is measured. Anthropic and Google do not publish their
tokenizers, so the estimator's Claude and Gemini counts are not checked here.

Exit codes: 0 within limits, 1 a limit was exceeded, 2 tiktoken or its encoding is missing.
"""

from __future__ import annotations

import argparse
import base64
import contextlib
import hashlib
import json
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from tokflame.fixtures import build_demo_workspace_files
from tokflame.tokenizer import _PRETOKEN_RE, _estimate_plain, _han_rate, count_tokens

REPO_ROOT = Path(__file__).resolve().parents[1]

_CJK_SAMPLES: tuple[str, ...] = (
    "請在送出合併請求之前執行完整的單元測試與型別檢查，並確認沒有任何密鑰或個人資料出現在測試資料中。",
    "這個專案使用台灣時區記錄每日的交易紀錄，所有時間戳記都必須轉換成協調世界時之後再寫入資料庫。",
    "如果工具回傳的結果超過一萬個字元，請先摘要重點，再把完整內容存成檔案，避免占滿上下文視窗。",
    "変更をコミットする前に、すべてのテストが通ることを確認してください。設定ファイルは手で編集しないこと。",
    # Longer passages written for this benchmark. Held out: not used to fit the estimator.
    "## 開發規範\n\n"
    "1. 所有新功能都必須附上單元測試，覆蓋率不得低於百分之八十。\n"
    "2. 提交訊息請用英文撰寫，第一行不超過七十二個字元，內文說明修改原因而不是修改內容。\n"
    "3. 不要直接修改 `config/production.yaml`，改動設定請先在測試環境驗證，再由維護者合併。\n"
    "4. 遇到相依套件版本衝突時，先查看變更紀錄，確認沒有破壞性變更之後才升級。\n\n"
    "程式碼審查時，請特別注意錯誤處理、邊界條件以及執行緒安全。若函式超過五十行，"
    "請考慮拆成較小的單元，讓每個函式只負責一件事。",
    "我們的回測框架會先讀取歷史行情資料，依照策略設定產生進出場訊號，再以逐筆成交的方式模擬下單。"
    "手續費與交易稅都會計入成本，滑價則依照當時的買賣價差估算。回測結束後，系統會輸出報酬率、"
    "最大回撤、勝率與盈虧比等指標，並把每一筆交易明細存成試算表，方便事後檢查。",
    "所有接口返回的时间均为协调世界时，客户端需要自行转换为本地时区。请求失败时，服务器会返回统一格式的错误对象，"
    "其中包含错误代码、可读的错误信息以及用于排查问题的请求编号。调用方应当根据错误代码决定是否重试，"
    "不要依赖错误信息的文字内容。",
    "このリポジトリでは、プルリクエストを作成する前に必ずリンターと型チェックを実行してください。"
    "大きな変更を加える場合は、まずイシューを立てて設計について相談してから実装に取りかかるようにしましょう。"
    "ドキュメントの更新も忘れずに行ってください。",
    "이 저장소에 기여하기 전에 기여 가이드를 읽어 주세요. 모든 변경 사항은 테스트를 통과해야 하며, "
    "커밋 메시지는 변경 이유를 명확하게 설명해야 합니다. 큰 기능을 추가할 때는 먼저 이슈를 열어 논의해 주세요.",
    "部署脚本会先检查当前分支是否干净，然后构建容器镜像并推送到私有仓库。上线之前，请在预发布环境里跑一遍冒烟测试，"
    "确认登录、下单和支付这三个核心流程都正常。如果监控面板上的错误率在十分钟内超过百分之一，就立即回滚到上一个版本，"
    "并在群里通知值班同事。",
)


# The estimator's constants were chosen on these samples' o200k_base counts (README, docs,
# src/tokflame, the demo workspace, CJK samples 1-4 and 7, and the base64 blobs). Samples
# marked held_out were not used for tuning and are reported in their own rows, so the table
# shows how the estimate does on text it was not tuned on.
_FITTED_CJK_SAMPLES = frozenset({1, 2, 3, 4, 7})


@dataclass(frozen=True, slots=True)
class Sample:
    category: str
    name: str
    text: str
    held_out: bool = False

    @property
    def group(self) -> str:
        return f"{self.category} (held out)" if self.held_out else self.category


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

    # Not used to fit the estimator: CONTRIBUTING.md and the design notes under docs/superpowers.
    held_out_md = [repo_root / "CONTRIBUTING.md", *sorted((repo_root / "docs" / "superpowers").rglob("*.md"))]
    for path in held_out_md:
        if path.is_file():
            rel = path.relative_to(repo_root).as_posix()
            samples.append(Sample("markdown-docs", rel, path.read_text(encoding="utf-8"), held_out=True))

    for path in sorted((repo_root / "src" / "tokflame").rglob("*.py")):
        if "__pycache__" in path.parts:
            continue
        rel = path.relative_to(repo_root).as_posix()
        samples.append(Sample("python-code", rel, path.read_text(encoding="utf-8")))
    for path in sorted((repo_root / "tests").glob("*.py")):
        rel = path.relative_to(repo_root).as_posix()
        samples.append(Sample("python-code", rel, path.read_text(encoding="utf-8"), held_out=True))

    for i, text in enumerate(_CJK_SAMPLES, 1):
        samples.append(Sample("cjk-text", f"cjk-{i}", text, held_out=i not in _FITTED_CJK_SAMPLES))

    ids = [hashlib.sha256(f"id-{i}".encode()).hexdigest() for i in range(40)]
    uuids = [
        "-".join((h[:8], h[8:12], h[12:16], h[16:20], h[20:32]))
        for h in (hashlib.md5(f"uuid-{i}".encode()).hexdigest() for i in range(40))
    ]
    samples.append(Sample("hex-and-ids", "sha256-hashes", "\n".join(ids), held_out=True))
    samples.append(Sample("hex-and-ids", "uuids", json.dumps({"ids": uuids}, indent=2), held_out=True))

    for size in (600, 3_000, 20_000):
        blob = b"".join(hashlib.sha256(f"{size}-{i}".encode()).digest() for i in range(size // 32 + 1))
        samples.append(Sample("base64-blob", f"base64-{size}B", base64.b64encode(blob[:size]).decode()))
    return samples


def measure(samples: list[Sample], exact_count: Callable[[str], int]) -> list[CategoryResult]:
    grouped: dict[str, list[tuple[Sample, int, int]]] = {}
    for sample in samples:
        exact = exact_count(sample.text)
        estimate = count_tokens(sample.text, prefer_heuristic=True)
        grouped.setdefault(sample.group, []).append((sample, exact, estimate))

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


def piece_class(piece: str) -> str:
    """Kind of pre-tokenizer piece, for the `--breakdown` table."""
    first = piece[0]
    if first.isdigit():
        return "digits"
    if piece.isspace():
        return "newlines" if ("\n" in piece or "\r" in piece) else "spaces"
    core = piece if first.isalpha() else piece[1:]
    if core and core[0].isalpha():
        non_ascii = any(ord(ch) >= 128 for ch in core)
        if first.isalpha():
            kind = "word (bare)"
        elif first == " ":
            kind = "word (after space)"
        else:
            kind = "word (after mark)"
        return kind + (" non-ASCII" if non_ascii else "")
    if any(ord(ch) >= 128 for ch in piece):
        return "symbols non-ASCII"
    return "punctuation"


def word_shape(piece: str) -> str | None:
    """Position, letter case and length of an ASCII word piece ("mark lower 4-6"), else None."""
    first = piece[0]
    core = piece if first.isalpha() else piece[1:]
    if not core or not core.isascii() or not core.isalpha():
        return None
    where = "bare" if first.isalpha() else ("space" if first == " " else "mark")
    if core.isupper():
        case = "UPPER" if len(core) > 1 else "Capital"
    elif core[0].isupper():
        case = "Capital"
    else:
        case = "lower"
    n = len(core)
    size = "1-3" if n <= 3 else "4-6" if n <= 6 else "7-9" if n <= 9 else "10+"
    return f"{where} {case} {size}"


def punct_shape(piece: str) -> str | None:
    """Length, leading space and newline tail of an ASCII punctuation piece ('space 2 +nl'), else None."""
    if piece_class(piece) != "punctuation":
        return None
    body = piece.lstrip(" ")
    marks = body.rstrip("\r\n")
    newlines = len(body) - len(marks)
    size = str(len(marks)) if len(marks) <= 3 else "4+"
    tail = "" if not newlines else " +nl" if newlines == 1 else " +nl2"
    repeated = " same" if len(marks) > 1 and len(set(marks)) == 1 else ""
    return f"{'space' if piece.startswith(' ') else 'bare'} {size}{repeated}{tail}"


def breakdown(samples: list[Sample], category: str, encode: Callable[[str], list[int]], top: int = 25) -> str:
    """Exact vs estimated tokens per pre-tokenizer piece kind, and the pieces off by the most.

    o200k_base encodes each pre-tokenizer piece on its own, so the exact count of a piece is
    its count in the text, as long as tokflame's split matches the encoding's; the line
    "pieces summed" vs "whole texts" shows whether it does.
    """
    by_class: dict[str, list[float]] = {}
    by_piece: dict[str, list[float]] = {}
    by_shape: dict[str, list[float]] = {}
    whole = 0
    for sample in samples:
        if sample.group != category:
            continue
        whole += len(encode(sample.text))
        han = _han_rate(sample.text)
        for match in _PRETOKEN_RE.finditer(sample.text):
            piece = match.group(0)
            exact = len(encode(piece))
            est = _estimate_plain(piece, han)
            row = by_class.setdefault(piece_class(piece), [0, 0.0, 0])
            row[0] += 1
            row[1] += est
            row[2] += exact
            shape = word_shape(piece) or punct_shape(piece)
            if shape:
                srow = by_shape.setdefault(shape, [0, 0.0, 0])
                srow[0] += 1
                srow[1] += est
                srow[2] += exact
            prow = by_piece.setdefault(piece, [0, 0.0, 0])
            prow[0] += 1
            prow[1] += est
            prow[2] += exact
    lines = [f"Breakdown of {category}", "", "| Piece kind | Pieces | o200k_base | Estimate | Difference |", "|---|---|---|---|---|"]
    for kind, (n, est, exact) in sorted(by_class.items(), key=lambda kv: -abs(kv[1][1] - kv[1][2])):
        lines.append(f"| {kind} | {n:,} | {exact:,} | {est:,.0f} | {est - exact:+,.0f} |")
    summed = sum(r[2] for r in by_class.values())
    lines += ["", f"pieces summed: {summed:,} o200k tokens; whole texts: {whole:,}", ""]
    lines += ["| Word or punctuation shape | Pieces | o200k_base | Estimate | Difference |", "|---|---|---|---|---|"]
    for shape, (n, est, exact) in sorted(by_shape.items()):
        lines.append(f"| {shape} | {n:,} | {exact:,} | {est:,.0f} | {est - exact:+,.0f} |")
    lines.append("")
    lines += ["| Piece | Count | o200k_base each | Estimate each | Difference |", "|---|---|---|---|---|"]
    worst = sorted(by_piece.items(), key=lambda kv: -abs(kv[1][1] - kv[1][2]))[:top]
    for piece, (n, est, exact) in worst:
        shown = json.dumps(piece, ensure_ascii=False).replace("|", "\\|")
        lines.append(f"| `{shown}` | {n:,} | {exact / n:.2f} | {est / n:.2f} | {est - exact:+,.0f} |")
    return "\n".join(lines)


def _load_encoding() -> Callable[[str], list[int]] | None:
    try:
        import tiktoken  # type: ignore[import-not-found]

        enc = tiktoken.get_encoding("o200k_base")
    except Exception as exc:  # any failure means "cannot measure here"
        print(f"tiktoken o200k_base is not available: {exc}", file=sys.stderr)
        return None
    return lambda text: list(enc.encode(text, disallowed_special=()))


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            with contextlib.suppress(Exception):
                stream.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--format", choices=("text", "markdown"), default="text")
    parser.add_argument("--max-total-error", type=float, default=None, help="fail above this |%%| overall")
    parser.add_argument("--max-category-error", type=float, default=None, help="fail above this |%%| per category")
    parser.add_argument(
        "--max-error",
        metavar="CATEGORY=PCT",
        action="append",
        default=[],
        help="tighter limit for one category and its held-out samples, e.g. markdown-docs=9 (repeatable)",
    )
    parser.add_argument(
        "--breakdown",
        metavar="CATEGORY",
        action="append",
        default=[],
        help="also show exact vs estimated tokens per piece kind for this category (repeatable)",
    )
    args = parser.parse_args(argv)
    limits: dict[str, float] = {}
    for spec in args.max_error:
        name, sep, pct = spec.partition("=")
        try:
            limits[name.strip()] = float(pct)
        except ValueError:
            sep = ""
        if not sep:
            parser.error(f"--max-error expects CATEGORY=PCT, got {spec!r}")

    encode = _load_encoding()
    if encode is None:
        return 2
    corpus = build_corpus()
    results = measure(corpus, lambda text: len(encode(text)))
    print(render(results, args.format))
    for category in args.breakdown:
        print()
        print(breakdown(corpus, category, encode))

    failed = False
    total = total_error_pct(results)
    if args.max_total_error is not None and abs(total) > args.max_total_error:
        print(f"FAIL: total error {total:+.1f}% exceeds ±{args.max_total_error}%", file=sys.stderr)
        failed = True
    for r in results:
        base = r.category.removesuffix(" (held out)")
        limit = limits.get(r.category, limits.get(base, args.max_category_error))
        if limit is not None and abs(r.error_pct) > limit:
            print(f"FAIL: {r.category} error {r.error_pct:+.1f}% exceeds ±{limit}%", file=sys.stderr)
            failed = True
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
