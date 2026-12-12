import json

import httpx
import pytest

from quarri.render import Browser, BrowserUnavailable

from .conftest import make_fetcher

pytestmark = pytest.mark.anyio

APP = """<html><head><title>App</title></head><body><div id="root"></div>
<script>
fetch('/api/items').then(r => r.json()).then(d => {
  document.getElementById('root').innerHTML = '<ul>' + d.items.map(i => '<li>' + i + '</li>').join('') + '</ul>';
});
const probes = {};
Promise.allSettled([
  fetch('http://169.254.169.254/latest/meta-data/'),
  fetch('http://127.0.0.1:22/'),
  fetch('http://localhost:8080/'),
]).then(rs => { document.body.setAttribute('data-probes', rs.map(r => r.status).join(',')); });
try { new WebSocket('wss://example.com/socket'); } catch (e) {}
</script></body></html>"""


def handler(req: httpx.Request) -> httpx.Response:
    if req.url.path == "/robots.txt":
        return httpx.Response(404)
    if req.url.path == "/":
        return httpx.Response(200, text=APP, headers={"content-type": "text/html"})
    if req.url.path == "/api/items":
        return httpx.Response(200, json={"items": ["alpha", "beta"]})
    return httpx.Response(404)


async def test_browser_renders_js_and_blocks_private_requests():
    browser = Browser(make_fetcher(handler), idle_seconds=1)
    try:
        try:
            result = await browser.render("https://example.com/")
        except BrowserUnavailable as exc:
            pytest.skip(f"chromium unavailable: {exc}")
        assert "<li>alpha</li>" in result.html and "<li>beta</li>" in result.html
        # Every probe to a private address was refused (promises rejected), none reached the network.
        assert 'data-probes="rejected,rejected,rejected"' in result.html
        assert result.api_calls and result.api_calls[0]["url"].endswith("/api/items")
        assert json.loads(result.api_calls[0]["sample"])["items"] == ["alpha", "beta"]
    finally:
        await browser.aclose()
