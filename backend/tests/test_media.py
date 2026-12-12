from urllib.parse import parse_qs, unquote, urlsplit

import httpx
import pytest
from fastapi.testclient import TestClient

from quarri.extract import extract
from quarri.fetcher import Fetcher
from quarri.main import app
from quarri.media import Unsupported, kind_of, rewrite_playlist

BASE = "https://cdn.example.com/live/"


def media_of(html: str, url: str = "https://example.com/watch/1") -> dict[str, dict]:
    return {m["url"]: m for m in extract(html, url)["media"]}


# ---- detection ----------------------------------------------------------------------------------
def test_kind_of():
    assert kind_of("https://x.com/a.mp4") == "video"
    assert kind_of("https://x.com/a.MP3?token=1") == "audio"
    assert kind_of("https://x.com/live/index.m3u8") == "hls"
    assert kind_of("https://x.com/stream", "application/vnd.apple.mpegurl") == "hls"
    assert kind_of("https://x.com/a.mpd") == "dash"
    assert kind_of("https://x.com/page.html") is None


def test_finds_media_in_tags_meta_jsonld_links_and_scripts():
    html = """<html><head>
      <meta property="og:video" content="https://cdn.example.com/og.mp4">
      <script type="application/ld+json">{"@type":"VideoObject","name":"Debate","contentUrl":"https://cdn.example.com/debate.mp4",
        "embedUrl":"https://www.youtube.com/embed/abc"}</script>
    </head><body>
      <video src="/clip.webm" title="Clip"></video>
      <video><source src="main.m3u8" type="application/x-mpegURL"><source src="//cdn.example.com/alt.mp4" type="video/mp4"></video>
      <audio controls src="https://cdn.example.com/talk.mp3"></audio>
      <iframe src="https://www.youtube.com/embed/xyz" title="Embedded"></iframe>
      <iframe src="https://ads.example.net/frame"></iframe>
      <a href="/files/session.mp4">Download the session</a>
      <a href="javascript:void(0)">no</a>
      <script>var cfg = {"hls":"https:\\/\\/live.example.com\\/ch1\\/index.m3u8?t=1"};</script>
    </body></html>"""
    m = media_of(html)
    assert m["https://example.com/clip.webm"]["kind"] == "video" and m["https://example.com/clip.webm"]["title"] == "Clip"
    assert m["https://example.com/watch/main.m3u8"]["kind"] == "hls"
    assert m["https://cdn.example.com/alt.mp4"]["kind"] == "video"
    assert m["https://cdn.example.com/talk.mp3"]["kind"] == "audio"
    assert m["https://cdn.example.com/og.mp4"]["source"] == "meta og:video"
    assert m["https://cdn.example.com/debate.mp4"]["title"] == "Debate"
    assert m["https://www.youtube.com/embed/abc"]["kind"] == "embed"
    assert m["https://www.youtube.com/embed/xyz"]["kind"] == "embed"
    assert m["https://example.com/files/session.mp4"]["source"] == "link"
    assert m["https://live.example.com/ch1/index.m3u8?t=1"]["source"] == "page script"
    assert "https://ads.example.net/frame" not in m  # only known video embeds
    assert len(m) == len(set(m))  # no duplicates


def test_no_media_on_plain_page():
    assert extract("<html><body><p>hello</p><a href='/about'>About</a></body></html>", "https://x.com/")["media"] == []


# ---- HLS rewriting --------------------------------------------------------------------------------
def routes(text: str) -> list[tuple[str, str, str]]:
    """(path, kind, target) for every Quarri route in a rewritten playlist."""
    import re

    out = []
    for m in re.finditer(r"/api/(media|hls)\?([^\s\"]+)", text):
        q = parse_qs(urlsplit(m.group(0)).query)
        out.append((m.group(1), q.get("kind", [""])[0], unquote(q["url"][0])))
    return out


def test_master_playlist_points_variants_at_hls_route():
    master = ("#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=800000\nlow/index.m3u8\n"
              '#EXT-X-STREAM-INF:BANDWIDTH=2000000\nhttps://other.example.com/hi.m3u8\n'
              '#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="a",URI="audio/en.m3u8"\n')
    r = routes(rewrite_playlist(master, BASE))
    assert r == [("hls", "", BASE + "low/index.m3u8"), ("hls", "", "https://other.example.com/hi.m3u8"),
                 ("hls", "", BASE + "audio/en.m3u8")]


def test_media_playlist_segments_map_and_open_aes_key():
    pl = ('#EXTM3U\n#EXT-X-TARGETDURATION:6\n#EXT-X-KEY:METHOD=AES-128,URI="k.bin",IV=0x01\n'
          '#EXT-X-MAP:URI="init.mp4"\n#EXTINF:6.0,\nseg1.ts\n#EXTINF:6.0,\n../seg2.ts?x=1\n#EXT-X-ENDLIST\n')
    out = rewrite_playlist(pl, BASE)
    assert routes(out) == [("media", "key", BASE + "k.bin"), ("media", "seg", BASE + "init.mp4"),
                           ("media", "seg", BASE + "seg1.ts"), ("media", "seg", "https://cdn.example.com/seg2.ts?x=1")]
    assert "IV=0x01" in out and "#EXT-X-ENDLIST" in out  # everything else is left as it was


@pytest.mark.parametrize("key", [
    '#EXT-X-KEY:METHOD=SAMPLE-AES,URI="skd://x",KEYFORMAT="com.apple.streamingkeydelivery"',
    '#EXT-X-KEY:METHOD=AES-128,URI="https://lic.example.com/k",KEYFORMAT="urn:uuid:edef8ba9-79d6-4ace-a3c8-27dcd51d21ed"',
    '#EXT-X-SESSION-KEY:METHOD=SAMPLE-AES-CTR,URI="x"',
])
def test_drm_streams_are_refused(key):
    with pytest.raises(Unsupported, match="DRM"):
        rewrite_playlist(f"#EXTM3U\n{key}\n#EXTINF:6,\ns.ts\n", BASE)


def test_non_playlist_and_odd_schemes_are_refused():
    with pytest.raises(Unsupported):
        rewrite_playlist("<html>nope</html>", BASE)
    with pytest.raises(Unsupported):
        rewrite_playlist("#EXTM3U\n#EXTINF:6,\nfile:///etc/passwd\n", BASE)


# ---- endpoints ------------------------------------------------------------------------------------
VIDEO = bytes(range(256)) * 16  # 4096 bytes


def handler(req: httpx.Request) -> httpx.Response:
    p = req.url.path
    if p == "/robots.txt":
        return httpx.Response(200, text="User-agent: *\nDisallow: /private/")
    if p in ("/clip.mp4", "/blob"):
        rng = req.headers.get("range")
        ctype = "video/mp4" if p == "/clip.mp4" else "application/octet-stream"
        if rng:
            start, _, end = rng.removeprefix("bytes=").partition("-")
            s, e = int(start or 0), int(end) if end else len(VIDEO) - 1
            return httpx.Response(206, content=VIDEO[s : e + 1],
                                  headers={"content-type": ctype, "content-range": f"bytes {s}-{e}/{len(VIDEO)}", "accept-ranges": "bytes"})
        return httpx.Response(200, content=VIDEO, headers={"content-type": ctype, "accept-ranges": "bytes"})
    if p == "/page.html":
        return httpx.Response(200, text="<script>alert(1)</script>", headers={"content-type": "text/html"})
    if p == "/seg.ts":
        return httpx.Response(200, content=b"\x47" * 188, headers={"content-type": "video/mp2t"})
    if p == "/seg-octet.ts":
        return httpx.Response(200, content=b"\x47" * 188, headers={"content-type": "application/octet-stream"})
    if p == "/key.bin":
        return httpx.Response(200, content=b"k" * 16, headers={"content-type": "application/octet-stream"})
    if p == "/big-key.bin":
        return httpx.Response(200, content=b"k" * 9000, headers={"content-type": "application/octet-stream"})
    if p == "/live.m3u8":
        return httpx.Response(200, text="#EXTM3U\n#EXT-X-TARGETDURATION:4\n#EXTINF:4,\nseg.ts\n", headers={"content-type": "application/octet-stream"})
    if p == "/drm.m3u8":
        return httpx.Response(200, text='#EXTM3U\n#EXT-X-KEY:METHOD=SAMPLE-AES,URI="skd://k"\n#EXTINF:4,\nseg.ts\n')
    if p == "/private/clip.mp4":
        return httpx.Response(200, content=VIDEO, headers={"content-type": "video/mp4"})
    return httpx.Response(404)


@pytest.fixture
def client():
    with TestClient(app) as c:
        c.app.state.fetcher = Fetcher(httpx.AsyncClient(transport=httpx.MockTransport(handler)), min_interval=0)
        yield c


def test_file_plays_inline_with_safe_headers(client):
    r = client.get("/api/media", params={"url": "https://example.com/clip.mp4"})
    assert r.status_code == 200 and r.content == VIDEO
    assert r.headers["content-type"] == "video/mp4" and "content-disposition" not in r.headers
    assert r.headers["x-content-type-options"] == "nosniff"
    assert "sandbox" in r.headers["content-security-policy"]
    assert r.headers["cross-origin-resource-policy"] == "same-origin"
    assert r.headers["accept-ranges"] == "bytes"


def test_seeking_passes_a_single_byte_range_through(client):
    r = client.get("/api/media", params={"url": "https://example.com/clip.mp4"}, headers={"range": "bytes=1000-1099"})
    assert r.status_code == 206 and r.content == VIDEO[1000:1100]
    assert r.headers["content-range"] == "bytes 1000-1099/4096"
    r = client.get("/api/media", params={"url": "https://example.com/clip.mp4"}, headers={"range": "bytes=0-1,5-9"})
    assert r.status_code == 416  # multi-range is refused, not guessed


def test_html_is_never_served_as_media(client):
    r = client.get("/api/media", params={"url": "https://example.com/page.html"})
    assert r.status_code == 415 and b"alert" not in r.content


def test_octet_stream_needs_a_media_extension_or_to_be_a_segment(client):
    assert client.get("/api/media", params={"url": "https://example.com/blob"}).status_code == 415
    assert client.get("/api/media", params={"url": "https://example.com/seg-octet.ts", "kind": "seg"}).status_code == 200


def test_keys_are_tiny(client):
    assert client.get("/api/media", params={"url": "https://example.com/key.bin", "kind": "key"}).content == b"k" * 16
    big = client.get("/api/media", params={"url": "https://example.com/big-key.bin", "kind": "key"})
    assert big.status_code == 413 and b"kkkk" not in big.content


def test_private_addresses_and_robots_are_enforced(client):
    assert client.get("/api/media", params={"url": "http://169.254.169.254/a.mp4"}).status_code == 400
    assert client.get("/api/media", params={"url": "http://127.0.0.1/a.mp4"}).status_code == 400
    assert client.get("/api/media", params={"url": "https://example.com/private/clip.mp4"}).status_code == 403


def test_stream_cap(client):
    from quarri import main

    client.app.state.media_streams = main.MAX_MEDIA_STREAMS
    assert client.get("/api/media", params={"url": "https://example.com/clip.mp4"}).status_code == 429
    client.app.state.media_streams = 0


def test_hls_playlist_is_rewritten_even_when_served_as_octet_stream(client):
    r = client.get("/api/hls", params={"url": "https://example.com/live.m3u8"})
    assert r.status_code == 200 and r.headers["content-type"].startswith("application/vnd.apple.mpegurl")
    assert routes(r.text) == [("media", "seg", "https://example.com/seg.ts")]
    assert r.headers["x-content-type-options"] == "nosniff"


def test_hls_refuses_drm_and_non_playlists_and_private_hosts(client):
    r = client.get("/api/hls", params={"url": "https://example.com/drm.m3u8"})
    assert r.status_code == 422 and "DRM" in r.json()["detail"]
    assert client.get("/api/hls", params={"url": "https://example.com/page.html"}).status_code == 422
    assert client.get("/api/hls", params={"url": "http://10.0.0.5/live.m3u8"}).status_code == 400
    assert client.get("/api/hls", params={"url": "https://example.com/missing.m3u8"}).status_code == 502
