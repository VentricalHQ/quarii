# Quarri

A polite, safe, smart web scraper and research workspace. Results stay in your browser; export a bundle or sync to Drive.

## Run

Backend (serves the built UI too):

```sh
cd backend
uv sync
uv run uvicorn quarri.main:app --port 8000   # open http://localhost:8000
uv run pytest
uv run ruff check .
```

UI (needs Node 20+): `cd web && npm ci && npm run build`, then open the backend URL. For UI development run `npm run dev` in `web/` (proxies `/api` to the backend on port 8010). `/dev` is a bare API console.

Browser rendering is optional: `uv run playwright install chromium` (dev) once. On the VM it is a separate, explicit step.

## What exists

- `quarri/guard.py`: SSRF protection. Connect-time DNS validation, so redirects and DNS rebinding cannot reach private addresses.
- `quarri/fetcher.py`: robots.txt (unreachable means disallow), per-host throttle, size cap, safe redirects.
- `quarri/extract.py`: text, headings, links, images, tables, JSON-LD, embedded framework state.
- `quarri/discover.py`: feeds, sitemaps, OpenAPI documents, developer links. Standard locations only; nothing is guessed.
- `quarri/strategy.py`: decides when a page needs a browser (thin text plus scripts, empty app shell) and when static HTML is enough.
- `quarri/render.py`: on-demand Chromium. The browser never touches the network: every request is served by the guarded fetcher, WebSockets are closed, and it cannot resolve names itself. It is closed after 60 s idle. Records the JSON calls a page makes.
- `quarri/crawler.py`: bounded crawl (scope host/domain/prefix, depth, exact page limit, time limit, include/exclude globs, sitemap seeding). Starts only when asked.
- `quarri/jobs.py`: one active job at a time, cancel, bounded in-memory event buffer, finished jobs forgotten after 10 minutes. Nothing is stored on the server.
- `web/`: the v1 UI (Vite + React + TypeScript, styles from `design/v1-light`). Fixed header, URL bar and sidebar; the document card and side rail scroll on their own. Everything lives in the tab: Export bundle / Import bundle, with an unsaved warning on close. `web/dev.html` is a bare API console.

- `quarri/endpoints.py`: the Endpoints explorer (Discovery > Endpoints). Feeds (RSS, Atom, JSON Feed) become browsable entries, sitemaps and sitemap indexes are browsable, OpenAPI operations get a parameter form. Runs use the guarded fetcher; POST needs an explicit per-endpoint switch and is never carried over by a bundle; only Accept, Accept-Language and Content-Type headers are allowed (no credentials). Saved endpoints go in the bundle (format version 2; version 1 bundles still import).

## Exports

Everything is built in the browser from what is in the tab. Per page: Markdown, JSON, and CSV of links, images, headings, media and each table. Discovery: findings CSV. Endpoints: table CSV, records JSONL, response JSON. Crawls: pages CSV, pages-with-text JSONL, all pages as Markdown, files CSV. Whole session: pages as Markdown or JSONL, all links CSV, plus the `quarri-bundle` JSON. CSV cells that start with `=`, `+`, `-` or `@` get a leading apostrophe so spreadsheets do not run scraped text as formulas.

## Bot-check pages

Quarri reports them and stops; it never solves or evades them. Two legitimate ways forward appear on the notice: read the Internet Archive's copy, or import an HTML file you saved yourself from your own browser (Import accepts `.html`).

## Rules

- Public pages only. No login, paywall, CAPTCHA or DRM bypass.
- Honest user agent, robots.txt respected, per-host rate limiting.

## API

| Endpoint | Purpose |
|---|---|
| `POST /api/fetch` | One page. `render`: auto (default), never, always |
| `POST /api/discover` | Feeds, sitemaps, OpenAPI docs; `observe: true` also records the page's own JSON calls |
| `POST /api/search/detect` | Find a site's own search (OpenSearch, SearchAction, GET forms) |
| `POST /api/search` | Run a query through a site search template; returns result links |
| `GET /api/download?url=` | Stream a public file (audio, video, PDF, image) to the browser |
| `GET /api/media?url=&kind=` | Play a public audio/video file inline, with seeking (`kind`: `file`, `seg`, `key`) |
| `GET /api/hls?url=` | An open HLS playlist rewritten so segments and keys also load through Quarri; DRM is refused |
| `POST /api/extract` | Read HTML the user saved from their own browser (nothing is fetched) |
| `POST /api/archive/lookup` | Find the Internet Archive's copy of a page (for pages behind a bot check) |
| `GET /api/image?url=` | A public raster image for an inline preview (no SVG, 8 MB cap, sandbox CSP) |
| `POST /api/endpoint/run` | Run one public endpoint (GET; POST only with `allow_post`) and parse it as JSON, feed, sitemap or text |
| `POST /api/endpoint/openapi` | List the operations and parameters of an OpenAPI/Swagger JSON document |
| `POST /api/crawls` | Start a crawl job |
| `GET /api/crawls/{id}/events` | Server-sent events: started, page, asset, skipped, error, warning, progress, finished (supports `Last-Event-ID`) |
| `POST /api/crawls/{id}/cancel` | Stop a running job |

Hard ceilings regardless of request: 5000 pages, depth 10, 1 hour, 8 concurrent fetches.

## Media playback

Pages list the audio and video they expose (`<video>`/`<audio>`, `og:video`, schema.org, links, page scripts, streams the
renderer saw) in a **Media** tab. Files and open HLS streams (including live) play in the page; the browser only talks to
Quarri, which fetches through the guarded fetcher (private-address block, robots.txt, size caps, nothing stored). DRM
(SAMPLE-AES, FairPlay, Widevine, PlayReady) is refused. DASH and third-party embeds (YouTube, Vimeo) are listed but open
at the source. Pasting a direct media link into the URL bar opens it in the player.
