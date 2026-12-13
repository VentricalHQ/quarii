from __future__ import annotations

import asyncio
import json
import re
from contextlib import AsyncExitStack, asynccontextmanager
from pathlib import Path
from typing import Literal
from urllib.parse import quote, urlsplit

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from selectolax.lexbor import LexborHTMLParser as HTMLParser

from . import __version__
from .archive import lookup_snapshot
from .crawler import CrawlSpec
from .discover import discover
from .endpoints import EndpointError, parse_openapi, run_endpoint
from .extract import extract
from .fetcher import Fetcher, FetchError, RobotsDisallowed
from .guard import BlockedTarget, validate_url
from .jobs import JobManager, QueueFull
from .llm import (
    ClaudeCliBackend,
    LLMUnavailable,
    OllamaBackend,
    SourceText,
    analyze,
    default_backend_name,
)
from .media import Unsupported, find_media, kind_of, rewrite_playlist
from .pagefetch import fetch_page
from .recipes import MAX_PAGES as RECIPE_MAX_PAGES
from .recipes import Recipe, get_html, heal_recipe, run_recipe, suggest_recipe
from .render import Browser, BrowserUnavailable
from .research import (
    MAX_DOMAINS,
    MAX_SOURCES,
    Provider,
    SearxngProvider,
    SiteSearchProvider,
    WikipediaProvider,
    run_research,
    searxng_url_from_env,
)
from .search import find_search_endpoints, run_search
from .strategy import is_challenge

WEB_DIR = Path(__file__).resolve().parents[2] / "web"
DIST_DIR = WEB_DIR / "dist"
MAX_DOWNLOAD_BYTES = 300 * 1024 * 1024
MAX_DOWNLOADS = 3
MAX_MEDIA_STREAMS = 8  # open media responses at once (segments are short; files and radio streams are long)
MAX_MEDIA_BYTES = 300 * 1024 * 1024  # per response
MAX_PLAYLIST_BYTES = 2 * 1024 * 1024
MAX_KEY_BYTES = 4096
MEDIA_INTERVAL = 0.1  # players fetch in bursts; this is a per-host gap, not the 2 s crawl delay
_RANGE = re.compile(r"^bytes=\d*-\d*$")
SAFE_MEDIA_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "Content-Security-Policy": "sandbox; default-src 'none'",
    "Cross-Origin-Resource-Policy": "same-origin",
    "Cache-Control": "no-store",
}


@asynccontextmanager
async def lifespan(app: FastAPI):
    fetcher = Fetcher()
    browser = Browser(fetcher)  # Chromium is launched lazily and closed when idle
    app.state.fetcher = fetcher
    app.state.browser = browser
    app.state.jobs = JobManager(fetcher, browser)
    app.state.llm = OllamaBackend()  # address and model come from the environment only
    app.state.llm_default = default_backend_name()  # QUARRI_LLM_BACKEND; requests may only pick from BACKENDS
    app.state.searxng = searxng_url_from_env()
    app.state.downloads = 0
    app.state.media_streams = 0
    yield
    await browser.aclose()
    await fetcher.aclose()
    await app.state.llm.aclose()


app = FastAPI(title="Quarri", version=__version__, lifespan=lifespan)


class UrlRequest(BaseModel):
    url: str = Field(min_length=4, max_length=2048)
    render: Literal["auto", "never", "always"] = "auto"


class DiscoverRequest(BaseModel):
    url: str = Field(min_length=4, max_length=2048)
    observe: bool = False  # also load the page in a browser and record the JSON calls it makes


class SearchDetectRequest(BaseModel):
    url: str = Field(min_length=4, max_length=2048)


class SearchRequest(BaseModel):
    template: str = Field(min_length=8, max_length=2048)  # must contain {query}
    query: str = Field(min_length=1, max_length=200)
    max_pages: int = Field(2, ge=1, le=5)
    max_results: int = Field(50, ge=1, le=200)
    render: Literal["auto", "never", "always"] = "auto"
    delay: float = Field(2.0, ge=0.5, le=30)


class CrawlRequest(BaseModel):
    seeds: list[str] = Field(min_length=1, max_length=100)
    scope: Literal["host", "domain", "prefix"] = "host"
    max_pages: int = Field(100, ge=1, le=5000)
    max_depth: int = Field(2, ge=0, le=10)
    max_seconds: int = Field(600, ge=5, le=3600)
    concurrency: int = Field(3, ge=1, le=8)
    use_sitemap: bool = False
    render: Literal["auto", "never", "always"] = "auto"
    include: list[str] = Field(default_factory=list, max_length=20)
    exclude: list[str] = Field(default_factory=list, max_length=20)
    delay: float = Field(1.0, ge=0.2, le=30)


class ResearchRequest(BaseModel):
    topic: str = Field(min_length=2, max_length=200)
    providers: list[Literal["wikipedia", "searxng", "site"]] = Field(default_factory=lambda: ["wikipedia"], max_length=3)
    domains: list[str] = Field(default_factory=list, max_length=MAX_DOMAINS)  # for the "site" provider
    max_sources: int = Field(8, ge=1, le=MAX_SOURCES)
    fetch: bool = True


class AnalyzeSource(BaseModel):
    id: str = Field(pattern=r"^S\d{1,3}$")
    title: str = Field("", max_length=500)
    url: str = Field("", max_length=2048)
    text: str = Field(max_length=500_000)


class AnalyzeRequest(BaseModel):
    instruction: str = Field(min_length=3, max_length=2000)
    sources: list[AnalyzeSource] = Field(min_length=1, max_length=MAX_SOURCES)
    backend: Literal["ollama", "claude-cli"] | None = None
    model: str | None = Field(None, max_length=60)  # alias, validated against the chosen backend's allowlist


class ExtractRequest(BaseModel):
    html: str = Field(min_length=1, max_length=5 * 1024 * 1024)
    url: str | None = Field(None, max_length=2048)  # where the page came from; used to resolve links


class EndpointRunRequest(BaseModel):
    url: str = Field(min_length=4, max_length=2048)
    method: Literal["GET", "POST"] = "GET"
    params: list[tuple[str, str]] = Field(default_factory=list, max_length=50)
    headers: dict[str, str] = Field(default_factory=dict)
    body: str | None = Field(None, max_length=70_000)
    allow_post: bool = False  # must be true for a POST to be sent


class RecipeSuggestRequest(BaseModel):
    url: str = Field(min_length=4, max_length=2048)
    item: str | None = Field(None, max_length=300)  # pin the item container to one of the candidates


class RecipeRunRequest(BaseModel):
    recipe: Recipe
    url: str | None = Field(None, max_length=2048)  # overrides the recipe's start URL
    max_pages: int | None = Field(None, ge=1, le=RECIPE_MAX_PAGES)
    preview: bool = False  # one page, may reuse a page fetched in the last two minutes


class RecipeHealRequest(BaseModel):
    recipe: Recipe
    url: str | None = Field(None, max_length=2048)


def _handle(exc: Exception) -> HTTPException:
    if isinstance(exc, BlockedTarget):
        return HTTPException(400, f"blocked: {exc}")
    if isinstance(exc, RobotsDisallowed):
        return HTTPException(403, str(exc))
    if isinstance(exc, FetchError):
        return HTTPException(502, str(exc))
    raise exc


@app.get("/healthz")
async def healthz() -> dict:
    return {"ok": True, "version": __version__, "browser_running": app.state.browser.running}


@app.post("/api/fetch")
async def api_fetch(req: UrlRequest) -> dict:
    try:
        return await fetch_page(app.state.fetcher, app.state.browser, req.url, req.render)
    except (BlockedTarget, RobotsDisallowed, FetchError) as exc:
        raise _handle(exc) from exc


@app.post("/api/discover")
async def api_discover(req: DiscoverRequest) -> dict:
    fetcher: Fetcher = app.state.fetcher
    try:
        findings = await discover(fetcher, req.url)
        if req.observe:
            try:
                rendered = await app.state.browser.render(validate_url(req.url))
                for call in rendered.api_calls:
                    findings.append(
                        {
                            "kind": "internal_endpoint",
                            "url": call["url"],
                            "label": f"{call['method']} {call['status']} JSON ({call['bytes']} bytes)",
                            "note": "Called by the page itself. Undocumented: check the site's terms before relying on it.",
                        }
                    )
            except BrowserUnavailable as exc:
                findings.append(
                    {"kind": "warning", "url": None, "label": "Browser unavailable", "note": str(exc)}
                )
    except (BlockedTarget, RobotsDisallowed, FetchError) as exc:
        raise _handle(exc) from exc
    return {"url": req.url, "findings": findings}


# ---- research ----------------------------------------------------------------------------------
@app.post("/api/research")
async def api_research(req: ResearchRequest) -> dict:
    """Find sources for a topic (Wikipedia, optional SearXNG, listed sites), fetch them politely,
    and return each with where it was found. Providers are chosen by name only; every address
    is fixed by the server or the operator's environment."""
    providers: list[Provider] = []
    warnings: list[str] = []
    for name in dict.fromkeys(req.providers):
        if name == "wikipedia":
            providers.append(WikipediaProvider(app.state.fetcher))
        elif name == "searxng":
            if app.state.searxng:
                providers.append(SearxngProvider(app.state.searxng))
            else:
                warnings.append("searxng: not configured (the operator sets QUARRI_SEARXNG_URL)")
        elif name == "site":
            if req.domains:
                providers.append(SiteSearchProvider(app.state.fetcher, app.state.browser, req.domains))
            else:
                warnings.append("site: no domains were listed")
    if not providers:
        raise HTTPException(400, "no usable source provider: " + "; ".join(warnings))
    out = await run_research(app.state.fetcher, app.state.browser, req.topic, providers=providers,
                             max_sources=req.max_sources, fetch=req.fetch)
    out["warnings"] = warnings + out["warnings"]
    return out


@app.get("/api/research/providers")
async def api_research_providers() -> dict:
    return {"wikipedia": True, "site": True, "searxng": bool(app.state.searxng), "max_sources": MAX_SOURCES, "max_domains": MAX_DOMAINS}


@app.get("/api/llm/status")
async def api_llm_status() -> dict:
    """Both backends. Top-level fields stay the Ollama status for older clients. Nothing here spends tokens."""
    ollama = await app.state.llm.status()
    claude = await ClaudeCliBackend().status()
    default = getattr(app.state, "llm_default", "ollama")
    return {**ollama, "default": default, "backends": {"ollama": ollama, "claude-cli": claude}}


def _pick_backend(req: AnalyzeRequest):
    name = req.backend or getattr(app.state, "llm_default", "ollama")
    if name == "claude-cli":
        try:
            return ClaudeCliBackend(req.model)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
    backend = app.state.llm
    if req.model and req.model != backend.model:
        raise HTTPException(422, f"Unsupported Ollama model {req.model[:40]!r}. The server is set to {backend.model}.")
    return backend


@app.post("/api/llm/analyze")
async def api_llm_analyze(req: AnalyzeRequest) -> dict:
    backend = _pick_backend(req)
    sources = [SourceText(s.id, s.title, s.url, s.text) for s in req.sources]
    try:
        return await analyze(backend, req.instruction, sources)
    except LLMUnavailable as exc:
        raise HTTPException(503, str(exc)) from exc


# ---- pages the user brought themselves ---------------------------------------------------------
@app.post("/api/extract")
async def api_extract(req: ExtractRequest) -> dict:
    """Read HTML the user saved from their own browser (for example a page behind a bot check).
    Nothing is fetched: the markup is only parsed."""
    base = req.url or "about:blank"
    if req.url:
        try:
            base = validate_url(req.url)
        except BlockedTarget as exc:
            raise HTTPException(400, f"blocked: {exc}") from exc
    page = extract(req.html, base)
    page["media"] = find_media(HTMLParser(req.html), req.html, base, page["links"], page["json_ld"], [])
    size = len(req.html.encode())
    challenge = is_challenge(req.html, page)
    return {
        "url": base, "final_url": base, "status": 200, "content_type": "text/html", "truncated": False,
        "redirects": [], "elapsed_ms": 0, "bytes": size, "method": "imported",
        "warning": (
            "That file is itself a bot check page, not the real content. Open the site in your browser, "
            "let it load fully, then save the page again."
            if challenge else "Imported from a file you provided. Quarri did not fetch this page."
        ),
        "page": page,
    }


@app.post("/api/archive/lookup")
async def api_archive_lookup(req: UrlRequest) -> dict:
    try:
        snap = await lookup_snapshot(app.state.fetcher, req.url)
    except (BlockedTarget, RobotsDisallowed, FetchError) as exc:
        raise _handle(exc) from exc
    if not snap:
        raise HTTPException(404, "The Internet Archive has no copy of that page.")
    return snap


# ---- endpoints explorer ----------------------------------------------------------------------
@app.post("/api/endpoint/run")
async def api_endpoint_run(req: EndpointRunRequest) -> dict:
    try:
        return await run_endpoint(
            app.state.fetcher, url=req.url, method=req.method, params=req.params,
            headers=req.headers, body=req.body, allow_post=req.allow_post,
        )
    except EndpointError as exc:
        raise HTTPException(400, str(exc)) from exc
    except (BlockedTarget, RobotsDisallowed, FetchError) as exc:
        raise _handle(exc) from exc


@app.post("/api/endpoint/openapi")
async def api_endpoint_openapi(req: UrlRequest) -> dict:
    """Fetch an OpenAPI/Swagger JSON document and list its operations."""
    try:
        res = await app.state.fetcher.fetch(req.url)
        try:
            doc = json.loads(res.text)
        except ValueError as exc:
            raise EndpointError("only JSON OpenAPI documents are supported (not YAML)") from exc
        return parse_openapi(doc, res.final_url)
    except EndpointError as exc:
        raise HTTPException(400, str(exc)) from exc
    except (BlockedTarget, RobotsDisallowed, FetchError) as exc:
        raise _handle(exc) from exc


# ---- site search -----------------------------------------------------------------------------
@app.post("/api/search/detect")
async def api_search_detect(req: SearchDetectRequest) -> dict:
    """Find the site's own search (OpenSearch, schema.org SearchAction, GET search forms)."""
    try:
        res = await app.state.fetcher.fetch(req.url)
        html = res.text if "html" in res.content_type.lower() else ""
        endpoints = await find_search_endpoints(app.state.fetcher, res.final_url, html)
    except (BlockedTarget, RobotsDisallowed, FetchError) as exc:
        raise _handle(exc) from exc
    return {"url": req.url, "endpoints": endpoints}


@app.post("/api/search")
async def api_search(req: SearchRequest) -> dict:
    """Run a query through a site's search template and return only the result links."""
    try:
        return await run_search(
            app.state.fetcher,
            app.state.browser,
            req.template,
            req.query,
            max_pages=req.max_pages,
            max_results=req.max_results,
            render=req.render,
            delay=req.delay,
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except (BlockedTarget, RobotsDisallowed, FetchError) as exc:
        raise _handle(exc) from exc


# ---- recipes ---------------------------------------------------------------------------------
@app.post("/api/recipes/suggest")
async def api_recipes_suggest(req: RecipeSuggestRequest) -> dict:
    """Propose a recipe (item container and fields) for a page, with a preview of the rows."""
    try:
        html, final, _ = await get_html(app.state.fetcher, req.url)
        out = await asyncio.to_thread(suggest_recipe, html, final, req.item)
        recipe = Recipe.model_validate(out["recipe"])
        out["preview"] = await run_recipe(app.state.fetcher, recipe, final, preview=True)
        return out
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    except (BlockedTarget, RobotsDisallowed, FetchError) as exc:
        raise _handle(exc) from exc


@app.post("/api/recipes/run")
async def api_recipes_run(req: RecipeRunRequest) -> dict:
    """Apply a recipe to a URL (following its pagination up to the limit) and report field health."""
    try:
        return await run_recipe(app.state.fetcher, req.recipe, req.url, req.max_pages, req.preview)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except (BlockedTarget, RobotsDisallowed, FetchError) as exc:
        raise _handle(exc) from exc


@app.post("/api/recipes/heal")
async def api_recipes_heal(req: RecipeHealRequest) -> dict:
    """Search the page as it is now for replacement selectors. Returns a proposal; nothing is saved."""
    url = (req.url or req.recipe.url or "").replace("{page}", "1")
    if not url:
        raise HTTPException(400, "this recipe has no start URL")
    try:
        html, final, _ = await get_html(app.state.fetcher, url)
        return await asyncio.to_thread(heal_recipe, html, final, req.recipe)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except (BlockedTarget, RobotsDisallowed, FetchError) as exc:
        raise _handle(exc) from exc


# ---- crawl jobs ------------------------------------------------------------------------------
@app.post("/api/crawls", status_code=201)
async def create_crawl(req: CrawlRequest) -> dict:
    try:
        seeds = [validate_url(s) for s in req.seeds]
    except BlockedTarget as exc:
        raise _handle(exc) from exc
    spec = CrawlSpec(seeds=seeds, **req.model_dump(exclude={"seeds"}))
    try:
        job = app.state.jobs.create(spec)
    except QueueFull as exc:
        raise HTTPException(429, str(exc)) from exc
    return job.public()


@app.get("/api/crawls/{job_id}")
async def get_crawl(job_id: str) -> dict:
    job = app.state.jobs.get(job_id)
    if not job:
        raise HTTPException(404, "no such job")
    return job.public()


@app.post("/api/crawls/{job_id}/cancel")
async def cancel_crawl(job_id: str) -> dict:
    if not app.state.jobs.cancel(job_id):
        raise HTTPException(409, "job is not running")
    return {"ok": True}


@app.get("/api/crawls/{job_id}/events")
async def crawl_events(job_id: str, request: Request) -> StreamingResponse:
    job = app.state.jobs.get(job_id)
    if not job:
        raise HTTPException(404, "no such job")
    try:
        after = int(request.headers.get("last-event-id", "0"))
    except ValueError:
        after = 0

    async def gen():
        async for item in job.stream(after):
            if await request.is_disconnected():
                return
            if item is None:
                yield ": keep-alive\n\n"
            else:
                eid, etype, data = item
                yield f"id: {eid}\nevent: {etype}\ndata: {data}\n\n"

    return StreamingResponse(
        gen(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
    )


# ---- downloads (audio, video, PDFs, images, any public file) ---------------------------------
def _safe_filename(url: str) -> str:
    name = urlsplit(url).path.rsplit("/", 1)[-1] or "download"
    return re.sub(r"[^A-Za-z0-9._-]", "_", name)[:100] or "download"


@app.get("/api/download")
async def api_download(url: str) -> StreamingResponse:
    """Stream a public file through to the browser. The file is never stored on the server and is
    always served as an attachment with nosniff and a sandbox CSP, so fetched content can never run
    as a page on this origin."""
    if app.state.downloads >= MAX_DOWNLOADS:
        raise HTTPException(429, "too many downloads in progress")
    stack = AsyncExitStack()
    try:
        resp = await stack.enter_async_context(app.state.fetcher.stream(url))
    except (BlockedTarget, RobotsDisallowed, FetchError) as exc:
        await stack.aclose()
        raise _handle(exc) from exc
    declared = int(resp.headers.get("content-length", "0") or 0)
    if resp.status_code != 200 or declared > MAX_DOWNLOAD_BYTES:
        status = resp.status_code
        await stack.aclose()
        if status != 200:
            raise HTTPException(502, f"the source answered {status}")
        raise HTTPException(413, f"file is larger than {MAX_DOWNLOAD_BYTES // (1024 * 1024)} MB")

    app.state.downloads += 1

    async def body():
        sent = 0
        try:
            async for chunk in resp.aiter_bytes():
                sent += len(chunk)
                if sent > MAX_DOWNLOAD_BYTES:
                    return  # abort: the client sees an incomplete file, never an oversized one
                yield chunk
        finally:
            app.state.downloads -= 1
            await stack.aclose()

    name = _safe_filename(str(resp.url))
    return StreamingResponse(
        body(),
        media_type=resp.headers.get("content-type", "application/octet-stream"),
        headers={
            "Content-Disposition": f"attachment; filename*=UTF-8''{quote(name)}",
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "sandbox; default-src 'none'",
            "Cache-Control": "no-store",
        },
    )


IMAGE_TYPES = {"image/png", "image/jpeg", "image/gif", "image/webp", "image/avif", "image/bmp", "image/x-icon"}
MAX_IMAGE_BYTES = 8 * 1024 * 1024


@app.get("/api/image")
async def api_image(url: str) -> Response:
    """A public raster image for an inline preview. Fetched by Quarri (so the browser never contacts the
    source), only real raster image types (no SVG), size-capped, served with nosniff and a sandbox CSP."""
    try:
        res = await app.state.fetcher.fetch(url, max_bytes=MAX_IMAGE_BYTES, min_interval=0.3)
    except (BlockedTarget, RobotsDisallowed, FetchError) as exc:
        raise _handle(exc) from exc
    ctype = res.content_type.split(";")[0].strip().lower()
    if res.status != 200:
        raise HTTPException(502, f"the source answered {res.status}")
    if ctype not in IMAGE_TYPES:
        raise HTTPException(415, "not a previewable image type")
    if res.truncated:
        raise HTTPException(413, "image is too large to preview")
    return Response(
        res.body,
        media_type=ctype,
        headers={
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "sandbox; default-src 'none'",
            "Cross-Origin-Resource-Policy": "same-origin",
            "Cache-Control": "private, max-age=300",
        },
    )


# ---- playback (inline, with seeking): files, HLS playlists, segments, keys -------------------------
def _media_type_ok(kind: str, ctype: str, url: str) -> bool:
    base = ctype.split(";")[0].strip().lower()
    if kind == "key":
        return True
    if base.startswith(("video/", "audio/")) or base in ("application/ogg", "text/vtt"):
        return kind == "seg" or base != "text/vtt"
    if base in ("application/octet-stream", "binary/octet-stream", "application/mp4", ""):
        return kind == "seg" or kind_of(url) in ("video", "audio")
    return False


@app.get("/api/media")
async def api_media(url: str, request: Request, kind: Literal["file", "seg", "key"] = "file") -> StreamingResponse:
    """Play a public media file, HLS segment or key through Quarri. Supports a single byte range so the
    player can seek. Nothing is stored. Only audio/video types pass, always with nosniff and a sandbox CSP."""
    if app.state.media_streams >= MAX_MEDIA_STREAMS:
        raise HTTPException(429, "too many streams at once")
    rng = request.headers.get("range")
    headers = {"Accept": "*/*", "Accept-Encoding": "identity"}
    if rng:
        if not _RANGE.match(rng):
            raise HTTPException(416, "unsupported range")
        headers["Range"] = rng
    stack = AsyncExitStack()
    try:
        resp = await stack.enter_async_context(
            app.state.fetcher.stream(url, headers=headers, min_interval=MEDIA_INTERVAL)
        )
    except (BlockedTarget, RobotsDisallowed, FetchError) as exc:
        await stack.aclose()
        raise _handle(exc) from exc
    status = resp.status_code
    ctype = resp.headers.get("content-type", "")
    limit = MAX_KEY_BYTES if kind == "key" else MAX_MEDIA_BYTES
    declared = int(resp.headers.get("content-length", "0") or 0)
    problem = None
    if status not in (200, 206):
        problem = (416 if status == 416 else 502, f"the source answered {status}")
    elif not _media_type_ok(kind, ctype, str(resp.url)):
        problem = (415, "that URL is not audio or video")
    elif declared > limit and not rng:
        problem = (413, f"larger than {limit // (1024 * 1024) or 1} MB")
    if problem:
        await stack.aclose()
        raise HTTPException(*problem)

    app.state.media_streams += 1

    async def body():
        sent = 0
        try:
            async for chunk in resp.aiter_bytes():
                sent += len(chunk)
                if sent > limit:
                    return
                yield chunk
        finally:
            app.state.media_streams -= 1
            await stack.aclose()

    out = dict(SAFE_MEDIA_HEADERS)
    for name in ("content-length", "content-range", "accept-ranges"):
        if name in resp.headers:
            out[name.title()] = resp.headers[name]
    out.setdefault("Accept-Ranges", "bytes")
    return StreamingResponse(body(), status_code=status, media_type=ctype.split(";")[0] or "application/octet-stream", headers=out)


@app.get("/api/hls")
async def api_hls(url: str) -> Response:
    """An HLS playlist, rewritten so its sub-playlists, segments and keys also load through Quarri.
    Live playlists are fetched fresh on every request. DRM-protected streams are refused."""
    try:
        res = await app.state.fetcher.fetch(url, max_bytes=MAX_PLAYLIST_BYTES, min_interval=MEDIA_INTERVAL)
    except (BlockedTarget, RobotsDisallowed, FetchError) as exc:
        raise _handle(exc) from exc
    if res.status != 200:
        raise HTTPException(502, f"the source answered {res.status}")
    if res.truncated:
        raise HTTPException(413, "playlist is too large")
    try:
        text = rewrite_playlist(res.text, res.final_url)
    except Unsupported as exc:
        raise HTTPException(422, str(exc)) from exc
    return Response(text, media_type="application/vnd.apple.mpegurl", headers=SAFE_MEDIA_HEADERS)


@app.get("/dev")
async def dev_console() -> FileResponse:
    return FileResponse(WEB_DIR / "dev.html")


if (DIST_DIR / "assets").is_dir():
    app.mount("/assets", StaticFiles(directory=DIST_DIR / "assets"), name="assets")


@app.get("/")
async def index():
    page = DIST_DIR / "index.html"
    if page.is_file():
        return FileResponse(page, headers={"Cache-Control": "no-cache"})
    return HTMLResponse(
        "<h1>Quarri</h1><p>The UI is not built yet: run <code>npm ci &amp;&amp; npm run build</code> in "
        "<code>web/</code>, or use <a href='/dev'>/dev</a>.</p>"
    )
