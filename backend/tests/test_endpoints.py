import httpx
import pytest

from quarri.endpoints import (
    EndpointError,
    build_url,
    check_headers,
    classify,
    parse_feed,
    parse_openapi,
    parse_sitemap,
    run_endpoint,
)
from quarri.guard import BlockedTarget

from .conftest import make_fetcher

pytestmark = pytest.mark.anyio

RSS = """<?xml version="1.0"?><rss version="2.0"><channel><title>Blog</title><link>https://x.com/</link>
<item><title>One</title><link>https://x.com/1</link><pubDate>Mon, 01 Jan 2026</pubDate><description>First</description>
<enclosure url="https://x.com/a.mp3" type="audio/mpeg" length="10"/></item>
<item><title>Two</title><link>https://x.com/2</link></item></channel></rss>"""

ATOM = """<feed xmlns="http://www.w3.org/2005/Atom"><title>A</title><link href="https://x.com/"/>
<entry><title>E1</title><link href="https://x.com/e1"/><updated>2026-01-01</updated><summary>s</summary>
<author><name>Ann</name></author></entry></feed>"""

JSONFEED = '{"version":"https://jsonfeed.org/version/1.1","title":"J","items":[{"title":"I","url":"https://x.com/i","date_published":"2026-01-01"}]}'

URLSET = '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"><url><loc>https://x.com/a</loc><lastmod>2026-01-01</lastmod></url><url><loc>https://x.com/b</loc></url></urlset>'
INDEX = '<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"><sitemap><loc>https://x.com/s1.xml</loc></sitemap></sitemapindex>'


def test_parse_rss_atom_jsonfeed():
    rss = parse_feed(RSS)
    assert rss["format"] == "rss" and rss["title"] == "Blog" and len(rss["entries"]) == 2
    assert rss["entries"][0]["enclosures"][0]["url"] == "https://x.com/a.mp3"
    atom = parse_feed(ATOM)
    assert atom["format"] == "atom" and atom["entries"][0]["author"] == "Ann" and atom["entries"][0]["link"] == "https://x.com/e1"
    jf = parse_feed(JSONFEED)
    assert jf["format"] == "jsonfeed" and jf["entries"][0]["link"] == "https://x.com/i"
    assert parse_feed("<html></html>") is None
    assert parse_feed('{"a":1}') is None


def test_xml_with_doctype_is_refused():
    evil = '<?xml version="1.0"?><!DOCTYPE r [<!ENTITY a "x">]><rss><channel><title>&a;</title></channel></rss>'
    assert parse_feed(evil) is None
    assert parse_sitemap(evil) is None


def test_parse_sitemap():
    assert parse_sitemap(URLSET) == {"type": "urlset", "items": [
        {"loc": "https://x.com/a", "lastmod": "2026-01-01"}, {"loc": "https://x.com/b", "lastmod": ""}]}
    assert parse_sitemap(INDEX)["type"] == "index"
    assert parse_sitemap(RSS) is None


def test_classify():
    assert classify("application/xml", RSS)[0] == "feed"
    assert classify("text/xml", URLSET)[0] == "sitemap"
    assert classify("application/json", '{"a":[1]}') == ("json", {"a": [1]})
    assert classify("text/plain", "[1,2]") == ("json", [1, 2])
    assert classify("text/html", "<p>hi</p>")[0] == "text"


def test_openapi_operations_and_refs():
    doc = {
        "openapi": "3.0.0", "info": {"title": "Pets"}, "servers": [{"url": "/v2"}],
        "components": {"parameters": {"Limit": {"name": "limit", "in": "query", "schema": {"type": "integer", "default": 10}}}},
        "paths": {
            "/pets/{id}": {
                "parameters": [{"name": "id", "in": "path", "required": True, "schema": {"type": "string"}}],
                "get": {"summary": "One pet", "parameters": [{"$ref": "#/components/parameters/Limit"}]},
                "post": {"requestBody": {}},
            }
        },
    }
    out = parse_openapi(doc, "https://api.x.com/openapi.json")
    assert out["base"] == "https://api.x.com/v2"
    get = next(o for o in out["operations"] if o["method"] == "GET")
    assert [p["name"] for p in get["params"]] == ["id", "limit"] and get["params"][0]["required"]
    assert get["params"][1]["default"] == 10
    assert next(o for o in out["operations"] if o["method"] == "POST")["has_body"]
    with pytest.raises(EndpointError):
        parse_openapi({"hello": 1}, "https://x.com/")


def test_headers_and_url_building():
    assert check_headers({"Accept": "application/json"}) == {"Accept": "application/json"}
    for bad in ("Authorization", "Cookie", "X-Api-Key"):
        with pytest.raises(EndpointError):
            check_headers({bad: "x"})
    with pytest.raises(EndpointError):
        check_headers({"Accept": "a\nb"})
    assert build_url("https://x.com/a?x=1", [("q", "a b")]) == "https://x.com/a?x=1&q=a+b"


async def test_run_get_parses_json(anyio_backend):
    seen = {}

    def handler(req: httpx.Request):
        if req.url.path == "/robots.txt":
            return httpx.Response(404)
        seen["accept"] = req.headers.get("accept")
        seen["q"] = req.url.query.decode()
        return httpx.Response(200, json={"items": [{"a": 1}]})

    f = make_fetcher(handler)
    out = await run_endpoint(f, url="https://x.com/api", params=[("q", "1")], headers={"Accept": "application/json"})
    assert out["kind"] == "json" and out["data"] == {"items": [{"a": 1}]} and out["status"] == 200
    assert seen == {"accept": "application/json", "q": "q=1"}
    await f.aclose()


async def test_post_needs_explicit_flag(anyio_backend):
    calls = []

    def handler(req: httpx.Request):
        if req.url.path == "/robots.txt":
            return httpx.Response(404)
        calls.append(req.method)
        return httpx.Response(200, json={"ok": True})

    f = make_fetcher(handler)
    with pytest.raises(EndpointError):
        await run_endpoint(f, url="https://x.com/api", method="POST", body="{}")
    assert calls == []
    out = await run_endpoint(f, url="https://x.com/api", method="POST", body="{}", allow_post=True,
                             headers={"Content-Type": "application/json"})
    assert out["method"] == "POST" and calls == ["POST"]
    with pytest.raises(EndpointError):
        await run_endpoint(f, url="https://x.com/api", method="GET", body="{}")
    await f.aclose()


async def test_run_is_still_guarded(anyio_backend):
    f = make_fetcher(lambda r: httpx.Response(200, text="x"))
    for url in ("http://127.0.0.1/x", "http://169.254.169.254/latest", "http://x.com:22/"):
        with pytest.raises(BlockedTarget):
            await run_endpoint(f, url=url)
        with pytest.raises(BlockedTarget):
            await run_endpoint(f, url=url, method="POST", allow_post=True)
    await f.aclose()


async def test_run_respects_robots(anyio_backend):
    from quarri.fetcher import RobotsDisallowed

    def handler(req):
        if req.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow: /api")
        return httpx.Response(200, json={})

    f = make_fetcher(handler)
    with pytest.raises(RobotsDisallowed):
        await run_endpoint(f, url="https://x.com/api")
    await f.aclose()


def test_rss_channel_link_skips_empty_atom_link():
    xml = ('<rss xmlns:atom="http://www.w3.org/2005/Atom" version="2.0"><channel><title>T</title>'
           '<atom:link href="https://x.com/feed" rel="self"/><link>https://x.com/</link></channel></rss>')
    assert parse_feed(xml)["link"] == "https://x.com/"
