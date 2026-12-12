"""Public web archive lookup. Asks the Internet Archive's Wayback availability API whether it holds a
copy of a page. Quarri then reads that copy from the archive; the original site is never contacted."""

from __future__ import annotations

import json
from urllib.parse import quote, urlsplit

from .fetcher import Fetcher
from .guard import validate_url

AVAILABLE_API = "https://archive.org/wayback/available?url="
ARCHIVE_HOST = "web.archive.org"


async def lookup_snapshot(fetcher: Fetcher, url: str) -> dict | None:
    """Return {snapshot_url, timestamp} for the closest archived copy, or None."""
    target = validate_url(url)  # never look up private or odd addresses
    res = await fetcher.fetch(AVAILABLE_API + quote(target, safe=""), max_bytes=64 * 1024)
    if res.status != 200:
        return None
    try:
        closest = json.loads(res.text)["archived_snapshots"]["closest"]
    except (ValueError, KeyError, TypeError):
        return None
    if not isinstance(closest, dict) or not closest.get("available") or str(closest.get("status")) != "200":
        return None
    parts = urlsplit(str(closest.get("url", "")))
    if parts.hostname != ARCHIVE_HOST:
        return None  # only ever follow links that stay on the archive
    return {
        "snapshot_url": f"https://{ARCHIVE_HOST}{parts.path}" + (f"?{parts.query}" if parts.query else ""),
        "timestamp": str(closest.get("timestamp", "")),
    }
