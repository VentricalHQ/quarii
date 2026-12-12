import httpx
import pytest
from fastapi.testclient import TestClient

from quarri.fetcher import Fetcher
from quarri.guard import BlockedTarget
from quarri.main import app

from .conftest import make_fetcher

pytestmark = pytest.mark.anyio


def media_handler(req: httpx.Request) -> httpx.Response:
    p = req.url.path
    if p == "/robots.txt":
        return httpx.Response(200, text="User-agent: *\nDisallow: /nope")
    if p == "/clip.mp4":
        return httpx.Response(200, content=b"\x00" * 4096, headers={"content-type": "video/mp4"})
    if p == "/evil.html":
        return httpx.Response(200, text="<script>alert(1)</script>", headers={"content-type": "text/html"})
    if p == "/go":
        return httpx.Response(302, headers={"location": "http://169.254.169.254/latest/meta-data/"})
    if p == "/missing":
        return httpx.Response(404)
    return httpx.Response(404)


async def test_stream_blocks_redirect_to_private(anyio_backend):
    f = make_fetcher(media_handler)
    with pytest.raises(BlockedTarget):
        async with f.stream("https://example.com/go"):
            pass


def client_with(handler):
    c = TestClient(app)
    c.__enter__()
    c.app.state.fetcher = Fetcher(
        httpx.AsyncClient(transport=httpx.MockTransport(handler)), min_interval=0
    )
    return c


def test_download_streams_with_safe_headers():
    c = client_with(media_handler)
    try:
        r = c.get("/api/download", params={"url": "https://example.com/clip.mp4"})
        assert r.status_code == 200 and len(r.content) == 4096
        assert r.headers["content-type"] == "video/mp4"
        assert r.headers["content-disposition"].startswith("attachment")
        assert r.headers["x-content-type-options"] == "nosniff"
        assert "sandbox" in r.headers["content-security-policy"]
    finally:
        c.__exit__(None, None, None)


def test_download_html_is_still_an_attachment():
    c = client_with(media_handler)
    try:
        r = c.get("/api/download", params={"url": "https://example.com/evil.html"})
        assert r.headers["content-disposition"].startswith("attachment")
        assert "sandbox" in r.headers["content-security-policy"]
    finally:
        c.__exit__(None, None, None)


def test_download_rejections():
    c = client_with(media_handler)
    try:
        assert c.get("/api/download", params={"url": "http://169.254.169.254/"}).status_code == 400
        assert c.get("/api/download", params={"url": "https://example.com/go"}).status_code == 400
        assert c.get("/api/download", params={"url": "https://example.com/nope"}).status_code == 403
        assert c.get("/api/download", params={"url": "https://example.com/missing"}).status_code == 502
        assert c.app.state.downloads == 0  # nothing leaked
    finally:
        c.__exit__(None, None, None)


def test_dev_console_and_crawl_validation():
    c = client_with(media_handler)
    try:
        assert c.get("/dev").status_code == 200
        r = c.post("/api/crawls", json={"seeds": ["http://127.0.0.1/"]})
        assert r.status_code == 400
        r = c.post("/api/crawls", json={"seeds": ["https://example.com/"], "max_pages": 999999})
        assert r.status_code == 422  # over the hard ceiling
    finally:
        c.__exit__(None, None, None)


def test_fetch_reports_bot_check_and_skips_browser():
    chal = ('<html><head><title>Just a moment...</title></head><body><script src="/x.js"></script>'
            "<p>Checking your browser before accessing the site.</p></body></html>")

    def handler(req):
        if req.url.path == "/robots.txt":
            return httpx.Response(404)
        return httpx.Response(200, text=chal, headers={"content-type": "text/html"})

    c = client_with(handler)
    try:
        r = c.post("/api/fetch", json={"url": "https://example.com/", "render": "always"})
        body = r.json()
        assert r.status_code == 200 and body["challenge"] and "does not bypass" in body["warning"]
        assert body["method"] == "static"  # never rendered, even when forced
    finally:
        c.__exit__(None, None, None)


def image_handler(req: httpx.Request) -> httpx.Response:
    p = req.url.path
    if p == "/robots.txt":
        return httpx.Response(404)
    if p == "/a.png":
        return httpx.Response(200, content=b"\x89PNG" + b"\x00" * 64, headers={"content-type": "image/png"})
    if p == "/x.svg":
        return httpx.Response(200, text="<svg onload='alert(1)'/>", headers={"content-type": "image/svg+xml"})
    if p == "/fake.png":
        return httpx.Response(200, text="<script>1</script>", headers={"content-type": "text/html"})
    if p == "/big.png":
        return httpx.Response(200, content=b"\x00" * (9 * 1024 * 1024), headers={"content-type": "image/png"})
    return httpx.Response(404)


def test_image_preview_allows_raster_only_with_safe_headers():
    c = client_with(image_handler)
    ok = c.get("/api/image", params={"url": "https://img.example.com/a.png"})
    assert ok.status_code == 200 and ok.headers["content-type"] == "image/png"
    assert ok.headers["x-content-type-options"] == "nosniff" and "sandbox" in ok.headers["content-security-policy"]
    assert c.get("/api/image", params={"url": "https://img.example.com/x.svg"}).status_code == 415
    assert c.get("/api/image", params={"url": "https://img.example.com/fake.png"}).status_code == 415
    assert c.get("/api/image", params={"url": "https://img.example.com/big.png"}).status_code == 413
    assert c.get("/api/image", params={"url": "https://img.example.com/none.png"}).status_code == 502
    assert c.get("/api/image", params={"url": "http://127.0.0.1/a.png"}).status_code == 400
