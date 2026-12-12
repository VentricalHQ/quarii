"""Polite, guarded HTTP fetching: robots.txt, per-host throttling, size caps, safe redirects."""

from __future__ import annotations

import asyncio
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from urllib.parse import urljoin, urlsplit
from urllib.robotparser import RobotFileParser

import httpx

from . import USER_AGENT
from .guard import BlockedTarget, GuardedTransport, validate_url

MAX_REDIRECTS = 5
DEFAULT_MAX_BYTES = 5 * 1024 * 1024
KEPT_HEADERS = ("content-type", "content-length", "last-modified", "etag", "server", "link")


class FetchError(Exception):
    """Network-level or protocol failure."""


class RobotsDisallowed(Exception):
    """robots.txt forbids fetching this URL for our user agent."""


@dataclass
class FetchResult:
    url: str
    final_url: str
    status: int
    content_type: str
    headers: dict[str, str]
    body: bytes
    truncated: bool
    redirects: list[str] = field(default_factory=list)
    elapsed_ms: int = 0

    @property
    def text(self) -> str:
        charset = None
        if "charset=" in self.content_type:
            charset = self.content_type.split("charset=", 1)[1].split(";")[0].strip().strip('"')
        for enc in (charset, "utf-8", "latin-1"):
            if not enc:
                continue
            try:
                return self.body.decode(enc)
            except (UnicodeDecodeError, LookupError):
                continue
        return self.body.decode("utf-8", errors="replace")


class HostThrottle:
    """Enforces a minimum interval between requests to the same host."""

    def __init__(self, min_interval: float = 1.0) -> None:
        self.min_interval = min_interval
        self._locks: dict[str, asyncio.Lock] = {}
        self._last: dict[str, float] = {}

    async def wait(self, host: str, min_interval: float | None = None) -> None:
        interval = self.min_interval if min_interval is None else min_interval
        lock = self._locks.setdefault(host, asyncio.Lock())
        async with lock:
            delay = self._last.get(host, 0.0) + interval - time.monotonic()
            if delay > 0:
                await asyncio.sleep(delay)
            self._last[host] = time.monotonic()


class Fetcher:
    def __init__(
        self,
        client: httpx.AsyncClient | None = None,
        *,
        min_interval: float = 1.0,
        timeout: float = 20.0,
    ) -> None:
        self._owns_client = client is None
        self.client = client or httpx.AsyncClient(
            transport=GuardedTransport(),
            follow_redirects=False,
            timeout=timeout,
            trust_env=False,
            headers={
                "User-Agent": USER_AGENT,
                "Accept": "text/html,application/xhtml+xml,application/xml,application/json;q=0.9,*/*;q=0.5",
                "Accept-Language": "en",
            },
        )
        self.throttle = HostThrottle(min_interval)
        self._robots: dict[str, tuple[float, RobotFileParser | None]] = {}

    async def aclose(self) -> None:
        if self._owns_client:
            await self.client.aclose()

    # ---- robots.txt -------------------------------------------------------------------------
    async def robots_allows(self, url: str) -> bool:
        parts = urlsplit(url)
        origin = f"{parts.scheme}://{parts.netloc}"
        cached = self._robots.get(origin)
        if cached and time.monotonic() - cached[0] < 3600:
            parser = cached[1]
        else:
            parser = await self._load_robots(origin)
            self._robots[origin] = (time.monotonic(), parser)
        return True if parser is None else parser.can_fetch(USER_AGENT, url)

    async def _load_robots(self, origin: str) -> RobotFileParser | None:
        """None means 'no restrictions' (robots.txt absent). Unreachable means disallow all.
        Redirects are followed (RFC 9309), at most MAX_REDIRECTS hops, each one validated."""
        target = f"{origin}/robots.txt"
        res = None
        try:
            for _ in range(MAX_REDIRECTS + 1):
                res = await self._get_once(target, max_bytes=512 * 1024)
                location = res.headers.get("location")
                if res.status in (301, 302, 303, 307, 308) and location:
                    target = validate_url(urljoin(target, location))
                    res = None
                    continue
                break
        except (FetchError, BlockedTarget):
            return _deny_all()
        if res is None:
            return _deny_all()  # too many redirects
        if 200 <= res.status < 300:
            parser = RobotFileParser()
            parser.parse(res.text.splitlines())
            return parser
        if 400 <= res.status < 500:
            return None
        return _deny_all()

    # ---- fetching ---------------------------------------------------------------------------
    async def fetch(
        self,
        url: str,
        *,
        max_bytes: int = DEFAULT_MAX_BYTES,
        respect_robots: bool = True,
        min_interval: float | None = None,
        headers: dict[str, str] | None = None,
    ) -> FetchResult:
        started = time.monotonic()
        current = validate_url(url)
        redirects: list[str] = []
        for _ in range(MAX_REDIRECTS + 1):
            if respect_robots and not await self.robots_allows(current):
                raise RobotsDisallowed(f"robots.txt disallows {current}")
            await self.throttle.wait(urlsplit(current).hostname or "", min_interval)
            res = await self._get_once(current, max_bytes=max_bytes, headers=headers)
            location = res.headers.get("location")
            if res.status in (301, 302, 303, 307, 308) and location:
                current = validate_url(urljoin(current, location))
                redirects.append(current)
                continue
            res.url = url
            res.redirects = redirects
            res.elapsed_ms = int((time.monotonic() - started) * 1000)
            return res
        raise FetchError("too many redirects")

    @asynccontextmanager
    async def stream(
        self,
        url: str,
        *,
        respect_robots: bool = True,
        headers: dict[str, str] | None = None,
        min_interval: float | None = None,
    ):
        """Open the final response of a guarded request as a stream (redirects followed hop by hop,
        each hop validated). The caller reads `resp.aiter_bytes()` and enforces its own size cap."""
        current = validate_url(url)
        for _ in range(MAX_REDIRECTS + 1):
            if respect_robots and not await self.robots_allows(current):
                raise RobotsDisallowed(f"robots.txt disallows {current}")
            await self.throttle.wait(urlsplit(current).hostname or "", min_interval)
            try:
                resp = await self.client.send(
                    self.client.build_request("GET", current, headers=headers), stream=True
                )
            except httpx.TimeoutException as exc:
                raise FetchError("request timed out") from exc
            except httpx.HTTPError as exc:
                raise FetchError(f"request failed: {exc.__class__.__name__}") from exc
            location = resp.headers.get("location")
            if resp.status_code in (301, 302, 303, 307, 308) and location:
                await resp.aclose()
                current = validate_url(urljoin(current, location))
                continue
            try:
                yield resp
            finally:
                await resp.aclose()
            return
        raise FetchError("too many redirects")

    async def fetch_subresource(
        self,
        method: str,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        body: bytes | None = None,
        max_bytes: int = DEFAULT_MAX_BYTES,
    ) -> FetchResult:
        """One guarded request that does not follow redirects. It serves a headless browser, so the
        browser itself never touches the network. robots.txt and throttling still apply."""
        url = validate_url(url)
        if not await self.robots_allows(url):
            raise RobotsDisallowed(f"robots.txt disallows {url}")
        await self.throttle.wait(urlsplit(url).hostname or "", 0.1)
        return await self._get_once(
            url, max_bytes=max_bytes, method=method, headers=headers, content=body
        )

    async def _get_once(
        self,
        url: str,
        *,
        max_bytes: int,
        method: str = "GET",
        headers: dict[str, str] | None = None,
        content: bytes | None = None,
    ) -> FetchResult:
        validate_url(url)
        try:
            async with self.client.stream(method, url, headers=headers, content=content) as resp:
                chunks: list[bytes] = []
                size = 0
                truncated = False
                async for chunk in resp.aiter_bytes():
                    size += len(chunk)
                    if size > max_bytes:
                        keep = max_bytes - (size - len(chunk))
                        if keep > 0:
                            chunks.append(chunk[:keep])
                        truncated = True
                        break
                    chunks.append(chunk)
                resp_headers = {k.lower(): v for k, v in resp.headers.items()}
                return FetchResult(
                    url=url,
                    final_url=str(resp.url),
                    status=resp.status_code,
                    content_type=resp_headers.get("content-type", ""),
                    headers={
                        k: v for k, v in resp_headers.items() if k in KEPT_HEADERS or k == "location"
                    },
                    body=b"".join(chunks),
                    truncated=truncated,
                )
        except httpx.TimeoutException as exc:
            raise FetchError("request timed out") from exc
        except httpx.HTTPError as exc:
            raise FetchError(f"request failed: {exc.__class__.__name__}") from exc


def _deny_all() -> RobotFileParser:
    parser = RobotFileParser()
    parser.parse(["User-agent: *", "Disallow: /"])
    return parser
