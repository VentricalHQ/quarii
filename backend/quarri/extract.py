"""Turn HTML into structured data. Prefers data the page already ships in machine-readable form."""

from __future__ import annotations

import json
from urllib.parse import urljoin, urlsplit

import trafilatura
from selectolax.lexbor import LexborHTMLParser as HTMLParser

from .media import find_media

MAX_LINKS = 500
MAX_IMAGES = 200
MAX_TABLES = 20


def _meta(tree: HTMLParser, **attrs: str) -> str | None:
    (key, value), = attrs.items()
    node = tree.css_first(f'meta[{key}="{value}"]')
    content = node.attributes.get("content") if node else None
    return content.strip() if content else None


def json_ld(tree: HTMLParser) -> list:
    out: list = []
    for node in tree.css('script[type="application/ld+json"]'):
        raw = (node.text() or "").strip()
        if not raw:
            continue
        try:
            out.append(json.loads(raw))
        except json.JSONDecodeError:
            continue
    return out


def embedded_state(tree: HTMLParser) -> dict[str, object]:
    """Framework state blobs (Next.js, Nuxt) hold the page's real data, often cleaner than the DOM."""
    found: dict[str, object] = {}
    node = tree.css_first("script#__NEXT_DATA__")
    if node and node.text():
        try:
            found["__NEXT_DATA__"] = json.loads(node.text())
        except json.JSONDecodeError:
            pass
    return found


def tables(tree: HTMLParser) -> list[list[list[str]]]:
    result = []
    for table in tree.css("table")[:MAX_TABLES]:
        rows = []
        for tr in table.css("tr"):
            cells = [" ".join((c.text() or "").split()) for c in tr.css("th, td")]
            if any(cells):
                rows.append(cells)
        if rows:
            result.append(rows)
    return result


def extract(html: str, url: str) -> dict:
    tree = HTMLParser(html)
    host = urlsplit(url).hostname

    title_node = tree.css_first("title")
    title = (title_node.text().strip() if title_node else None) or _meta(tree, property="og:title")

    canonical_node = tree.css_first('link[rel="canonical"]')
    canonical = urljoin(url, canonical_node.attributes["href"]) if canonical_node and canonical_node.attributes.get("href") else None

    links, seen = [], set()
    for a in tree.css("a[href]"):
        href = a.attributes.get("href") or ""
        if href.startswith(("#", "javascript:", "mailto:", "tel:")):
            continue
        absolute = urljoin(url, href).split("#", 1)[0]
        if absolute in seen:
            continue
        seen.add(absolute)
        links.append(
            {
                "url": absolute,
                "text": " ".join((a.text() or "").split())[:200],
                "internal": urlsplit(absolute).hostname == host,
            }
        )
        if len(links) >= MAX_LINKS:
            break

    images = []
    for img in tree.css("img[src]")[:MAX_IMAGES]:
        images.append({"url": urljoin(url, img.attributes["src"]), "alt": (img.attributes.get("alt") or "")[:200]})

    headings = [
        {"level": int(h.tag[1]), "text": " ".join((h.text() or "").split())}
        for h in tree.css("h1, h2, h3")
        if (h.text() or "").strip()
    ][:100]

    try:
        text = trafilatura.extract(
            html, url=url, output_format="markdown", include_tables=True, include_links=False
        )
    except Exception:  # noqa: BLE001 - extractor failures must never fail the request
        text = None

    feeds = []
    for node in tree.css('link[rel="alternate"]'):
        ftype = (node.attributes.get("type") or "").lower()
        if node.attributes.get("href") and ftype in (
            "application/rss+xml", "application/atom+xml", "application/feed+json"
        ):
            feeds.append({"url": urljoin(url, node.attributes["href"]),
                          "title": node.attributes.get("title") or "Feed", "type": ftype})

    ld = json_ld(tree)
    html_node = tree.css_first("html")
    return {
        "title": title,
        "description": _meta(tree, name="description") or _meta(tree, property="og:description"),
        "canonical": canonical,
        "language": (html_node.attributes.get("lang") if html_node else None),
        "author": _meta(tree, name="author"),
        "published": _meta(tree, property="article:published_time"),
        "text": text or "",
        "headings": headings,
        "links": links,
        "images": images,
        "tables": tables(tree),
        "feeds": feeds[:10],
        "json_ld": ld,
        "embedded_state": embedded_state(tree),
        "media": find_media(tree, html, url, links, ld),
    }
