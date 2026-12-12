"""Endpoints explorer: run one public endpoint through the guarded fetcher and understand what
comes back (JSON, feed, sitemap), plus parsers for feeds, sitemaps and OpenAPI documents.

GET by default. POST only when the caller sets allow_post for that one request. No credentials:
Authorization / Cookie style headers are refused, because Quarri only reads public things."""

from __future__ import annotations

import json
import xml.etree.ElementTree as ET
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

from .fetcher import Fetcher

ALLOWED_HEADERS = {"accept", "accept-language", "content-type"}
MAX_BODY = 64 * 1024
MAX_SITEMAP_URLS = 50_000
MAX_ENTRIES = 1000
RESPONSE_BYTES = 5 * 1024 * 1024
METHODS = ("get", "post", "put", "patch", "delete", "head", "options")


class EndpointError(ValueError):
    pass


def check_headers(headers: dict[str, str] | None) -> dict[str, str]:
    out: dict[str, str] = {}
    for name, value in (headers or {}).items():
        if name.lower() not in ALLOWED_HEADERS:
            raise EndpointError(
                f"header {name!r} is not allowed: Quarri only reads public content "
                "(allowed: Accept, Accept-Language, Content-Type)"
            )
        if "\n" in value or "\r" in value or len(value) > 200:
            raise EndpointError(f"bad value for header {name!r}")
        out[name] = value
    return out


def build_url(url: str, params: list[tuple[str, str]] | None) -> str:
    if not params:
        return url
    parts = urlsplit(url)
    query = parse_qsl(parts.query, keep_blank_values=True) + [(k, v) for k, v in params if k]
    return urlunsplit(parts._replace(query=urlencode(query)))


# ---- XML helpers --------------------------------------------------------------------------
def _xml_root(text: str) -> ET.Element | None:
    head = text[:4096].lower()
    if "<!doctype" in head or "<!entity" in text[:20000].lower():
        return None  # no DTDs: avoids entity-expansion tricks
    try:
        return ET.fromstring(text.lstrip("﻿ \t\r\n"))
    except ET.ParseError:
        return None


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1] if isinstance(tag, str) else ""


def _child(el: ET.Element, name: str) -> ET.Element | None:
    for c in el:
        if _local(c.tag) == name:
            return c
    return None


def _text(el: ET.Element | None) -> str:
    return " ".join("".join(el.itertext()).split()) if el is not None else ""


def _children_text(el: ET.Element, name: str) -> str:
    """Text of the first child with this name that has any (RSS channels often start with an empty atom:link)."""
    for c in el:
        if _local(c.tag) == name and _text(c):
            return _text(c)
    return ""


# ---- feeds ------------------------------------------------------------------------------
def parse_feed(text: str) -> dict | None:
    """RSS 2.0 / RSS 1.0 / Atom / JSON Feed into {title, link, entries[]}; None if it is not a feed."""
    stripped = text.lstrip("﻿ \t\r\n")
    if stripped.startswith("{"):
        try:
            data = json.loads(stripped)
        except ValueError:
            return None
        if isinstance(data, dict) and "jsonfeed.org" in str(data.get("version", "")):
            entries = []
            for it in (data.get("items") or [])[:MAX_ENTRIES]:
                if not isinstance(it, dict):
                    continue
                entries.append({
                    "title": str(it.get("title") or ""),
                    "link": str(it.get("url") or ""),
                    "date": str(it.get("date_published") or it.get("date_modified") or ""),
                    "summary": str(it.get("summary") or it.get("content_text") or "")[:1000],
                    "author": str((it.get("author") or {}).get("name", "")) if isinstance(it.get("author"), dict) else "",
                    "enclosures": [
                        {"url": a.get("url", ""), "type": a.get("mime_type", ""), "length": a.get("size_in_bytes")}
                        for a in (it.get("attachments") or []) if isinstance(a, dict) and a.get("url")
                    ],
                })
            return {"format": "jsonfeed", "title": str(data.get("title") or ""),
                    "link": str(data.get("home_page_url") or ""), "entries": entries}
        return None

    root = _xml_root(text)
    if root is None:
        return None
    name = _local(root.tag)
    entries: list[dict] = []
    if name == "feed":  # Atom
        for e in root:
            if _local(e.tag) != "entry":
                continue
            link, encl = "", []
            for l in e:
                if _local(l.tag) != "link":
                    continue
                rel = l.get("rel", "alternate")
                if rel == "alternate" and not link:
                    link = l.get("href", "")
                elif rel == "enclosure" and l.get("href"):
                    encl.append({"url": l.get("href"), "type": l.get("type", ""), "length": l.get("length")})
            author = _child(e, "author")
            entries.append({
                "title": _children_text(e, "title"),
                "link": link,
                "date": _children_text(e, "updated") or _children_text(e, "published"),
                "summary": (_children_text(e, "summary") or _children_text(e, "content"))[:1000],
                "author": _children_text(author, "name") if author is not None else "",
                "enclosures": encl,
            })
            if len(entries) >= MAX_ENTRIES:
                break
        link = ""
        for l in root:
            if _local(l.tag) == "link" and l.get("rel", "alternate") == "alternate":
                link = l.get("href", "")
                break
        return {"format": "atom", "title": _children_text(root, "title"), "link": link, "entries": entries}

    if name in ("rss", "RDF"):
        channel = _child(root, "channel") if name == "rss" else root
        if channel is None:
            return None
        items = [e for e in (channel if name == "rss" else root) if _local(e.tag) == "item"]
        for it in items[:MAX_ENTRIES]:
            encl = []
            for c in it:
                if _local(c.tag) == "enclosure" and c.get("url"):
                    encl.append({"url": c.get("url"), "type": c.get("type", ""), "length": c.get("length")})
            entries.append({
                "title": _children_text(it, "title"),
                "link": _children_text(it, "link"),
                "date": _children_text(it, "pubDate") or _children_text(it, "date"),
                "summary": (_children_text(it, "description"))[:1000],
                "author": _children_text(it, "creator") or _children_text(it, "author"),
                "enclosures": encl,
            })
        return {"format": "rss", "title": _children_text(channel, "title"),
                "link": _children_text(channel, "link"), "entries": entries}
    return None


# ---- sitemaps ---------------------------------------------------------------------------
def parse_sitemap(text: str) -> dict | None:
    root = _xml_root(text)
    if root is None:
        return None
    name = _local(root.tag)
    if name not in ("urlset", "sitemapindex"):
        return None
    items = []
    for e in root:
        loc = _children_text(e, "loc")
        if not loc:
            continue
        items.append({"loc": loc, "lastmod": _children_text(e, "lastmod")})
        if len(items) >= MAX_SITEMAP_URLS:
            break
    return {"type": "index" if name == "sitemapindex" else "urlset", "items": items}


# ---- OpenAPI ----------------------------------------------------------------------------
def parse_openapi(doc: dict, spec_url: str) -> dict:
    """List the operations of an OpenAPI 3 / Swagger 2 document with their parameters."""
    if not isinstance(doc, dict) or not (doc.get("openapi") or doc.get("swagger")):
        raise EndpointError("not an OpenAPI document")
    components = (doc.get("components") or {}).get("parameters") or doc.get("parameters") or {}

    def deref(p):
        if isinstance(p, dict) and "$ref" in p:
            return components.get(str(p["$ref"]).rsplit("/", 1)[-1])
        return p

    base = ""
    servers = doc.get("servers")
    if isinstance(servers, list) and servers and isinstance(servers[0], dict):
        base = str(servers[0].get("url", ""))
    elif doc.get("host"):
        scheme = (doc.get("schemes") or ["https"])[0]
        base = f"{scheme}://{doc['host']}{doc.get('basePath', '')}"
    base = urljoin(spec_url, base) if base else f"{urlsplit(spec_url).scheme}://{urlsplit(spec_url).netloc}"

    ops = []
    for path, item in (doc.get("paths") or {}).items():
        if not isinstance(item, dict):
            continue
        shared = [deref(p) for p in item.get("parameters") or []]
        for method in METHODS:
            op = item.get(method)
            if not isinstance(op, dict):
                continue
            params = []
            for p in shared + [deref(p) for p in op.get("parameters") or []]:
                if not isinstance(p, dict) or p.get("in") not in ("query", "path"):
                    continue
                schema = p.get("schema") if isinstance(p.get("schema"), dict) else p
                params.append({
                    "name": str(p.get("name", "")), "in": p["in"], "required": bool(p.get("required")),
                    "type": str(schema.get("type", "")),
                    "default": schema.get("default"), "enum": schema.get("enum"),
                    "description": str(p.get("description", ""))[:200],
                })
            ops.append({
                "method": method.upper(), "path": str(path), "base": base,
                "summary": str(op.get("summary") or op.get("operationId") or "")[:200],
                "params": params,
                "has_body": "requestBody" in op or any(
                    isinstance(p, dict) and p.get("in") == "body" for p in op.get("parameters") or []),
            })
    return {"title": str((doc.get("info") or {}).get("title", "")), "base": base, "operations": ops[:2000]}


# ---- running ----------------------------------------------------------------------------
def classify(content_type: str, text: str) -> tuple[str, object]:
    """Return (kind, data): json | feed | sitemap | text."""
    feed = parse_feed(text)
    if feed:
        return "feed", feed
    sm = parse_sitemap(text)
    if sm:
        return "sitemap", sm
    stripped = text.lstrip()
    if "json" in content_type or stripped[:1] in "{[":
        try:
            return "json", json.loads(text)
        except ValueError:
            pass
    return "text", text[:200_000]


async def run_endpoint(
    fetcher: Fetcher,
    *,
    url: str,
    method: str = "GET",
    params: list[tuple[str, str]] | None = None,
    headers: dict[str, str] | None = None,
    body: str | None = None,
    allow_post: bool = False,
) -> dict:
    method = method.upper()
    if method == "POST" and not allow_post:
        raise EndpointError("POST is off for this endpoint. Enable it explicitly to send one.")
    if method not in ("GET", "POST"):
        raise EndpointError("only GET and POST are supported")
    if body is not None and len(body.encode()) > MAX_BODY:
        raise EndpointError("request body is too large")
    if body and method == "GET":
        raise EndpointError("a GET request cannot have a body")
    hdrs = check_headers(headers)
    target = build_url(url, params)
    if method == "GET":
        res = await fetcher.fetch(target, max_bytes=RESPONSE_BYTES, headers=hdrs or None)
    else:
        res = await fetcher.fetch_subresource(
            "POST", target, headers=hdrs or None, body=(body or "").encode(), max_bytes=RESPONSE_BYTES
        )
    kind, data = classify(res.content_type, res.text)
    return {
        "request_url": target, "method": method, "status": res.status,
        "content_type": res.content_type, "bytes": len(res.body), "truncated": res.truncated,
        "elapsed_ms": res.elapsed_ms, "redirects": res.redirects, "kind": kind, "data": data,
    }
