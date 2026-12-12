"""Fetch one page through the guarded fetcher and read it. Shared by /api/fetch and research runs."""

from __future__ import annotations

from selectolax.lexbor import LexborHTMLParser as HTMLParser

from .extract import extract
from .fetcher import Fetcher
from .media import find_media
from .render import Browser, BrowserUnavailable
from .strategy import CHALLENGE_WARNING, is_challenge, needs_browser


async def fetch_page(fetcher: Fetcher, browser: Browser | None, url: str, render: str = "auto") -> dict:
    """Fetch and extract one page. Raises BlockedTarget, RobotsDisallowed or FetchError.
    A page that is a bot check is reported (`challenge`) and never retried or bypassed."""
    res = await fetcher.fetch(url)
    out = {
        "url": res.url,
        "final_url": res.final_url,
        "status": res.status,
        "content_type": res.content_type,
        "truncated": res.truncated,
        "redirects": res.redirects,
        "elapsed_ms": res.elapsed_ms,
        "bytes": len(res.body),
        "method": "static",
    }
    if "html" in res.content_type or "xml" in res.content_type:
        html, page = res.text, extract(res.text, res.final_url)
        challenge = is_challenge(html, page)
        if challenge:
            out["challenge"] = challenge
            out["warning"] = CHALLENGE_WARNING
        reason = (
            None
            if challenge
            else "forced"
            if render == "always"
            else (needs_browser(html, page) if render == "auto" else None)
        )
        if reason and browser is not None:
            try:
                rendered = await browser.render(res.final_url)
                page = extract(rendered.html, rendered.final_url)
                out["method"], out["render_reason"] = "browser", reason
                out["api_calls"] = rendered.api_calls
                page["media"] = find_media(HTMLParser(rendered.html), rendered.html, rendered.final_url,
                                           page["links"], page["json_ld"], rendered.media_seen)
            except BrowserUnavailable as exc:
                out["warning"] = f"browser render skipped: {exc}"
        out["page"] = page
    elif res.content_type.startswith("text/") or "json" in res.content_type:
        out["text"] = res.text
    return out
