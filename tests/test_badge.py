"""Unit tests for tokflame.badge."""

from __future__ import annotations

import json
import re
import unittest
import xml.etree.ElementTree as ET

from tokflame.badge import (
    badge_color,
    badge_message,
    format_tokens,
    render_badge_svg,
    render_shields_json,
    shields_color,
    text_width,
)

_SVG_NS = "{http://www.w3.org/2000/svg}"


class FormatTokensTest(unittest.TestCase):
    """Tests for format_tokens formatting and rounding boundaries."""

    def test_boundaries_and_examples(self) -> None:
        cases = [
            (-500, "0"),
            (-1, "0"),
            (0, "0"),
            (850, "850"),
            (999, "999"),
            (1_000, "1k"),
            (3_000, "3k"),
            (3_240, "3.2k"),
            (12_345, "12.3k"),
            (99_949, "99.9k"),
            (99_950, "100k"),
            (123_456, "123k"),
            (999_499, "999k"),
            (999_500, "1M"),
            (1_000_000, "1M"),
            (1_250_000, "1.3M"),
            (999_500_000, "1B"),
        ]
        for value, expected in cases:
            with self.subTest(value=value):
                self.assertEqual(format_tokens(value), expected)


class BadgeHelpersTest(unittest.TestCase):
    """Tests for badge_message, colors, and text_width."""

    def test_badge_message_uses_middle_dot(self) -> None:
        self.assertEqual(badge_message(3_240, "A+"), "3.2k tok \u00b7 A+")
        self.assertEqual(badge_message(850, "B"), "850 tok \u00b7 B")

    def test_badge_color_boundaries(self) -> None:
        self.assertEqual(badge_color(100), "#4c1")
        self.assertEqual(badge_color(85), "#4c1")
        self.assertEqual(badge_color(84), "#dfb317")
        self.assertEqual(badge_color(65), "#dfb317")
        self.assertEqual(badge_color(64), "#e05d44")
        self.assertEqual(badge_color(0), "#e05d44")

    def test_shields_color_boundaries(self) -> None:
        self.assertEqual(shields_color(100), "brightgreen")
        self.assertEqual(shields_color(85), "brightgreen")
        self.assertEqual(shields_color(84), "yellow")
        self.assertEqual(shields_color(65), "yellow")
        self.assertEqual(shields_color(64), "red")
        self.assertEqual(shields_color(0), "red")

    def test_text_width_ascii_middle_dot_and_fallback(self) -> None:
        self.assertEqual(text_width(""), 0.0)
        for code in range(32, 127):
            self.assertGreater(text_width(chr(code)), 0.0)
        self.assertGreater(text_width("\u00b7"), 0.0)
        self.assertGreater(text_width("\u00e9"), 0.0)
        self.assertGreater(text_width("\u4e2d"), text_width("i"))
        self.assertGreater(text_width("context badge"), text_width("ctx"))


class RenderBadgeSvgTest(unittest.TestCase):
    """Tests for shields.io flat SVG rendering and escaping."""

    def test_svg_parses_and_contains_grade_and_tokens(self) -> None:
        msg = badge_message(3_240, "A+")
        svg = render_badge_svg("context", msg, badge_color(92))

        root = ET.fromstring(svg)
        self.assertEqual(root.tag, f"{_SVG_NS}svg")
        self.assertEqual(root.attrib["height"], "20")
        self.assertEqual(root.attrib["role"], "img")
        self.assertEqual(root.attrib["aria-label"], f"context: {msg}")

        title = root.find(f"{_SVG_NS}title")
        if title is None:
            self.fail("missing <title> element")
        self.assertEqual(title.text, f"context: {msg}")

        texts = [node.text for node in root.findall(f".//{_SVG_NS}text")]
        self.assertEqual(texts, ["context", "context", msg, msg])
        self.assertIn("3.2k tok", msg)
        self.assertIn("A+", msg)

        # Only allowed URL-like string is the SVG namespace.
        urls = re.findall(r"https?://[^\s\"'<>]+", svg)
        self.assertEqual(urls, ["http://www.w3.org/2000/svg"])

    def test_svg_layout_elements_and_widths(self) -> None:
        label = "context"
        message = badge_message(12_345, "B")
        color = badge_color(75)
        svg = render_badge_svg(label, message, color)

        root = ET.fromstring(svg)
        expected_left = round(text_width(label)) + 10
        expected_right = round(text_width(message)) + 10
        self.assertEqual(int(root.attrib["width"]), expected_left + expected_right)

        clip_rect = root.find(f".//{_SVG_NS}clipPath/{_SVG_NS}rect")
        if clip_rect is None:
            self.fail("missing clipPath rect")
        self.assertEqual(clip_rect.attrib["rx"], "3")

        grad = root.find(f".//{_SVG_NS}linearGradient")
        self.assertIsNotNone(grad)

        fills = [r.attrib.get("fill") for r in root.findall(f".//{_SVG_NS}g/{_SVG_NS}rect")]
        self.assertEqual(fills, ["#555", color, "url(#s)"])

        text_nodes = root.findall(f".//{_SVG_NS}text")
        ys = [node.attrib["y"] for node in text_nodes]
        self.assertEqual(ys, ["150", "140", "150", "140"])
        self.assertEqual(text_nodes[0].attrib["fill"], "#010101")
        self.assertEqual(text_nodes[0].attrib["fill-opacity"], ".3")
        self.assertEqual(text_nodes[1].attrib["fill"], "#fff")
        for node in text_nodes:
            self.assertEqual(node.attrib["transform"], "scale(.1)")
            self.assertIn("textLength", node.attrib)

    def test_escaping_round_trip(self) -> None:
        raw_label = 'a<b&"c\''
        raw_msg = '1k tok \u00b7 <A&"B\'>'
        svg = render_badge_svg(raw_label, raw_msg, "#4c1")

        self.assertIn("a&lt;b&amp;&quot;c&#x27;", svg)
        self.assertNotIn(raw_label, svg)

        root = ET.fromstring(svg)
        expected_title = f"{raw_label}: {raw_msg}"
        self.assertEqual(root.attrib["aria-label"], expected_title)

        title = root.find(f"{_SVG_NS}title")
        if title is None:
            self.fail("missing <title> element")
        self.assertEqual(title.text, expected_title)

        texts = [node.text for node in root.findall(f".//{_SVG_NS}text")]
        self.assertEqual(texts, [raw_label, raw_label, raw_msg, raw_msg])

    def test_wider_text_produces_wider_badge(self) -> None:
        narrow = ET.fromstring(render_badge_svg("ctx", "1k tok \u00b7 A", "#4c1"))
        wide = ET.fromstring(
            render_badge_svg("context budget", "123k tok \u00b7 A+", "#4c1")
        )
        self.assertGreater(int(wide.attrib["width"]), int(narrow.attrib["width"]))


class RenderShieldsJsonTest(unittest.TestCase):
    """Tests for shields.io endpoint JSON rendering."""

    def test_valid_json_with_schema_version_one(self) -> None:
        msg = badge_message(3_240, "A+")
        color = shields_color(90)
        raw = render_shields_json("context", msg, color)
        data = json.loads(raw)
        self.assertEqual(
            data,
            {
                "schemaVersion": 1,
                "label": "context",
                "message": msg,
                "color": "brightgreen",
            },
        )


if __name__ == "__main__":
    unittest.main()
