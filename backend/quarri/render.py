"""On-demand headless browser rendering (Playwright, optional dependency).

Safety design: the browser never touches the network. Every request it makes is intercepted and
served by our guarded Fetcher (SSRF protection, robots.txt, throttling). Anything we do not
intercept cannot resolve names (`MAP * ~NOTFOUND`), WebSockets are closed, service workers and
downloads are off. So a hostile page cannot use Chromium to reach private addresses.

Chromium is launched when first needed and closed after a period of inactivity.
"""

from __future__ import annotations

import asyncio
import os
from contextlib import asynccontextmanager
from dataclasses import dataclass, field

from . import USER_AGENT
from .fetcher import Fetcher, FetchError, RobotsDisallowed
from .guard import BlockedTarget, validate_url

BLOCKED_RESOURCES = {"image", "media", "font"}
MAX_API_CALLS = 25
HOP_BY_HOP = {"content-encoding", "content-length", "transfer-encoding", "connection", "keep-alive"}


class BrowserUnavailable(Exception):
    """Playwright or its Chromium build is not installed."""


@dataclass
class RenderResult:
    html: str
    final_url: str
    api_calls: list[dict] = field(default_factory=list)
    media_seen: list[dict] = field(default_factory=list)  # media/stream URLs the page asked for (never loaded)


class Browser:
    def __init__(
        self,
        fetcher: Fetcher,
        *,
        max_pages: int = 2,
        idle_seconds: float = 60.0,
        no_sandbox: bool | None = None,
    ) -> None:
        self.fetcher = fetcher
        self.idle_seconds = idle_seconds
        self.no_sandbox = (
            os.environ.get("QUARRI_CHROMIUM_NO_SANDBOX") == "1" if no_sandbox is None else no_sandbox
        )
        self._sem = asyncio.Semaphore(max_pages)
        self._lock = asyncio.Lock()
        self._pw = None
        self._browser = None
        self._active = 0
        self._idle_task: asyncio.Task | None = None

    @property
    def running(self) -> bool:
        return self._browser is not None

    async def _ensure(self):
        async with self._lock:
            if self._browser is not None:
                return self._browser
            try:
                from playwright.async_api import async_playwright
            except ImportError as exc:  # pragma: no cover
                raise BrowserUnavailable("playwright is not installed") from exc
            self._pw = await async_playwright().start()
            args = [
                "--host-resolver-rules=MAP * ~NOTFOUND",
                "--disable-dev-shm-usage",
                "--force-webrtc-ip-handling-policy=disable_non_proxied_udp",
                "--disable-background-networking",
            ]
            if self.no_sandbox:
                args.append("--no-sandbox")
            try:
                self._browser = await self._pw.chromium.launch(headless=True, args=args)
            except Exception as exc:
                await self._pw.stop()
                self._pw = None
                raise BrowserUnavailable(f"could not launch Chromium: {exc}") from exc
            return self._browser

    async def aclose(self) -> None:
        if self._idle_task:
            self._idle_task.cancel()
            self._idle_task = None
        async with self._lock:
            if self._browser:
                await self._browser.close()
                self._browser = None
            if self._pw:
                await self._pw.stop()
                self._pw = None

    async def _idle_close(self) -> None:
        try:
            await asyncio.sleep(self.idle_seconds)
        except asyncio.CancelledError:
            return
        if self._active == 0:
            await self.aclose()

    @asynccontextmanager
    async def _slot(self):
        async with self._sem:
            self._active += 1
            if self._idle_task:
                self._idle_task.cancel()
                self._idle_task = None
            try:
                yield await self._ensure()
            finally:
                self._active -= 1
                if self._active == 0:
                    self._idle_task = asyncio.create_task(self._idle_close())

    async def render(self, url: str, *, timeout: float = 25.0) -> RenderResult:
        url = validate_url(url)
        api_calls: list[dict] = []
        media_seen: list[dict] = []
        async with self._slot() as browser:
            context = await browser.new_context(
                user_agent=USER_AGENT,
                service_workers="block",
                accept_downloads=False,
                java_script_enabled=True,
                viewport={"width": 1280, "height": 900},
            )
            try:
                await context.route("**/*", lambda route: self._serve(route, api_calls, media_seen))
                await context.route_web_socket("**/*", lambda ws: ws.close())
                page = await context.new_page()
                try:
                    await page.goto(url, wait_until="networkidle", timeout=timeout * 1000)
                except Exception as exc:
                    # A timeout while the page keeps polling is fine: use what rendered so far.
                    if "Timeout" not in exc.__class__.__name__:
                        raise FetchError(f"render failed: {exc.__class__.__name__}") from exc
                html = await page.content()
                return RenderResult(html=html, final_url=page.url, api_calls=api_calls, media_seen=media_seen)
            finally:
                await context.close()

    async def _serve(self, route, api_calls: list[dict], media_seen: list[dict]) -> None:
        request = route.request
        if request.resource_type == "media" and len(media_seen) < MAX_API_CALLS:
            media_seen.append({"url": request.url, "content_type": ""})
        if request.resource_type in BLOCKED_RESOURCES:
            return await route.abort("blockedbyclient")
        try:
            res = await self.fetcher.fetch_subresource(
                request.method,
                request.url,
                headers={
                    k: v for k, v in request.headers.items() if k.lower() not in {"host", "cookie"}
                },
                body=request.post_data_buffer,
            )
        except (BlockedTarget, RobotsDisallowed, FetchError):
            return await route.abort("blockedbyclient")
        if request.resource_type in ("xhr", "fetch") and len(media_seen) < MAX_API_CALLS:
            from .media import kind_of

            if kind_of(request.url, res.content_type) in ("hls", "dash"):
                media_seen.append({"url": request.url, "content_type": res.content_type})
        if (
            request.resource_type in ("xhr", "fetch")
            and "json" in res.content_type
            and len(api_calls) < MAX_API_CALLS
        ):
            api_calls.append(
                {
                    "url": request.url,
                    "method": request.method,
                    "status": res.status,
                    "content_type": res.content_type,
                    "bytes": len(res.body),
                    "sample": res.text[:500],
                }
            )
        headers = {k: v for k, v in res.headers.items() if k not in HOP_BY_HOP}
        await route.fulfill(status=res.status, headers=headers, body=res.body)
