"""Standalone SVG and shields.io JSON badge renderer for tokflame."""

from __future__ import annotations

import html
import json
import unicodedata

# Verdana 11px character advance widths in px (printable ASCII 32..126 plus U+00B7).
_CHAR_WIDTHS: dict[str, float] = {
    " ": 3.87,
    "!": 4.33,
    '"': 5.05,
    "#": 9.0,
    "$": 7.0,
    "%": 11.84,
    "&": 7.99,
    "'": 2.95,
    "(": 4.99,
    ")": 4.99,
    "*": 7.0,
    "+": 9.0,
    ",": 4.0,
    "-": 4.99,
    ".": 4.0,
    "/": 4.99,
    "0": 7.0,
    "1": 7.0,
    "2": 7.0,
    "3": 7.0,
    "4": 7.0,
    "5": 7.0,
    "6": 7.0,
    "7": 7.0,
    "8": 7.0,
    "9": 7.0,
    ":": 4.99,
    ";": 4.99,
    "<": 9.0,
    "=": 9.0,
    ">": 9.0,
    "?": 5.99,
    "@": 11.0,
    "A": 7.52,
    "B": 7.54,
    "C": 7.68,
    "D": 8.48,
    "E": 6.96,
    "F": 6.32,
    "G": 8.53,
    "H": 8.27,
    "I": 4.63,
    "J": 5.0,
    "K": 7.62,
    "L": 6.12,
    "M": 9.27,
    "N": 8.23,
    "O": 8.66,
    "P": 6.63,
    "Q": 8.66,
    "R": 7.65,
    "S": 7.52,
    "T": 6.78,
    "U": 8.05,
    "V": 7.52,
    "W": 10.88,
    "X": 7.54,
    "Y": 6.77,
    "Z": 7.54,
    "[": 4.99,
    "\\": 4.99,
    "]": 4.99,
    "^": 9.0,
    "_": 7.0,
    "`": 7.0,
    "a": 6.61,
    "b": 6.85,
    "c": 5.73,
    "d": 6.85,
    "e": 6.55,
    "f": 3.87,
    "g": 6.85,
    "h": 6.96,
    "i": 3.02,
    "j": 3.79,
    "k": 6.51,
    "l": 3.02,
    "m": 10.7,
    "n": 6.96,
    "o": 6.68,
    "p": 6.85,
    "q": 6.85,
    "r": 4.69,
    "s": 5.73,
    "t": 4.33,
    "u": 6.96,
    "v": 6.51,
    "w": 9.0,
    "x": 6.51,
    "y": 6.51,
    "z": 5.78,
    "{": 7.0,
    "|": 4.99,
    "}": 7.0,
    "~": 9.0,
    "\u00b7": 4.0,
}

_FALLBACK_WIDTH = 7.0
_WIDE_FALLBACK_WIDTH = _CHAR_WIDTHS["m"]

_TOKEN_UNITS: tuple[tuple[int, str], ...] = (
    (1_000, "k"),
    (1_000_000, "M"),
    (1_000_000_000, "B"),
    (1_000_000_000_000, "T"),
)


def format_tokens(n: int) -> str:
    """Format a token count compactly (e.g. 3240 -> '3.2k', 999500 -> '1M')."""
    if n <= 0:
        return "0"
    if n < 1_000:
        return str(n)

    unit_idx = 0
    while True:
        divisor, suffix = _TOKEN_UNITS[unit_idx]
        # Half-up integer rounding avoids float drift and banker's rounding (1_250_000 -> "1.3M").
        if n < 100 * divisor:
            tenths = (n * 10 + divisor // 2) // divisor
            if tenths >= 1000:
                return f"100{suffix}"
            whole, frac = divmod(tenths, 10)
            return f"{whole}{suffix}" if frac == 0 else f"{whole}.{frac}{suffix}"

        whole = (n + divisor // 2) // divisor
        if whole < 1000 or unit_idx == len(_TOKEN_UNITS) - 1:
            return f"{whole}{suffix}"
        unit_idx += 1


def badge_message(cold_tokens: int, grade: str) -> str:
    """Build the right-hand badge message combining cold token count and grade."""
    return f"{format_tokens(cold_tokens)} tok \u00b7 {grade}"


def badge_color(score: int) -> str:
    """Map a numeric score to its hex badge color."""
    if score >= 85:
        return "#4c1"
    if score >= 65:
        return "#dfb317"
    return "#e05d44"


def shields_color(score: int) -> str:
    """Map a numeric score to its shields.io named color."""
    if score >= 85:
        return "brightgreen"
    if score >= 65:
        return "yellow"
    return "red"


def text_width(text: str) -> float:
    """Estimate rendered width in px for Verdana 11px text."""
    total = 0.0
    for ch in text:
        width = _CHAR_WIDTHS.get(ch)
        if width is None:
            is_wide = unicodedata.east_asian_width(ch) in ("W", "F")
            width = _WIDE_FALLBACK_WIDTH if is_wide else _FALLBACK_WIDTH
        total += width
    return total


def render_badge_svg(label: str, message: str, color: str) -> str:
    """Render a standalone shields.io flat-style SVG badge."""
    label_w = text_width(label)
    message_w = text_width(message)
    left_w = round(label_w) + 10
    right_w = round(message_w) + 10
    total_w = left_w + right_w

    # Coordinates are in tenths of a px because text elements use transform="scale(.1)".
    left_x = left_w * 5
    right_x = left_w * 10 + right_w * 5
    label_len = round(label_w * 10)
    message_len = round(message_w * 10)

    esc_label = html.escape(label, quote=True)
    esc_message = html.escape(message, quote=True)
    esc_title = f"{esc_label}: {esc_message}"
    esc_color = html.escape(color, quote=True)

    return "\n".join(
        (
            f'<svg xmlns="http://www.w3.org/2000/svg" width="{total_w}" height="20" '
            f'role="img" aria-label="{esc_title}">',
            f"  <title>{esc_title}</title>",
            '  <linearGradient id="s" x2="0" y2="100%">',
            '    <stop offset="0" stop-color="#bbb" stop-opacity=".1"/>',
            '    <stop offset="1" stop-opacity=".1"/>',
            "  </linearGradient>",
            '  <clipPath id="r">',
            f'    <rect width="{total_w}" height="20" rx="3" fill="#fff"/>',
            "  </clipPath>",
            '  <g clip-path="url(#r)">',
            f'    <rect width="{left_w}" height="20" fill="#555"/>',
            f'    <rect x="{left_w}" width="{right_w}" height="20" fill="{esc_color}"/>',
            f'    <rect width="{total_w}" height="20" fill="url(#s)"/>',
            "  </g>",
            '  <g fill="#fff" text-anchor="middle" '
            'font-family="Verdana,Geneva,DejaVu Sans,sans-serif" '
            'text-rendering="geometricPrecision" font-size="110">',
            f'    <text aria-hidden="true" x="{left_x}" y="150" fill="#010101" '
            f'fill-opacity=".3" transform="scale(.1)" '
            f'textLength="{label_len}">{esc_label}</text>',
            f'    <text x="{left_x}" y="140" transform="scale(.1)" fill="#fff" '
            f'textLength="{label_len}">{esc_label}</text>',
            f'    <text aria-hidden="true" x="{right_x}" y="150" fill="#010101" '
            f'fill-opacity=".3" transform="scale(.1)" '
            f'textLength="{message_len}">{esc_message}</text>',
            f'    <text x="{right_x}" y="140" transform="scale(.1)" fill="#fff" '
            f'textLength="{message_len}">{esc_message}</text>',
            "  </g>",
            "</svg>",
        )
    )


def render_shields_json(label: str, message: str, color: str) -> str:
    """Render a shields.io endpoint JSON string."""
    payload: dict[str, int | str] = {
        "schemaVersion": 1,
        "label": label,
        "message": message,
        "color": color,
    }
    return json.dumps(payload, ensure_ascii=False)
