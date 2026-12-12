"""Site discovery: find the documented APIs, feeds and data the site publishes about itself.

Only well-known, standard locations and links the page itself advertises are checked. Nothing is
guessed or brute-forced. Every finding carries a `kind` and a `confidence` so the UI can label it.
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import asdict, dataclass
from urllib.parse import urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser as HTMLParser

from .extract import embedded_state, json_ld
from .fetcher import Fetcher, FetchError, RobotsDisallowed
from .guard import BlockedTarget
from .search import find_search_endpoints

OPENAPI_PATHS = (
    "/openapi.json",
    "/swagger.json",
    "/api-docs",
    "/v3/api-docs",
    "/.well-known/openapi.json",
)
PROBE_BYTES = 256 * 1024


@dataclass
class Finding:
    kind: str  # documented_api | feed | sitemap | structured_data | embedded_state | link
    url: str | None
    label: str
    note: str = ""

    def dict(self) -> dict:
        return asdict(self)


async def discover(fetcher: Fetcher, url: str, html: str | None = None) -> list[dict]:
    parts = urlsplit(url)
    origin = f"{parts.scheme}://{parts.netloc}"
    findings: list[Finding] = []

    if html is None:
        try:
            page = await fetcher.fetch(url, min_interval=0.3)
            html = page.text if "html" in page.content_type or not page.content_type else ""
        except (FetchError, RobotsDisallowed, BlockedTarget):
            html = ""

    tree = HTMLParser(html or "")

    # Feeds and oEmbed advertised in <head>.
    for node in tree.css('link[rel="alternate"]'):
        kind = (node.attributes.get("type") or "").lower()
        href = node.attributes.get("href")
        if not href:
            continue
        absolute = urljoin(url, href)
        if kind in ("application/rss+xml", "application/atom+xml", "application/feed+json"):
            findings.append(Finding("feed", absolute, node.attributes.get("title") or "Feed", kind))
        elif kind in ("application/json+oembed", "text/xml+oembed"):
            findings.append(Finding("feed", absolute, "oEmbed endpoint", kind))

    # Links that look like developer portals.
    for a in tree.css("a[href]"):
        text = " ".join((a.text() or "").split()).lower()
        href = a.attributes.get("href") or ""
        if text in {"api", "developers", "developer", "api docs", "api documentation", "developer docs"}:
            findings.append(Finding("link", urljoin(url, href), f"Developer link: {text}", "Read the terms before use"))

    for ep in await find_search_endpoints(fetcher, url, html or ""):
        findings.append(Finding("search", ep["template"], "Site search", f"Found via {ep['source']}"))

    if json_ld(tree):
        findings.append(Finding("structured_data", None, "JSON-LD on this page", "schema.org data"))
    if embedded_state(tree):
        findings.append(Finding("embedded_state", None, "Framework state data on this page", "e.g. __NEXT_DATA__"))

    # Standard locations: sitemaps (via robots.txt) and OpenAPI documents.
    probes: list[tuple[str, str]] = [(urljoin(origin, p), "openapi") for p in OPENAPI_PATHS]
    sitemap_urls = await _sitemaps_from_robots(fetcher, origin)
    for sm in sitemap_urls or [urljoin(origin, "/sitemap.xml")]:
        probes.append((sm, "sitemap"))

    results = await asyncio.gather(*(_probe(fetcher, u, kind) for u, kind in probes))
    findings.extend(f for f in results if f)

    unique: dict[tuple[str, str | None], Finding] = {}
    for f in findings:
        unique.setdefault((f.kind, f.url), f)
    return [f.dict() for f in unique.values()]


async def _sitemaps_from_robots(fetcher: Fetcher, origin: str) -> list[str]:
    try:
        res = await fetcher.fetch(f"{origin}/robots.txt", respect_robots=False, max_bytes=PROBE_BYTES, min_interval=0.3)
    except (FetchError, BlockedTarget):
        return []
    if res.status != 200:
        return []
    return [
        line.split(":", 1)[1].strip()
        for line in res.text.splitlines()
        if line.lower().startswith("sitemap:")
    ][:5]


async def _probe(fetcher: Fetcher, url: str, kind: str) -> Finding | None:
    try:
        res = await fetcher.fetch(url, max_bytes=PROBE_BYTES, min_interval=0.3)
    except (FetchError, RobotsDisallowed, BlockedTarget):
        return None
    if res.status != 200:
        return None
    if kind == "openapi":
        try:
            doc = json.loads(res.text)
        except (json.JSONDecodeError, ValueError):
            return None
        if isinstance(doc, dict) and ("openapi" in doc or "swagger" in doc):
            title = (doc.get("info") or {}).get("title", "API")
            return Finding("documented_api", url, f"OpenAPI: {title}", "Documented API description")
        return None
    if kind == "sitemap":
        head = res.text[:2000].lower()
        if "<urlset" in head or "<sitemapindex" in head:
            return Finding("sitemap", url, "Sitemap", "Lists the site's public pages")
    return None
