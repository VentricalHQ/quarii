import asyncio

import pytest

from quarri.crawler import CrawlSpec, Scope, crawl, normalize_url

from .conftest import make_fetcher, page, site

pytestmark = pytest.mark.anyio

PAGES = {
    "/": page("Home", links=[("/a", "A"), ("/b?utm_source=x", "B"), ("https://other.example/x", "Out"), ("/secret/z", "S")]),
    "/a": page("A", links=[("/a/deep", "Deep"), ("/", "Home")]),
    "/b": page("B"),
    "/a/deep": page("Deep", links=[("/a/deeper", "Deeper")]),
    "/a/deeper": page("Deeper"),
    "/secret/z": page("Secret"),
}


async def run(spec, handler=None, cancel=None):
    events: list[dict] = []

    async def emit(e):
        events.append(e)

    fetcher = make_fetcher(handler or site(PAGES, robots="User-agent: *\nDisallow: /secret"))
    summary = await crawl(spec, fetcher, None, emit, cancel or asyncio.Event())
    return summary, events


def urls(events, kind="page"):
    return sorted(e["url"] for e in events if e["type"] == kind)


async def test_crawls_within_scope_and_depth():
    spec = CrawlSpec(seeds=["https://example.com/"], max_depth=2, delay=0.2)
    summary, events = await run(spec)
    assert urls(events) == [
        "https://example.com/",
        "https://example.com/a",
        "https://example.com/a/deep",
        "https://example.com/b",
    ]
    assert summary["stop_reason"] == "completed"


async def test_robots_disallowed_is_skipped_not_fetched():
    spec = CrawlSpec(seeds=["https://example.com/"], max_depth=1, delay=0.2)
    summary, events = await run(spec)
    assert urls(events, "skipped") == ["https://example.com/secret/z"]
    assert summary["skipped"] == 1


async def test_page_limit_stops_crawl():
    spec = CrawlSpec(seeds=["https://example.com/"], max_depth=5, max_pages=2, delay=0.2)
    summary, events = await run(spec)
    assert summary["stop_reason"] == "page_limit"
    assert len(urls(events)) == 2  # exact: in-flight work is counted against the limit


async def test_cancel_stops_crawl():
    cancel = asyncio.Event()
    cancel.set()
    summary, events = await run(CrawlSpec(seeds=["https://example.com/"], delay=0.2), cancel=cancel)
    assert summary["stop_reason"] == "cancelled"
    assert urls(events) == []


async def test_tracking_params_are_deduplicated():
    assert normalize_url("https://Example.com:443/b?utm_source=x&a=1") == normalize_url("https://example.com/b?a=1")


async def test_non_html_is_reported_as_asset():
    import httpx

    def handler(req):
        if req.url.path == "/robots.txt":
            return httpx.Response(404)
        if req.url.path == "/":
            return httpx.Response(200, text=page("Home", links=[("/f.pdf", "pdf")]), headers={"content-type": "text/html"})
        return httpx.Response(200, content=b"%PDF-1.4", headers={"content-type": "application/pdf"})

    spec = CrawlSpec(seeds=["https://example.com/"], max_depth=1, delay=0.2)
    _summary, events = await run(spec, handler)
    assets = [e for e in events if e["type"] == "asset"]
    assert assets and assets[0]["content_type"] == "application/pdf" and "page" not in assets[0]


def test_scope_kinds():
    host = Scope(CrawlSpec(seeds=["https://www.example.com/docs/x"], scope="host"))
    assert host.allows("https://example.com/y") and not host.allows("https://blog.example.com/")
    domain = Scope(CrawlSpec(seeds=["https://example.com/"], scope="domain"))
    assert domain.allows("https://blog.example.com/") and not domain.allows("https://evil-example.com/")
    prefix = Scope(CrawlSpec(seeds=["https://example.com/docs/intro"], scope="prefix"))
    assert prefix.allows("https://example.com/docs/other") and not prefix.allows("https://example.com/blog")
    excl = Scope(CrawlSpec(seeds=["https://example.com/"], exclude=["*/private/*"]))
    assert not excl.allows("https://example.com/private/a")
