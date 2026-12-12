"""Bounded, polite crawler. Runs only when a job asks for it and always stops at its limits."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from fnmatch import fnmatch
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from selectolax.lexbor import LexborHTMLParser

from .extract import extract
from .fetcher import Fetcher, FetchError, RobotsDisallowed
from .guard import BlockedTarget, validate_url
from .render import Browser, BrowserUnavailable
from .strategy import is_challenge, needs_browser

Emit = Callable[[dict], Awaitable[None]]

# Hard ceilings: a request can ask for less, never more.
MAX_PAGES_CEILING = 5000
MAX_DEPTH_CEILING = 10
MAX_SECONDS_CEILING = 3600
CONCURRENCY_CEILING = 8
MAX_TEXT_CHARS = 200_000
SITEMAP_URL_CAP = 5000
TRACKING_PARAMS = {"fbclid", "gclid", "mc_cid", "mc_eid", "ref", "ref_src"}


@dataclass
class CrawlSpec:
    seeds: list[str]
    scope: str = "host"  # host | domain | prefix
    max_pages: int = 100
    max_depth: int = 2
    max_seconds: int = 600
    concurrency: int = 3
    use_sitemap: bool = False
    render: str = "auto"  # auto | never | always
    include: list[str] = field(default_factory=list)  # glob patterns on the full URL
    exclude: list[str] = field(default_factory=list)
    delay: float = 1.0  # seconds between requests to one host

    def clamped(self) -> CrawlSpec:
        self.max_pages = max(1, min(self.max_pages, MAX_PAGES_CEILING))
        self.max_depth = max(0, min(self.max_depth, MAX_DEPTH_CEILING))
        self.max_seconds = max(5, min(self.max_seconds, MAX_SECONDS_CEILING))
        self.concurrency = max(1, min(self.concurrency, CONCURRENCY_CEILING))
        self.delay = max(0.2, self.delay)
        return self


def normalize_url(url: str) -> str:
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    port = parts.port
    netloc = host if port in (None, 80, 443) else f"{host}:{port}"
    query = urlencode(
        sorted(
            (k, v)
            for k, v in parse_qsl(parts.query, keep_blank_values=True)
            if not k.lower().startswith("utm_") and k.lower() not in TRACKING_PARAMS
        )
    )
    path = parts.path or "/"
    return urlunsplit((parts.scheme.lower(), netloc, path, query, ""))


def base_domain(host: str) -> str:
    return host.removeprefix("www.")


class Scope:
    def __init__(self, spec: CrawlSpec) -> None:
        first = urlsplit(spec.seeds[0])
        self.kind = spec.scope
        self.host = (first.hostname or "").lower()
        self.base = base_domain(self.host)
        self.prefix = first.path.rsplit("/", 1)[0] + "/" if "/" in first.path else "/"
        self.include = spec.include
        self.exclude = spec.exclude

    def allows(self, url: str) -> bool:
        parts = urlsplit(url)
        host = (parts.hostname or "").lower()
        if self.kind == "host":
            ok = base_domain(host) == self.base  # www.example.com and example.com are one site
        elif self.kind == "domain":
            ok = host == self.base or host.endswith("." + self.base)
        else:  # prefix
            ok = host == self.host and parts.path.startswith(self.prefix)
        if not ok:
            return False
        if self.include and not any(fnmatch(url, p) for p in self.include):
            return False
        return not any(fnmatch(url, p) for p in self.exclude)


async def sitemap_urls(fetcher: Fetcher, origin: str) -> list[str]:
    """Collect page URLs from robots.txt-advertised sitemaps (or /sitemap.xml), one index level deep."""
    candidates: list[str] = []
    try:
        robots = await fetcher.fetch(f"{origin}/robots.txt", respect_robots=False, max_bytes=256 * 1024, min_interval=0.3)
        if robots.status == 200:
            candidates = [
                line.split(":", 1)[1].strip()
                for line in robots.text.splitlines()
                if line.lower().startswith("sitemap:")
            ][:5]
    except (FetchError, BlockedTarget):
        pass
    candidates = candidates or [f"{origin}/sitemap.xml"]

    urls: list[str] = []
    queue = list(candidates)
    seen_maps: set[str] = set()
    while queue and len(urls) < SITEMAP_URL_CAP and len(seen_maps) < 20:
        sm = queue.pop(0)
        if sm in seen_maps:
            continue
        seen_maps.add(sm)
        try:
            res = await fetcher.fetch(sm, max_bytes=5 * 1024 * 1024, min_interval=0.3)
        except (FetchError, RobotsDisallowed, BlockedTarget):
            continue
        if res.status != 200:
            continue
        tree = LexborHTMLParser(res.text)
        locs = [(n.text() or "").strip() for n in tree.css("loc")]
        if tree.css_first("sitemapindex"):
            queue.extend(locs)
        else:
            urls.extend(locs)
    return urls[:SITEMAP_URL_CAP]


async def crawl(
    spec: CrawlSpec,
    fetcher: Fetcher,
    browser: Browser | None,
    emit: Emit,
    cancel: asyncio.Event,
) -> dict:
    spec.clamped()
    scope = Scope(spec)
    started = time.monotonic()
    queue: asyncio.Queue[tuple[str, int]] = asyncio.Queue()
    seen: set[str] = set()
    stats = {"pages": 0, "assets": 0, "errors": 0, "skipped": 0, "rendered": 0}
    state = {"stop_reason": None}
    claimed = 0  # visits started; the limit applies to these, so in-flight work cannot overshoot

    def enqueue(url: str, depth: int) -> None:
        try:
            url = normalize_url(validate_url(url))
        except BlockedTarget:
            return
        if url in seen or not scope.allows(url) or len(seen) >= spec.max_pages * 4:
            return
        seen.add(url)
        queue.put_nowait((url, depth))

    for seed in spec.seeds:
        enqueue(seed, 0)
    if spec.use_sitemap:
        origin = "{0.scheme}://{0.netloc}".format(urlsplit(spec.seeds[0]))
        for u in await sitemap_urls(fetcher, origin):
            enqueue(u, 1)

    def should_stop() -> bool:
        if state["stop_reason"]:
            return True
        if cancel.is_set():
            state["stop_reason"] = "cancelled"
        elif time.monotonic() - started > spec.max_seconds:
            state["stop_reason"] = "time_limit"
        elif claimed >= spec.max_pages:
            state["stop_reason"] = "page_limit"
        return state["stop_reason"] is not None

    async def visit(url: str, depth: int) -> None:
        try:
            res = await fetcher.fetch(url, min_interval=spec.delay)
        except RobotsDisallowed:
            stats["skipped"] += 1
            await emit({"type": "skipped", "url": url, "reason": "robots.txt"})
            return
        except (FetchError, BlockedTarget) as exc:
            stats["errors"] += 1
            await emit({"type": "error", "url": url, "error": str(exc)})
            return

        ctype = res.content_type.lower()
        if "html" not in ctype and ctype:
            stats["assets"] += 1
            await emit(
                {"type": "asset", "url": res.final_url, "status": res.status,
                 "content_type": res.content_type, "bytes": len(res.body), "depth": depth}
            )
            return

        html = res.text
        page = extract(html, res.final_url)
        challenge = is_challenge(html, page)
        if challenge:
            stats["skipped"] += 1
            await emit({"type": "skipped", "url": url, "reason": challenge + "; not bypassed"})
            return
        rendered, api_calls = False, []
        if browser and spec.render != "never":
            reason = "forced" if spec.render == "always" else needs_browser(html, page)
            if reason:
                try:
                    out = await browser.render(res.final_url)
                    html, page, rendered, api_calls = out.html, extract(out.html, out.final_url), True, out.api_calls
                    stats["rendered"] += 1
                except (BrowserUnavailable, FetchError, BlockedTarget) as exc:
                    await emit({"type": "warning", "url": url, "message": f"browser render skipped: {exc}"})

        stats["pages"] += 1
        page["text"] = page["text"][:MAX_TEXT_CHARS]
        await emit(
            {"type": "page", "url": url, "final_url": res.final_url, "status": res.status,
             "depth": depth, "rendered": rendered, "api_calls": api_calls, "page": page}
        )
        if depth < spec.max_depth:
            for link in page["links"]:
                if link["internal"] or spec.scope == "domain":
                    enqueue(link["url"], depth + 1)

    busy = 0

    async def worker() -> None:
        nonlocal busy, claimed
        while True:
            try:
                url, depth = await asyncio.wait_for(queue.get(), timeout=0.2)
            except TimeoutError:
                if queue.empty() and busy == 0:
                    return
                if should_stop():
                    return
                continue
            try:
                if should_stop():
                    continue
                busy += 1
                claimed += 1
                try:
                    await visit(url, depth)
                finally:
                    busy -= 1
                await emit({"type": "progress", **stats, "queued": queue.qsize(),
                            "elapsed": round(time.monotonic() - started, 1)})
            finally:
                queue.task_done()

    workers = [asyncio.create_task(worker()) for _ in range(spec.concurrency)]
    try:
        await asyncio.gather(*workers)
    finally:
        for w in workers:
            w.cancel()
    return {**stats, "stop_reason": state["stop_reason"] or "completed",
            "elapsed": round(time.monotonic() - started, 1)}
