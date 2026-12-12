"""Finding media on a page, and making open HLS streams playable through Quarri.

Nothing here talks to the network. Every byte is fetched by the guarded Fetcher, so the private-address
block, robots.txt and size caps apply to playlists, segments and keys exactly as they do to pages.
DRM (SAMPLE-AES, FairPlay, Widevine, PlayReady) is refused, never worked around.
"""

from __future__ import annotations

import re
from urllib.parse import quote, urljoin, urlsplit

VIDEO_EXT = {"mp4", "m4v", "webm", "mov", "ogv", "mkv"}
AUDIO_EXT = {"mp3", "m4a", "aac", "ogg", "oga", "opus", "wav", "flac"}
MAX_MEDIA = 60
MAX_FROM_SCRIPTS = 20
EMBED_HOSTS = ("youtube.com", "youtube-nocookie.com", "player.vimeo.com", "dailymotion.com")

_SCRIPT_URL = re.compile(
    r"https?://[^\s\"'<>\\)]+?\.(?:m3u8|mpd|mp4|webm|mp3|m4a)(?:\?[^\s\"'<>\\)]*)?", re.IGNORECASE
)


class Unsupported(Exception):
    """A stream Quarri will not play (DRM, or not a playlist)."""


def _ext(url: str) -> str:
    return urlsplit(url).path.rsplit(".", 1)[-1].lower() if "." in urlsplit(url).path.rsplit("/", 1)[-1] else ""


def kind_of(url: str, mime: str = "") -> str | None:
    """video | audio | hls | dash for a URL (and optional MIME type), or None if it is not media."""
    mime = mime.split(";")[0].strip().lower()
    ext = _ext(url)
    if ext == "m3u8" or mime in ("application/vnd.apple.mpegurl", "application/x-mpegurl", "audio/mpegurl"):
        return "hls"
    if ext == "mpd" or mime == "application/dash+xml":
        return "dash"
    if ext in VIDEO_EXT or mime.startswith("video/"):
        return "video"
    if ext in AUDIO_EXT or mime.startswith("audio/"):
        return "audio"
    return None


def _http(url: str | None) -> bool:
    return bool(url) and urlsplit(url).scheme in ("http", "https")


def find_media(tree, html: str, base: str, links: list[dict], json_ld: list, api_calls: list | None = None) -> list[dict]:
    """Every playable or downloadable media reference on a page, with where it was found."""
    found: dict[str, dict] = {}

    def add(url: str | None, source: str, *, mime: str = "", title: str = "", kind: str | None = None) -> None:
        if not url or len(found) >= MAX_MEDIA:
            return
        absolute = urljoin(base, url.strip()).split("#", 1)[0]
        if not _http(absolute) or absolute in found:
            return
        k = kind or kind_of(absolute, mime)
        if k:
            found[absolute] = {"url": absolute, "kind": k, "mime": mime.split(";")[0].strip(), "title": title[:200], "source": source}

    for node in tree.css("video, audio"):
        label = node.attributes.get("title") or node.attributes.get("aria-label") or ""
        tag_kind = "video" if node.tag == "video" else "audio"
        add(node.attributes.get("src"), f"<{node.tag}>", title=label, kind=kind_of(node.attributes.get("src") or "") or tag_kind)
        for s in node.css("source"):
            src = s.attributes.get("src")
            add(src, f"<{node.tag}><source>", mime=s.attributes.get("type") or "", title=label,
                kind=kind_of(src or "", s.attributes.get("type") or "") or tag_kind)

    for prop in ("og:video", "og:video:url", "og:video:secure_url", "og:audio", "og:audio:url", "twitter:player:stream"):
        for m in tree.css(f'meta[property="{prop}"], meta[name="{prop}"]'):
            add(m.attributes.get("content"), f"meta {prop}")

    def walk(n) -> None:
        if isinstance(n, list):
            for x in n:
                walk(x)
        elif isinstance(n, dict):
            t = n.get("@type")
            types = t if isinstance(t, list) else [t]
            if "VideoObject" in types or "AudioObject" in types:
                name = n.get("name") if isinstance(n.get("name"), str) else ""
                add(n.get("contentUrl") if isinstance(n.get("contentUrl"), str) else None, "schema.org", title=name,
                    kind=kind_of(str(n.get("contentUrl") or "")) or ("audio" if "AudioObject" in types else "video"))
                embed = n.get("embedUrl")
                if isinstance(embed, str):
                    add(embed, "schema.org embed", title=name, kind="embed")
            for v in n.values():
                if isinstance(v, (list, dict)):
                    walk(v)

    walk(json_ld)

    for f in tree.css("iframe[src]"):
        src = f.attributes.get("src") or ""
        host = urlsplit(urljoin(base, src)).hostname or ""
        if any(host == h or host.endswith("." + h) for h in EMBED_HOSTS):
            add(src, "<iframe>", title=f.attributes.get("title") or "", kind="embed")

    for link in links:
        k = kind_of(link["url"])
        if k:
            add(link["url"], "link", title=link.get("text") or "", kind=k)

    for call in api_calls or []:
        k = kind_of(call.get("url", ""), call.get("content_type", ""))
        if k:
            add(call["url"], "seen while loading", mime=call.get("content_type", ""), kind=k)

    scripted = 0
    for m in _SCRIPT_URL.finditer(html.replace("\\/", "/")):
        if scripted >= MAX_FROM_SCRIPTS:
            break
        before = len(found)
        add(m.group(0), "page script")
        scripted += len(found) - before

    return list(found.values())


# ---- HLS ---------------------------------------------------------------------------------------
_URI = re.compile(r'URI="([^"]*)"')
_ATTR = re.compile(r'([A-Z0-9-]+)=("[^"]*"|[^,]*)')


def media_route(url: str, kind: str) -> str:
    return f"/api/media?kind={kind}&url={quote(url, safe='')}"


def hls_route(url: str) -> str:
    return f"/api/hls?url={quote(url, safe='')}"


def _attrs(line: str) -> dict[str, str]:
    return {k: v.strip('"') for k, v in _ATTR.findall(line.split(":", 1)[1] if ":" in line else "")}


def _check_key(line: str) -> bool:
    """True when the key is a plain, openly fetchable AES-128 key (or there is no encryption)."""
    a = _attrs(line)
    method = a.get("METHOD", "NONE").upper()
    if method == "NONE":
        return False
    if method != "AES-128" or a.get("KEYFORMAT", "identity").lower() != "identity":
        raise Unsupported("This stream is DRM-protected, which Quarri does not play.")
    return True


def rewrite_playlist(text: str, base: str) -> str:
    """Rewrite an HLS playlist so every playlist, segment and key is fetched through Quarri."""
    body = text.lstrip("﻿ \t\r\n")
    if not body.startswith("#EXTM3U"):
        raise Unsupported("That URL is not an HLS playlist.")
    out: list[str] = []
    next_is_playlist = False
    for raw in body.splitlines():
        line = raw.strip()
        if not line:
            out.append(raw)
            continue
        if line.startswith("#"):
            tag = line.split(":", 1)[0]
            if tag in ("#EXT-X-KEY", "#EXT-X-SESSION-KEY"):
                _check_key(line)
            if tag == "#EXT-X-STREAM-INF":
                next_is_playlist = True

            def sub(m: re.Match, tag: str = tag) -> str:
                target = urljoin(base, m.group(1))
                if urlsplit(target).scheme not in ("http", "https"):
                    raise Unsupported("The playlist points somewhere Quarri will not fetch.")
                if tag in ("#EXT-X-KEY", "#EXT-X-SESSION-KEY"):
                    return f'URI="{media_route(target, "key")}"'
                if tag in ("#EXT-X-MEDIA", "#EXT-X-I-FRAME-STREAM-INF", "#EXT-X-RENDITION-REPORT"):
                    return f'URI="{hls_route(target)}"'
                return f'URI="{media_route(target, "seg")}"'

            out.append(_URI.sub(sub, line))
            continue
        target = urljoin(base, line)
        if urlsplit(target).scheme not in ("http", "https"):
            raise Unsupported("The playlist points somewhere Quarri will not fetch.")
        if next_is_playlist or _ext(target) == "m3u8":
            out.append(hls_route(target))
        else:
            out.append(media_route(target, "seg"))
        next_is_playlist = False
    return "\n".join(out) + "\n"
