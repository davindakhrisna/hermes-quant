import unittest

from headlines import Item, bias, parse_rss, title_score

FIXTURE = """<?xml version="1.0"?>
<rss version="2.0"><channel>
<item><title>Nasdaq surges to record high as tech rallies</title><link>https://example.com/a</link><pubDate>Sat, 06 Dec 2026 00:00:00 GMT</pubDate></item>
<item><title>Bitcoin plunges as fears of selloff grow</title><link>https://example.com/b</link></item>
</channel></rss>"""


class HeadlineTests(unittest.TestCase):
    def test_parses_items_without_namespaces(self) -> None:
        items = parse_rss(FIXTURE, "test")
        self.assertEqual(len(items), 2)
        self.assertEqual(items[0].title, "Nasdaq surges to record high as tech rallies")
        self.assertEqual(items[0].source, "test")

    def test_bullish_and_bearish_titles(self) -> None:
        self.assertGreater(title_score("stocks surge to record"), 0)
        self.assertLess(title_score("bitcoin plunges on fears"), 0)

    def test_bias_is_clipped_and_signs_agree(self) -> None:
        bullish = [Item("t", "stocks surge and rally", "", "") for _ in range(4)]
        bearish = [Item("t", "stocks plunge and crash", "", "") for _ in range(4)]
        self.assertEqual(bias(bullish), 1.0)
        self.assertEqual(bias(bearish), -1.0)
        self.assertEqual(bias([]), 0.0)

    def test_broken_xml_is_ignored(self) -> None:
        self.assertEqual(parse_rss("<rss><channel>", "t"), [])
