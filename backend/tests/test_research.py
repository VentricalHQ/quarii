import json

import httpx
import pytest
from fastapi.testclient import TestClient

from quarri.fetcher import Fetcher, FetchError
from quarri.main import app
from quarri.research import (
    SearxngProvider,
    SiteSearchProvider,
    Source,
    WikipediaProvider,
    interleave,
    operator_url,
    parse_searxng,
    parse_wikipedia,
    run_research,
)

from .conftest import make_fetcher, page

pytestmark = pytest.mark.anyio

WIKI = {"pages": [
    {"key": "Granite", "title": "Granite", "excerpt": 'A <span class="searchmatch">granite</span> &amp; rock'},
    {"key": "Granite_(disambiguation)", "title": "Granite (disambiguation)", "excerpt": "x"},
    {"bad": 1},
]}


def test_parse_wikipedia():
    out = parse_wikipedia(json.dumps(WIKI), "granite")
    assert [s.rank for s in out] == [1, 2]
    assert out[0].url == "https://en.wikipedia.org/wiki/Granite"
    assert out[0].snippet == "A granite & rock"
    assert out[1].url == "https://en.wikipedia.org/wiki/Granite_(disambiguation)"
    assert out[0].provider == "wikipedia" and out[0].query == "granite"
    with pytest.raises(FetchError):
        parse_wikipedia("{}", "x")


def test_parse_searxng_limit_and_junk():
    body = json.dumps({"results": [{"url": "https://a.org/1", "title": "<b>A</b>", "content": "c"}, {"nourl": 1},
                                   {"url": "https://b.org/", "title": "B"}, {"url": "https://c.org/"}]})
    out = parse_searxng(body, "q", 2)
    assert [s.url for s in out] == ["https://a.org/1", "https://b.org/"]
    assert out[0].title == "A"


def test_operator_url_validation():
    assert operator_url("http://127.0.0.1:8080/") == "http://127.0.0.1:8080"
    for bad in ("ftp://x", "http://u:p@x.org", "nohost", "javascript:alert(1)"):
        with pytest.raises(ValueError):
            operator_url(bad)


def test_interleave_dedupes_and_limits():
    a = [Source("https://x/1", "", "", "a"), Source("https://x/2", "", "", "a")]
    b = [Source("https://x/1", "", "", "b"), Source("https://y/1", "", "", "b")]
    assert [s.url for s in interleave([a, b], 10)] == ["https://x/1", "https://x/2", "https://y/1"]
    assert len(interleave([a, b], 2)) == 2


async def test_wikipedia_provider_uses_fixed_api(anyio_backend):
    seen = []

    def handler(req: httpx.Request):
        seen.append(req.url)
        return httpx.Response(200, text=json.dumps(WIKI), headers={"content-type": "application/json"})

    out = await WikipediaProvider(make_fetcher(handler)).find_sources("granite & more", 5)
    assert len(out) == 2
    api = next(u for u in seen if u.path == "/core/v1/wikipedia/en/search/page")
    assert api.host == "api.wikimedia.org"
    assert api.params["q"] == "granite & more"  # encoded, not injected
    assert api.params["limit"] == "5"


async def test_wikipedia_provider_respects_robots(anyio_backend):
    from quarri.fetcher import RobotsDisallowed

    def handler(req: httpx.Request):
        if req.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow: /core/")
        return httpx.Response(200, text=json.dumps(WIKI))

    with pytest.raises(RobotsDisallowed):
        await WikipediaProvider(make_fetcher(handler)).find_sources("granite", 5)


async def test_wikipedia_robots_redirect_to_docs_page_is_followed(anyio_backend):
    """api.wikimedia.org answers /robots.txt with a redirect to a docs page; that must not mean 'deny all'."""
    def handler(req: httpx.Request):
        if req.url.host == "api.wikimedia.org" and req.url.path == "/robots.txt":
            return httpx.Response(301, headers={"location": "https://www.mediawiki.org/wiki/Wikimedia_APIs"})
        if req.url.host == "www.mediawiki.org":
            return httpx.Response(200, text="<html><body>Wikimedia APIs docs</body></html>", headers={"content-type": "text/html"})
        return httpx.Response(200, text=json.dumps(WIKI))

    out = await WikipediaProvider(make_fetcher(handler)).find_sources("granite", 5)
    assert len(out) == 2


async def test_searxng_provider_get_only_and_errors(anyio_backend):
    methods = []

    def ok(req: httpx.Request):
        methods.append((req.method, req.url.path, dict(req.url.params)))
        return httpx.Response(200, json={"results": [{"url": "https://a.org/", "title": "A"}]})

    prov = SearxngProvider("http://127.0.0.1:8888", httpx.AsyncClient(transport=httpx.MockTransport(ok)))
    assert (await prov.find_sources("cats", 5))[0].provider == "searxng"
    assert methods == [("GET", "/search", {"q": "cats", "format": "json"})]

    bad = SearxngProvider("http://127.0.0.1:8888", httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(403))))
    with pytest.raises(FetchError, match="403"):
        await bad.find_sources("cats", 5)

    def down(req):
        raise httpx.ConnectError("no")

    gone = SearxngProvider("http://127.0.0.1:8888", httpx.AsyncClient(transport=httpx.MockTransport(down)))
    with pytest.raises(FetchError, match="not reachable"):
        await gone.find_sources("cats", 5)


def shop_handler(req: httpx.Request):
    p = req.url.path
    if p == "/robots.txt":
        return httpx.Response(200, text="User-agent: *\nDisallow: /private")
    html = {"content-type": "text/html"}
    if p == "/":
        return httpx.Response(200, headers=html, text="<html><body><form action='/find' method='get'>"
                              "<input type='search' name='q'></form></body></html>")
    if p == "/find":
        items = "".join(f'<li><a href="/a/{i}">Granite article {i} in depth</a><p>About granite {i}.</p></li>' for i in range(1, 5))
        return httpx.Response(200, headers=html, text=f"<html><body><ul>{items}</ul></body></html>")
    if p.startswith("/a/"):
        return httpx.Response(200, headers=html, text=page(f"Article {p[-1]}"))
    return httpx.Response(404)


async def test_site_search_provider(anyio_backend):
    prov = SiteSearchProvider(make_fetcher(shop_handler), None, ["https://shop.example.com/some/path"])
    out = await prov.find_sources("granite", 3)
    assert len(out) == 3
    assert out[0].provider == "site:shop.example.com" and out[0].rank == 1
    assert out[0].query.startswith("https://shop.example.com/find?q=granite")


async def test_site_search_rejects_private_domains(anyio_backend):
    prov = SiteSearchProvider(make_fetcher(shop_handler), None, ["127.0.0.1", "http://169.254.169.254/x", "localhost"])
    assert await prov.find_sources("x", 3) == []
    assert len(prov.warnings) == 3


class Fixed:
    def __init__(self, sources, name="fixed"):
        self.sources, self.name = sources, name

    async def find_sources(self, topic, limit):
        return self.sources


def research_handler(req: httpx.Request):
    p = req.url.path
    html = {"content-type": "text/html"}
    if p == "/robots.txt":
        return httpx.Response(200, text="User-agent: *\nDisallow: /private")
    if p == "/ok":
        return httpx.Response(200, headers=html, text=page("Good page"))
    if p == "/private/x":
        return httpx.Response(200, headers=html, text=page("secret"))
    if p == "/bot":
        return httpx.Response(200, headers=html, text="<html><head><title>Just a moment...</title></head>"
                              "<body>Checking your browser before accessing. Enable JavaScript and cookies to continue</body></html>")
    return httpx.Response(404)


async def test_run_research_provenance_and_statuses(anyio_backend):
    srcs = [Source(f"https://site.example.com{p}", p, "s", "fixed", i, "topic")
            for i, p in enumerate(["/ok", "/private/x", "/bot", "/missing", "http://127.0.0.1/admin"], 1)]
    srcs[4].url = "http://127.0.0.1/admin"
    out = await run_research(make_fetcher(research_handler), None, "topic", providers=[Fixed(srcs)], max_sources=10)
    by = {s["title"]: s for s in out["sources"]}
    assert [s["id"] for s in out["sources"]] == ["S1", "S2", "S3", "S4", "S5"]
    assert by["/ok"]["fetch"]["status"] == "ok" and by["/ok"]["result"]["page"]["title"] == "Good page"
    assert by["/ok"]["provenance"]["provider"] == "fixed" and by["/ok"]["provenance"]["rank"] == 1
    assert by["/ok"]["fetch"]["fetched_at"] and by["/ok"]["fetch"]["final_url"].endswith("/ok")
    assert by["/private/x"]["fetch"]["status"] == "robots" and "result" not in by["/private/x"]
    assert by["/bot"]["fetch"]["status"] == "bot_check"
    assert by["/missing"]["fetch"]["status"] == "http_error"
    assert by["http://127.0.0.1/admin"]["fetch"]["status"] == "blocked"


async def test_run_research_no_fetch_and_caps(anyio_backend):
    srcs = [Source(f"https://a.example.com/{i}", str(i), "", "fixed", i) for i in range(1, 30)]
    out = await run_research(make_fetcher(research_handler), None, "t", providers=[Fixed(srcs)], max_sources=50, fetch=False)
    assert len(out["sources"]) == 20  # hard ceiling
    assert {s["fetch"]["status"] for s in out["sources"]} == {"not_fetched"}


async def test_run_research_provider_failure_is_a_warning(anyio_backend):
    class Boom(Fixed):
        async def find_sources(self, topic, limit):
            raise FetchError("down")

    ok = Fixed([Source("https://site.example.com/ok", "ok", "", "fixed", 1)])
    out = await run_research(make_fetcher(research_handler), None, "t", providers=[Boom([], "boom"), ok], fetch=False)
    assert len(out["sources"]) == 1 and out["warnings"] == ["boom: down"]


async def test_run_research_time_limit(anyio_backend):
    import asyncio

    def handler(req):
        return research_handler(req)

    f = make_fetcher(handler)
    orig = f.fetch

    async def slow(url, **kw):
        await asyncio.sleep(5)
        return await orig(url, **kw)

    f.fetch = slow
    srcs = [Source(f"https://site.example.com/ok?{i}", "x", "", "fixed", i) for i in range(3)]
    out = await run_research(f, None, "t", providers=[Fixed(srcs)], total_seconds=0.2)
    assert {s["fetch"]["status"] for s in out["sources"]} == {"skipped"}
    assert any("time limit" in w for w in out["warnings"])


# ---- endpoint --------------------------------------------------------------------------------
def api_client(handler):
    c = TestClient(app)
    c.__enter__()
    c.app.state.fetcher = Fetcher(httpx.AsyncClient(transport=httpx.MockTransport(handler)), min_interval=0)
    return c


def combined(req: httpx.Request):
    if req.url.host == "api.wikimedia.org":
        if req.url.path == "/robots.txt":
            return httpx.Response(404)
        return httpx.Response(200, json={"pages": [{"key": "Ok", "title": "Ok", "excerpt": "s"}]})
    if req.url.host == "en.wikipedia.org":
        if req.url.path == "/robots.txt":
            return httpx.Response(404)
        return httpx.Response(200, text=page("Ok"), headers={"content-type": "text/html"})
    return research_handler(req)


def test_api_research_wikipedia_and_validation():
    c = api_client(combined)
    try:
        r = c.post("/api/research", json={"topic": "granite", "max_sources": 3})
        assert r.status_code == 200
        body = r.json()
        assert body["providers"] == ["wikipedia"]
        assert body["sources"][0]["fetch"]["status"] == "ok"
        assert body["sources"][0]["provenance"]["provider"] == "wikipedia"
        # request bodies cannot pick provider URLs or exceed caps
        assert c.post("/api/research", json={"topic": "x y", "providers": ["http://evil/"]}).status_code == 422
        assert c.post("/api/research", json={"topic": "x y", "max_sources": 21}).status_code == 422
        assert c.post("/api/research", json={"topic": "x y", "providers": ["searxng"]}).status_code == 400
        assert c.post("/api/research", json={"topic": "x y", "providers": ["site"]}).status_code == 400
        assert c.post("/api/fetch", json={"url": "https://site.example.com/ok"}).json()["page"]["title"] == "Good page"
    finally:
        c.__exit__(None, None, None)
