import json

import httpx
import pytest
from fastapi.testclient import TestClient

from quarri.archive import lookup_snapshot
from quarri.fetcher import Fetcher
from quarri.guard import BlockedTarget
from quarri.main import app

from .conftest import make_fetcher

pytestmark = pytest.mark.anyio

SNAP = {"archived_snapshots": {"closest": {
    "status": "200", "available": True, "timestamp": "20260101000000",
    "url": "http://web.archive.org/web/20260101000000/https://site.com/a"}}}


def archive_handler(payload):
    def h(req: httpx.Request):
        if req.url.path == "/robots.txt":
            return httpx.Response(404)
        return httpx.Response(200, text=json.dumps(payload), headers={"content-type": "application/json"})
    return h


async def test_lookup_returns_https_snapshot_on_archive(anyio_backend):
    f = make_fetcher(archive_handler(SNAP))
    snap = await lookup_snapshot(f, "https://site.com/a")
    assert snap == {"snapshot_url": "https://web.archive.org/web/20260101000000/https://site.com/a",
                    "timestamp": "20260101000000"}
    await f.aclose()


async def test_lookup_none_when_missing_or_off_archive(anyio_backend):
    f = make_fetcher(archive_handler({"archived_snapshots": {}}))
    assert await lookup_snapshot(f, "https://site.com/a") is None
    evil = {"archived_snapshots": {"closest": {"available": True, "status": "200", "url": "https://evil.com/x"}}}
    f2 = make_fetcher(archive_handler(evil))
    assert await lookup_snapshot(f2, "https://site.com/a") is None
    await f.aclose(); await f2.aclose()


async def test_lookup_refuses_private_targets(anyio_backend):
    f = make_fetcher(archive_handler(SNAP))
    with pytest.raises(BlockedTarget):
        await lookup_snapshot(f, "http://127.0.0.1/a")
    await f.aclose()


def test_extract_endpoint_parses_without_fetching():
    def boom(req):
        raise AssertionError("no network allowed")
    with TestClient(app) as c:
        c.app.state.fetcher = Fetcher(httpx.AsyncClient(transport=httpx.MockTransport(boom)), min_interval=0)
        html = "<html><head><title>Saved</title></head><body><h1>Saved</h1><p>" + "Real content here. " * 40 + '</p><a href="/next">Next</a></body></html>'
        r = c.post("/api/extract", json={"html": html, "url": "https://site.com/a"})
        assert r.status_code == 200
        d = r.json()
        assert d["method"] == "imported" and d["page"]["title"] == "Saved"
        assert any(l["url"] == "https://site.com/next" for l in d["page"]["links"])
        assert "did not fetch" in d["warning"]
        # works with no URL at all
        assert c.post("/api/extract", json={"html": html}).status_code == 200
        # private URL as the claimed origin is refused
        assert c.post("/api/extract", json={"html": html, "url": "http://127.0.0.1/"}).status_code == 400


def test_extract_flags_a_saved_challenge_page():
    html = "<html><head><title>Just a moment...</title></head><body>Checking your browser before accessing</body></html>"
    with TestClient(app) as c:
        d = c.post("/api/extract", json={"html": html, "url": "https://site.com/"}).json()
    assert "bot check" in d["warning"]
