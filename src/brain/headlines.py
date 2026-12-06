"""Public headline feed, no credentials.

Every endpoint below is a public RSS document. A small deterministic lexicon
turns titles into a bias score in [-1, 1]. This is advisory context only: it
never halts, because a missing or slow feed must not stop trading. Lane A (the
ForexFactory calendar) remains the only deterministic halt source.
"""

from __future__ import annotations

import re
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import dataclass

FEEDS = (
    ("forexlive", "https://www.forexlive.com/feed/news"),
    ("marketwatch", "https://feeds.content.dowjones.io/public/rss/mw_topstories"),
    ("cnbc", "https://www.cnbc.com/id/100003114/device/rss/rss.html"),
)

BULLISH = frozenset(
    {
        "surge",
        "surges",
        "rally",
        "rallies",
        "jumps",
        "record",
        "beats",
        "upgrade",
        "upgrades",
        "optimism",
        "gains",
        "rises",
        "stronger",
        "rebound",
        "rebounds",
        "bullish",
        "soars",
        "boost",
        "boosts",
    }
)
BEARISH = frozenset(
    {
        "plunge",
        "plunges",
        "falls",
        "drops",
        "misses",
        "fears",
        "selloff",
        "slump",
        "recession",
        "downgrade",
        "downgrades",
        "weaker",
        "crash",
        "bearish",
        "slides",
        "tumbles",
        "warning",
        "warns",
        "cuts",
    }
)

WORD = re.compile(r"[a-z]+")


@dataclass(frozen=True)
class Item:
    source: str
    title: str
    link: str
    published: str


def parse_rss(xml_text: str, source: str) -> list[Item]:
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return []
    items: list[Item] = []
    for node in root.iter():
        tag = node.tag.rsplit("}", 1)[-1]
        if tag not in ("item", "entry"):
            continue
        fields = {}
        for child in node:
            name = child.tag.rsplit("}", 1)[-1]
            if name in ("title", "link", "pubDate", "published", "updated"):
                fields[name] = (child.text or "").strip()
        link = fields.get("link", "")
        if not link:
            for child in node:
                if child.tag.rsplit("}", 1)[-1] == "link" and child.get("href"):
                    link = child.get("href", "")
        items.append(
            Item(
                source=source,
                title=fields.get("title", ""),
                link=link,
                published=fields.get("pubDate") or fields.get("published") or "",
            )
        )
    return items


def title_score(title: str) -> int:
    words = WORD.findall(title.lower())
    return sum(1 for w in words if w in BULLISH) - sum(1 for w in words if w in BEARISH)


def bias(items: list[Item]) -> float:
    if not items:
        return 0.0
    total = sum(title_score(item.title) for item in items)
    score = total / max(1, len(items))
    return round(max(-1.0, min(1.0, score)), 4)


def fetch(timeout: float = 8.0) -> list[Item]:
    items: list[Item] = []
    for source, url in FEEDS:
        request = urllib.request.Request(
            url, headers={"User-Agent": "hermes-quant/0.1"}
        )
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                items.extend(parse_rss(response.read(), source))
        except (OSError, ValueError, ET.ParseError) as exc:
            print(f"headlines: {source} unavailable ({exc})", flush=True)
            continue
    return items
