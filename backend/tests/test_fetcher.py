import httpx
import pytest

from quarri.discover import discover
from quarri.fetcher import Fetcher, RobotsDisallowed
from quarri.guard import BlockedTarget

pytestmark = [pytest.mark.anyio, pytest.mark.parametrize("anyio_backend", ["asyncio"])]

PAGE = """<html lang="en"><head><title>Hello</title>
<meta name="description" content="A page">
<link rel="alternate" type="application/rss+xml" href="/feed.xml" title="Posts">
<script type="application/ld+json">{"@type": "Article", "headline": "Hello"}</script>
</head><body><h1>Hello</h1><p>Some body text that is long enough to be treated as content.</p>
<a href="/about">About</a><a href="https://other.example/x">Out</a>
<table><tr><th>a</th><th>b</th></tr><tr><td>1</td><td>2</td></tr></table></body></html>"""


def make_fetcher(handler):
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler), follow_redirects=False)
    return Fetcher(client, min_interval=0)


async def test_fetch_ok(anyio_backend):
    def handler(req):
        if req.url.path == "/robots.txt":
            return httpx.Response(404)
        return httpx.Response(200, text=PAGE, headers={"content-type": "text/html; charset=utf-8"})

    f = make_fetcher(handler)
    res = await f.fetch("https://example.com/")
    assert res.status == 200 and "Hello" in res.text and not res.truncated


async def test_robots_disallow_is_enforced(anyio_backend):
    def handler(req):
        if req.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow: /private")
        return httpx.Response(200, text="ok")

    f = make_fetcher(handler)
    with pytest.raises(RobotsDisallowed):
        await f.fetch("https://example.com/private/page")
    assert (await f.fetch("https://example.com/public")).status == 200


async def test_unreachable_robots_means_disallow(anyio_backend):
    def handler(req):
        return httpx.Response(503) if req.url.path == "/robots.txt" else httpx.Response(200, text="ok")

    f = make_fetcher(handler)
    with pytest.raises(RobotsDisallowed):
        await f.fetch("https://example.com/")


async def test_redirect_to_private_address_is_blocked(anyio_backend):
    def handler(req):
        if req.url.path == "/robots.txt":
            return httpx.Response(404)
        return httpx.Response(302, headers={"location": "http://169.254.169.254/latest/meta-data/"})

    f = make_fetcher(handler)
    with pytest.raises(BlockedTarget):
        await f.fetch("https://example.com/")


async def test_size_cap_truncates(anyio_backend):
    def handler(req):
        if req.url.path == "/robots.txt":
            return httpx.Response(404)
        return httpx.Response(200, content=b"x" * 10_000)

    f = make_fetcher(handler)
    res = await f.fetch("https://example.com/", max_bytes=1000)
    assert res.truncated and len(res.body) == 1000


async def test_discover_finds_feed_sitemap_openapi(anyio_backend):
    def handler(req):
        p = req.url.path
        if p == "/robots.txt":
            return httpx.Response(200, text="Sitemap: https://example.com/sm.xml")
        if p == "/":
            return httpx.Response(200, text=PAGE, headers={"content-type": "text/html"})
        if p == "/sm.xml":
            return httpx.Response(200, text="<urlset></urlset>")
        if p == "/openapi.json":
            return httpx.Response(200, json={"openapi": "3.0.0", "info": {"title": "Demo"}})
        return httpx.Response(404)

    f = make_fetcher(handler)
    kinds = {x["kind"] for x in await discover(f, "https://example.com/")}
    assert {"feed", "sitemap", "documented_api", "structured_data"} <= kinds


async def test_robots_redirect_loop_means_disallow(anyio_backend):
    def handler(req):
        if req.url.path == "/robots.txt":
            return httpx.Response(302, headers={"location": "/robots.txt"})
        return httpx.Response(200, text="ok")

    f = make_fetcher(handler)
    with pytest.raises(RobotsDisallowed):
        await f.fetch("https://x.com/a")
    await f.aclose()


async def test_robots_redirect_to_private_address_is_blocked(anyio_backend):
    def handler(req):
        if req.url.path == "/robots.txt":
            return httpx.Response(302, headers={"location": "http://169.254.169.254/robots.txt"})
        return httpx.Response(200, text="ok")

    f = make_fetcher(handler)
    with pytest.raises(RobotsDisallowed):  # blocked target while loading robots means deny
        await f.fetch("https://x.com/a")
    await f.aclose()
