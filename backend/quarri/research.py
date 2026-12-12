"""Research mode: find sources for a topic, fetch them politely, keep where each one came from.

Source finders need no API key and never scrape a search engine's result pages (those bot-check):
  - Wikipedia through Wikimedia's API gateway (fixed host, chosen by us, never by a request; robots.txt applies),
  - SearXNG through its JSON API, only when the operator sets QUARRI_SEARXNG_URL,
  - the site search of domains the user lists (reuses search.py).
Every page is then fetched through the guarded fetcher (private-address block, robots.txt, throttle,
size caps). Bot-check pages are reported as such and never bypassed.
"""

from __future__ import annotations

import asyncio
import html as htmllib
import os
import re
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Protocol
from urllib.parse import quote, urlsplit

import httpx

from . import USER_AGENT
from .fetcher import Fetcher, FetchError, RobotsDisallowed
from .guard import BlockedTarget, validate_url
from .pagefetch import fetch_page
from .render import Browser
from .search import find_search_endpoints, run_search

MAX_SOURCES = 20
MAX_DOMAINS = 5
TOTAL_SECONDS = 60.0
FETCH_CONCURRENCY = 3
OPERATOR_MAX_BYTES = 2 * 1024 * 1024
WIKIPEDIA_API = "https://api.wikimedia.org/core/v1/wikipedia/en/search/page"
_TAGS = re.compile(r"<[^>]+>")


@dataclass
class Source:
    url: str
    title: str
    snippet: str
    provider: str
    rank: int = 0
    query: str = ""


class Provider(Protocol):
    name: str

    async def find_sources(self, topic: str, limit: int) -> list[Source]: ...


def strip_markup(text: str) -> str:
    return htmllib.unescape(_TAGS.sub("", text or "")).strip()


# ---- operator-configured services (SearXNG, Ollama) -------------------------------------------
def operator_url(value: str) -> str:
    """Validate a URL the operator put in the environment. Unlike request URLs it may point at
    this machine (a local SearXNG or Ollama is the normal setup), but it must be plain http(s)
    without credentials. It is only ever read from the environment, never from a request."""
    parts = urlsplit(value.strip())
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError("must be an http(s) URL")
    if parts.username or parts.password:
        raise ValueError("must not contain credentials")
    return value.strip().rstrip("/")


def operator_client(transport: httpx.AsyncBaseTransport | None = None, timeout: float = 20.0) -> httpx.AsyncClient:
    """HTTP client for operator-configured services: no redirects, no proxies from the environment."""
    return httpx.AsyncClient(transport=transport, follow_redirects=False, trust_env=False, timeout=timeout,
                             headers={"User-Agent": USER_AGENT, "Accept": "application/json"})


# ---- providers ---------------------------------------------------------------------------------
class WikipediaProvider:
    name = "wikipedia"

    def __init__(self, fetcher: Fetcher) -> None:
        self.fetcher = fetcher

    async def find_sources(self, topic: str, limit: int) -> list[Source]:
        # Wikimedia's API gateway is the host they publish for programmatic clients. en.wikipedia.org's
        # own search routes are all disallowed by its robots.txt, so Quarri does not use them. robots.txt
        # is applied here like anywhere else; there is no exception.
        url = f"{WIKIPEDIA_API}?q={quote(topic)}&limit={max(1, min(limit, 20))}"
        res = await self.fetcher.fetch(url, max_bytes=OPERATOR_MAX_BYTES, headers={"Accept": "application/json"})
        if res.status != 200:
            raise FetchError(f"Wikipedia search answered {res.status}")
        return parse_wikipedia(res.text, topic)


def parse_wikipedia(text: str, topic: str) -> list[Source]:
    import json

    try:
        hits = json.loads(text)["pages"]
    except (ValueError, KeyError, TypeError):
        raise FetchError("Wikipedia returned something unexpected") from None
    out: list[Source] = []
    for hit in hits if isinstance(hits, list) else []:
        title = hit.get("title") if isinstance(hit, dict) else None
        key = hit.get("key") if isinstance(hit, dict) else None
        if not isinstance(title, str) or not title:
            continue
        slug = key if isinstance(key, str) and key else title.replace(" ", "_")
        link = "https://en.wikipedia.org/wiki/" + quote(slug, safe="_(),:'!*-.~")
        out.append(Source(link, title, strip_markup(hit.get("excerpt", "")), "wikipedia", len(out) + 1, topic))
    return out


class SearxngProvider:
    name = "searxng"

    def __init__(self, base_url: str, client: httpx.AsyncClient | None = None) -> None:
        self.base = operator_url(base_url)
        self.client = client or operator_client()

    async def find_sources(self, topic: str, limit: int) -> list[Source]:
        try:
            resp = await self.client.get(f"{self.base}/search", params={"q": topic, "format": "json"})
        except httpx.HTTPError as exc:
            raise FetchError(f"SearXNG is not reachable ({exc.__class__.__name__})") from exc
        if resp.status_code != 200:
            raise FetchError(f"SearXNG answered {resp.status_code} (is the json format enabled?)")
        if len(resp.content) > OPERATOR_MAX_BYTES:
            raise FetchError("SearXNG response too large")
        return parse_searxng(resp.text, topic, limit)


def parse_searxng(text: str, topic: str, limit: int) -> list[Source]:
    import json

    try:
        rows = json.loads(text)["results"]
    except (ValueError, KeyError, TypeError):
        raise FetchError("SearXNG returned something unexpected") from None
    out: list[Source] = []
    for row in rows if isinstance(rows, list) else []:
        url = row.get("url") if isinstance(row, dict) else None
        if not isinstance(url, str):
            continue
        out.append(Source(url, strip_markup(str(row.get("title") or url)),
                          strip_markup(str(row.get("content") or "")), "searxng", len(out) + 1, topic))
        if len(out) >= limit:
            break
    return out


def normalize_domain(raw: str) -> str:
    d = raw.strip()
    if "//" not in d:
        d = "https://" + d
    parts = urlsplit(d)
    if not parts.hostname:
        raise BlockedTarget("invalid domain")
    return validate_url(f"https://{parts.hostname}/")


class SiteSearchProvider:
    """Runs the topic through each listed site's own search (detected, never guessed)."""

    def __init__(self, fetcher: Fetcher, browser: Browser | None, domains: list[str]) -> None:
        self.fetcher, self.browser, self.domains = fetcher, browser, domains
        self.name = "site"
        self.warnings: list[str] = []

    async def find_sources(self, topic: str, limit: int) -> list[Source]:
        out: list[Source] = []
        for raw in self.domains:
            try:
                home = normalize_domain(raw)
                res = await self.fetcher.fetch(home)
                html = res.text if "html" in res.content_type.lower() else ""
                endpoints = await find_search_endpoints(self.fetcher, res.final_url, html)
                if not endpoints:
                    self.warnings.append(f"{raw}: no site search was found")
                    continue
                found = await run_search(self.fetcher, self.browser, endpoints[0]["template"], topic,
                                         max_pages=1, max_results=limit, render="never", delay=1.0)
            except (BlockedTarget, RobotsDisallowed, FetchError, ValueError) as exc:
                self.warnings.append(f"{raw}: {exc}")
                continue
            self.warnings += [f"{raw}: {w}" for w in found["warnings"]]
            host = urlsplit(home).hostname or raw
            for rank, r in enumerate(found["results"], 1):
                out.append(Source(r["url"], r["title"], r.get("snippet", ""), f"site:{host}", rank, found["search_url"]))
        return out


# ---- a run -------------------------------------------------------------------------------------
def interleave(groups: list[list[Source]], limit: int) -> list[Source]:
    """Round-robin across providers so one cannot crowd out the others; duplicates are dropped."""
    seen: set[str] = set()
    out: list[Source] = []
    for i in range(max((len(g) for g in groups), default=0)):
        for g in groups:
            if i < len(g) and g[i].url not in seen and len(out) < limit:
                seen.add(g[i].url)
                out.append(g[i])
    return out


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def classify(result: dict) -> str:
    if result.get("challenge"):
        return "bot_check"
    if result["status"] >= 400:
        return "http_error"
    return "ok" if "page" in result else "not_a_page"


async def _fetch_source(fetcher: Fetcher, browser: Browser | None, src: dict, sem: asyncio.Semaphore) -> None:
    async with sem:
        fetch: dict = {"status": "error", "http_status": None, "final_url": None, "fetched_at": _now(), "detail": ""}
        try:
            result = await fetch_page(fetcher, browser, src["url"], "never")
        except BlockedTarget as exc:
            fetch.update(status="blocked", detail=str(exc))
        except RobotsDisallowed as exc:
            fetch.update(status="robots", detail=str(exc))
        except FetchError as exc:
            fetch.update(status="error", detail=str(exc))
        else:
            fetch.update(status=classify(result), http_status=result["status"], final_url=result["final_url"],
                         detail=result.get("warning", ""), fetched_at=_now())
            src["result"] = result
        src["fetch"] = fetch  # set only when finished, so a cancelled fetch stays "not_fetched"


async def run_research(
    fetcher: Fetcher,
    browser: Browser | None,
    topic: str,
    *,
    providers: list[Provider],
    max_sources: int = 8,
    fetch: bool = True,
    total_seconds: float = TOTAL_SECONDS,
) -> dict:
    started = time.monotonic()
    max_sources = max(1, min(max_sources, MAX_SOURCES))
    warnings: list[str] = []
    groups: list[list[Source]] = []

    async def find(p: Provider) -> list[Source]:
        try:
            return await p.find_sources(topic, max_sources)
        except (BlockedTarget, RobotsDisallowed, FetchError) as exc:
            warnings.append(f"{p.name}: {exc}")
            return []

    try:
        async with asyncio.timeout(total_seconds):
            for p in providers:  # one after another: each keeps to its host's throttle
                groups.append(await find(p))
    except TimeoutError:
        warnings.append("time limit reached while finding sources")
    for p in providers:
        warnings += getattr(p, "warnings", [])

    chosen = interleave(groups, max_sources)
    found_at = _now()
    sources = []
    for n, s in enumerate(chosen, 1):
        sources.append({
            "id": f"S{n}", "url": s.url, "title": s.title, "snippet": s.snippet,
            "provenance": {"provider": s.provider, "query": s.query, "rank": s.rank, "found_at": found_at},
            "fetch": {"status": "not_fetched", "http_status": None, "final_url": None, "fetched_at": None, "detail": ""},
        })
    if fetch and sources:
        sem = asyncio.Semaphore(FETCH_CONCURRENCY)
        tasks = [asyncio.create_task(_fetch_source(fetcher, browser, s, sem)) for s in sources]
        remaining = max(1.0, total_seconds - (time.monotonic() - started))
        _done, pending = await asyncio.wait(tasks, timeout=remaining)
        for t in pending:
            t.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
            warnings.append("time limit reached; some sources were not fetched")
            for s in sources:
                if s["fetch"]["status"] == "not_fetched":
                    s["fetch"] = {**s["fetch"], "status": "skipped", "detail": "time limit reached"}
    return {
        "topic": topic,
        "started": _now(),
        "elapsed_s": round(time.monotonic() - started, 1),
        "providers": [p.name for p in providers],
        "warnings": warnings,
        "sources": sources,
    }


def searxng_url_from_env() -> str | None:
    value = os.environ.get("QUARRI_SEARXNG_URL", "").strip()
    return value or None
