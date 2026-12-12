"""Pick the cheapest way to get a page's content: use what static HTML already gives, and launch a
browser only when the page clearly builds its content with JavaScript."""

from __future__ import annotations

import re

_SPA_ROOT = re.compile(r'id=["\'](root|app|__next|__nuxt|svelte)["\']', re.IGNORECASE)
_NEEDS_JS = re.compile(r"(enable javascript|requires javascript|javascript is (required|disabled))", re.IGNORECASE)
_SCRIPT_TAG = re.compile(r"<script\b[^>]*>", re.IGNORECASE)
_DATA_SCRIPT = re.compile(r'type=["\']application/(ld\+)?json["\']', re.IGNORECASE)
MIN_TEXT = 200
_CHALLENGE_TITLE = re.compile(
    r"^(client challenge|just a moment\.{0,3}|attention required.*|access denied|"
    r"verifying you are human.*|are you a robot\??|security check|one more step)$",
    re.IGNORECASE,
)
_CHALLENGE_TEXT = re.compile(
    r"(checking your browser|verify(ing)? (that )?you are (a )?human|enable javascript and cookies to continue|"
    r"captcha|ddos protection by|a required part of this site couldn.t load|"
    r"please complete the security check)",
    re.IGNORECASE,
)


def is_challenge(html: str, page: dict) -> str | None:
    """Detect a bot-check / challenge page. Quarri reports these and never tries to pass them."""
    title = (page.get("title") or "").strip()
    if _CHALLENGE_TITLE.match(title):
        return f'bot check page ("{title}")'
    if len(page.get("text", "")) < 600 and (
        _CHALLENGE_TEXT.search(page.get("text", "")) or _CHALLENGE_TEXT.search(html[:6000])
    ):
        return "bot check page"
    return None

CHALLENGE_WARNING = "This site is showing a bot check. Quarri does not bypass these, so the page content was not read."


def needs_browser(html: str, page: dict) -> str | None:
    """Return a reason string if a browser render is likely to add content, else None."""
    if is_challenge(html, page):
        return None  # never run a browser against a bot check
    # The page already ships its data in machine-readable form; static is enough.
    if page.get("embedded_state") or (
        page.get("json_ld") and len(page.get("text", "")) >= MIN_TEXT
    ):
        return None
    text_len = len(page.get("text", ""))
    if text_len >= MIN_TEXT:
        return None
    if _NEEDS_JS.search(html):
        return "page asks for JavaScript"
    if _SPA_ROOT.search(html) and _executable_scripts(html) >= 1:
        return "empty app shell"
    if _executable_scripts(html) >= 1:
        return "little text and the page runs scripts"
    return None


def _executable_scripts(html: str) -> int:
    """Scripts that can build content: not JSON data blocks such as JSON-LD or __NEXT_DATA__."""
    return sum(1 for m in _SCRIPT_TAG.finditer(html) if not _DATA_SCRIPT.search(m.group(0)))
