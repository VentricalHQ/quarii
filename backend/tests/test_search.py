import httpx
import pytest

from quarri.fetcher import RobotsDisallowed
from quarri.guard import BlockedTarget
from quarri.search import (
    build_search_url,
    clean_template,
    extract_results,
    find_search_endpoints,
    next_page_url,
    run_search,
)

from .conftest import make_fetcher

pytestmark = pytest.mark.anyio


def results_page(items, nxt=None, extra_nav=True):
    nav = '<nav><a href="/">Home page of the site</a><a href="/about">About this entire site</a></nav>' if extra_nav else ""
    lis = "".join(
        f'<li class="result"><a href="/article/{i}">Result number {i} about climate policy</a>'
        f"<p>Summary text for result {i} that explains things.</p></li>"
        for i in items
    )
    more = f'<a rel="next" href="{nxt}">Next</a>' if nxt else ""
    return f"<html><body>{nav}<ul>{lis}</ul>{more}<footer><a href='/privacy'>Privacy policy and terms</a></footer></body></html>"


def test_clean_template_variants():
    assert clean_template("https://x.com/s?q={searchTerms}&p={startPage?}&l={language?}") == "https://x.com/s?q={query}"
    assert clean_template("https://x.com/search/{searchTerms}") == "https://x.com/search/{query}"
    assert clean_template("https://x.com/s?nothing=1") is None


def test_build_search_url_encodes_and_validates():
    assert build_search_url("https://x.com/s?q={query}", "a b&c") == "https://x.com/s?q=a+b%26c"
    assert build_search_url("https://x.com/search/{query}", "a b") == "https://x.com/search/a%20b"
    with pytest.raises(ValueError):
        build_search_url("https://x.com/s?q=1", "x")
    with pytest.raises(ValueError):
        build_search_url("https://x.com/s?q={query}", "  ")
    with pytest.raises(BlockedTarget):
        build_search_url("http://127.0.0.1/s?q={query}", "x")
    with pytest.raises(BlockedTarget):
        build_search_url("http://169.254.169.254/{query}", "x")


async def test_detect_opensearch_searchaction_and_form(anyio_backend):
    home = """<html><head>
      <link rel="search" type="application/opensearchdescription+xml" href="/os.xml">
      <script type="application/ld+json">{"@type":"WebSite","potentialAction":{"@type":"SearchAction",
        "target":{"@type":"EntryPoint","urlTemplate":"https://example.com/find?term={search_term_string}"},
        "query-input":"required name=search_term_string"}}</script></head>
      <body><form action="/lookup" method="get"><input type="hidden" name="lang" value="en">
      <input type="search" name="kw" placeholder="Search"></form>
      <form action="/login" method="post"><input name="user"><input type="password" name="pw"></form></body></html>"""
    osxml = '<OpenSearchDescription><ShortName>Demo</ShortName><Url type="text/html" template="https://example.com/s?q={searchTerms}&amp;page={startPage?}"/></OpenSearchDescription>'

    def handler(req):
        if req.url.path == "/robots.txt":
            return httpx.Response(404)
        if req.url.path == "/os.xml":
            return httpx.Response(200, text=osxml, headers={"content-type": "application/xml"})
        return httpx.Response(200, text=home, headers={"content-type": "text/html"})

    eps = await find_search_endpoints(make_fetcher(handler), "https://example.com/", home)
    templates = {e["template"]: e["source"] for e in eps}
    assert templates["https://example.com/s?q={query}"] == "OpenSearch"
    assert templates["https://example.com/find?term={query}"] == "schema.org SearchAction"
    assert templates["https://example.com/lookup?lang=en&kw={query}"] == "search form"
    assert len(eps) == 3  # the POST login form is ignored


def test_extract_results_ignores_navigation_and_footer():
    out = extract_results(results_page(range(1, 6)), "https://example.com/search?q=x")
    assert [r["url"] for r in out] == [f"https://example.com/article/{i}" for i in range(1, 6)]
    assert out[0]["snippet"].startswith("Summary text for result 1")


def test_next_page_variants():
    assert next_page_url(results_page([1, 2, 3], nxt="/search?q=x&page=2"), "https://example.com/search?q=x") == "https://example.com/search?q=x&page=2"
    assert next_page_url("<html></html>", "https://example.com/s?q=x&page=2") == "https://example.com/s?q=x&page=3"
    assert next_page_url("<html></html>", "https://example.com/s?q=x") is None


async def test_run_search_follows_pages_and_dedupes(anyio_backend):
    def handler(req):
        if req.url.path == "/robots.txt":
            return httpx.Response(404)
        page = req.url.params.get("page", "1")
        pages = {"1": results_page([1, 2, 3], nxt="/search?q=climate&page=2"),
                 "2": results_page([3, 4, 5], nxt="/search?q=climate&page=3"),
                 "3": results_page([6, 7, 8])}
        return httpx.Response(200, text=pages[page], headers={"content-type": "text/html"})

    out = await run_search(make_fetcher(handler), None, "https://example.com/search?q={query}", "climate",
                           max_pages=3, max_results=50, delay=0.5)
    urls = [r["url"] for r in out["results"]]
    assert urls == [f"https://example.com/article/{i}" for i in range(1, 9)]  # 3 not repeated
    assert [p["found"] for p in out["pages"]] == [3, 2, 3]
    assert out["results"][3]["page"] == 2


async def test_run_search_respects_limits_and_robots(anyio_backend):
    def handler(req):
        if req.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow: /blocked")
        return httpx.Response(200, text=results_page(range(1, 11)), headers={"content-type": "text/html"})

    f = make_fetcher(handler)
    out = await run_search(f, None, "https://example.com/search?q={query}", "x", max_results=4, delay=0.5)
    assert len(out["results"]) == 4
    with pytest.raises(RobotsDisallowed):
        await run_search(f, None, "https://example.com/blocked?q={query}", "x", delay=0.5)


async def test_run_search_warns_when_nothing_found(anyio_backend):
    def handler(req):
        if req.url.path == "/robots.txt":
            return httpx.Response(404)
        return httpx.Response(200, text="<html><body><p>No results.</p></body></html>", headers={"content-type": "text/html"})

    out = await run_search(make_fetcher(handler), None, "https://example.com/s?q={query}", "x", delay=0.5)
    assert out["results"] == [] and out["warnings"]


# ---- regressions found on real sites ----------------------------------------------------------
def blog_search_page():
    """Hackaday-like: results are <article><header><h1><a>, each with per-post taxonomy classes; a
    'recent posts' sidebar has more links, but none mention the query."""
    arts = "".join(
        f'<article class="post-{i} post type-post tag-raspberry-pi tag-x{i} category-c{i}">'
        f'<header class="entry-header"><h1 class="entry-title"><a href="/2026/11/{i}/post-{i}/">'
        f"Raspberry Pi project number {i} explained</a></h1></header>"
        f'<div class="entry-content"><p>Excerpt about the build.</p>'
        f'<p><a href="/2026/11/{i}/post-{i}/#more">Continue reading “Raspberry Pi project {i}”</a></p></div></article>'
        for i in range(1, 6)
    )
    side = "".join(
        f'<li><div class="entry-intro"><h2><a href="/2026/12/0{i}/unrelated-{i}/">Completely unrelated news item {i}</a></h2></div></li>'
        for i in range(1, 9)
    )
    return f'<html><body><main class="site-main">{arts}</main><aside class="widget widget-recent-posts"><ul>{side}</ul></aside></body></html>'


def test_results_inside_article_headers_beat_a_bigger_sidebar():
    out = extract_results(blog_search_page(), "https://x.com/blog/?s=raspberry", "", "raspberry pi")
    assert [r["url"] for r in out] == [f"https://x.com/2026/11/{i}/post-{i}/" for i in range(1, 6)]


def test_read_more_links_are_not_results():
    html = "<html><body><ul>" + "".join(
        f'<li class="r"><a href="/a/{i}">Read more about story number {i}</a></li>' for i in range(5)
    ) + "</ul></body></html>"
    assert extract_results(html, "https://x.com/s") == []


async def test_bot_check_page_is_reported_not_bypassed(anyio_backend):
    challenge = ('<html><head><title>Client Challenge</title></head><body><script src="/c.js"></script>'
                 "<p>JavaScript is disabled in your browser. Please enable JavaScript to proceed.</p></body></html>")
    calls = []

    def handler(req):
        calls.append(req.url.path)
        if req.url.path == "/robots.txt":
            return httpx.Response(404)
        return httpx.Response(200, text=challenge, headers={"content-type": "text/html"})

    class NeverRender:
        async def render(self, url, **kw):  # a bot check must never reach the browser
            raise AssertionError("browser must not run on a bot check")

    out = await run_search(make_fetcher(handler), NeverRender(), "https://x.com/search?q={query}", "web scraper", delay=0.5)
    assert out["results"] == []
    assert any("bot check" in w for w in out["warnings"])


def test_is_challenge_detection():
    from quarri.extract import extract
    from quarri.strategy import is_challenge

    for title in ("Client Challenge", "Just a moment...", "Attention Required! | Cloudflare", "Access denied"):
        html = f"<html><head><title>{title}</title></head><body><p>x</p></body></html>"
        assert is_challenge(html, extract(html, "https://x.com/"))
    ok = "<html><head><title>Docs</title></head><body>" + "<p>Real documentation text. </p>" * 60 + "</body></html>"
    assert is_challenge(ok, extract(ok, "https://x.com/")) is None
