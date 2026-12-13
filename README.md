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

- `quarri/endpoints.py`: the Endpoints explorer (Discovery > Endpoints). Feeds (RSS, Atom, JSON Feed) become browsable entries, sitemaps and sitemap indexes are browsable, OpenAPI operations get a parameter form. Runs use the guarded fetcher; POST needs an explicit per-endpoint switch and is never carried over by a bundle; only Accept, Accept-Language and Content-Type headers are allowed (no credentials). Saved endpoints go in the bundle (format version 2; now 4, see below; version 1 bundles still import).

## Research mode and local analysis

The **Research** button (next to Crawl) takes a topic and finds sources without scraping any search engine:
Wikipedia through Wikimedia's API gateway (`api.wikimedia.org`; en.wikipedia.org's own search routes are all disallowed by its robots.txt, so Quarri does not use them), the site search of up to 5 domains you list (the same detection as Discover),
and SearXNG if the operator configured one. Each source is then fetched through the guarded fetcher (private-address
block, robots.txt, per-host throttle, size caps) and kept with where it came from. Bot-check pages are flagged, never
bypassed. A run reads at most 20 pages and stops after 60 seconds; pages are read statically (no browser).
robots.txt is applied to every request, the provider calls included; there are no exceptions.

Tick the sources to use and press **Analyze** (pick Ollama or Claude CLI; see below). The page text goes to Ollama on your machine as
untrusted data (fenced, with a per-request marker, and the model is told not to follow instructions inside it), about
6,000 characters per source and 24,000 in total, and the answer must cite sources as `[S1]`; citations link to the source row.
Local models can be wrong, so check the cited sources. The model code sits behind a small backend interface in `quarri/llm.py`.

| Environment variable | Meaning |
|---|---|
| `QUARRI_OLLAMA_URL` | Ollama address (default `http://127.0.0.1:11434`). Environment only, never taken from a request |
| `QUARRI_OLLAMA_MODEL` | Model name (default `llama3.2`; run `ollama pull llama3.2` once) |
| `QUARRI_LLM_BACKEND` | Default analysis backend: `ollama` (default) or `claude-cli`. A request may pick either, but nothing else |
| `QUARRI_CLAUDE_MODEL` | Claude alias for the CLI backend: `sonnet` (default) or `haiku`. Nothing else is accepted |
| `QUARRI_CLAUDE_BIN` | Optional path or name of the `claude` binary (default `claude` on PATH) |
| `QUARRI_SEARXNG_URL` | Optional SearXNG instance (JSON API, GET only; the `json` format must be enabled). Operator-configured, so it may be a local address |

### Claude CLI backend

With Claude Code installed and signed in (or `ANTHROPIC_API_KEY` set in the environment Quarri is started from), the Analyze box can use
`claude -p` instead of Ollama. **This sends the selected sources' text to Anthropic through your Claude account**, unlike Ollama, which stays on
your machine; the UI says so next to the selector. Only the aliases `sonnet` and `haiku` are allowed. The CLI runs with no shell, the prompt on
stdin, a 120 s timeout (then killed), a 1 MB output cap, an empty temporary working directory, a minimal environment (PATH, HOME, locale, proxy/CA
variables and `ANTHROPIC_API_KEY` if set; no other secrets), all tools disabled (`--tools ""`), and `--safe-mode` so no CLAUDE.md, settings, hooks,
MCP servers or plugins are loaded. The page text stays fenced as untrusted data exactly as for Ollama. Usage counts against your Claude plan or key.
`GET /api/llm/status` only checks that the binary exists, its version and `claude auth status`; it never spends tokens. API keys are never accepted
from the browser. The answer records which backend and model wrote it.

Without Ollama the Research view shows how to install it instead of an error. A research run is saved in the session
as a `research` item and in the bundle (format version 3; versions 1 and 2 still import). Bundle version 4 adds `recipe` items; versions 1 to 3 still import. Export: Markdown report
(answers, then sources with provenance) and a sources CSV.

## Recipes (self-healing extraction)

A **recipe** is a saved, reusable extraction for one kind of page: a *list* page with repeated items (an `item` container selector) or a *single* page. It turns pages into rows with CSS selectors only (selectolax; page code is never executed). Press **Recipe** next to the URL bar:

1. **Create**: Quarri fetches the page (guarded fetcher: SSRF block, robots.txt, throttle, 3 MB cap), finds the repeated block that looks like the main content (outside nav/header/footer), and proposes fields: title, link, image, price/date-like values, other short text, and repeated values (tags) as one "many" field. You can rename, remove, retype or add fields, change selectors and pick another repeated block; the table below re-previews the rows as you edit (one page, reusing the page just fetched for up to 2 minutes, in memory only).
2. **Save to session**: stored as a `recipe` item in the tab and in the bundle (format v4). Only the recipe is kept: selectors, the last good run's example values and fill rates, a fingerprint of each matched element, and the repair history. Result rows are never saved with it.
3. **Run** on one URL or a list (up to 20, one per line); a `{page}` placeholder in the start URL walks numbered pages, or a `next` selector follows the next link (same host only, no loops). Rows show in a table with a **health report** per field (matched, fill rate vs the last good run, what the values look like, status). Export rows as CSV (formula-safe) or JSONL, the recipe as a standalone `.recipe.json`, or everything in the bundle. Import accepts `.recipe.json` files too.
4. **Heal**: a run is "layout changed" when the item selector matches nothing, a field that used to be reliably filled (required, or at least half filled last time) falls under half of its last fill rate, or a field's values change kind (price/number to text, date to text, ...). **Heal** then searches the page *as it is now* and proposes repairs; **nothing is saved until you press Accept**, and you can accept per field.

### How healing works (deterministic, no LLM)

- **Item container**: every repeated group of elements in the new DOM (same tag, stable class and parent kind) is scored against the old items: how well each stored field's fingerprint finds a match inside it (40%), the tag-shape of an item (25%), the item count vs the last good run (15%) and tag/class identity (20%). Ties go to the inner element, so an added wrapper `div` is not mistaken for the item.
- **Each broken field**: every descendant of the sample items is scored against the stored fingerprint and example values: text equality/similarity, tag, stable classes (fuzzy, so `product` ~ `product-card`), `itemprop`/`id`/`data-*`/`role`/`aria-label`, ancestor chain (so inserted wrappers cost little), position among siblings, and text pattern (number, price, date, url, text length). A numeric/price/date/url field can never be repaired onto a plain-text element. Elements used by working fields are not stolen, and a "decoy" with similar text (e.g. an old crossed-out price) loses on pattern and structure.
- **Selector**: the most stable one that picks the winner in every sample item: `itemprop`/`id`/`data-*`/`role`/`aria` attributes first, then stable classes, then an anchor on a stable ancestor, then a structural path. Hashed or utility classes (`css-1x2y3z`, `_a1b2c`, `sc-…`, `mt-4`, `col-md-6`, ...) are never used.
- **Confidence and review**: each repair gets a confidence (0 to 1). Below **0.75** it is flagged *needs review* (starts unchecked in the UI). Below **0.45** healing gives up on that field and says so instead of guessing ("not found"). The response also carries the old and new selector, example values before/after, sample rows from the proposed recipe and the health report of the proposal. If nothing resembles the old list, it reports "gave up" and changes nothing.

### Limits (be skeptical of these)

- Static HTML only. A page built with JavaScript shows a warning and yields no rows; the recipe does not render pages. Bot-check pages are reported, never bypassed.
- Healing guesses from similarity. It is good at renamed classes, added wrappers and reordered fields; it is weak when the content *and* the structure both change at once, when two elements look alike (it lowers the confidence, but can still pick the wrong one), and when a field's value genuinely disappears from the page (it should say "not found"). Always read the before/after sample rows. A healthy-looking run can still be wrong if the site now puts different data in the same place.
- It does not follow a redesign that moves data to another page, and it heals only page 1 of the start URL.
- Fields with no fingerprint (hand-written) are healed from their example values alone, which is much weaker.
- Caps: selector 300 characters, 30 fields, 1000 items, 10 pages per run, 50 history entries, 5 example values per field, 2,000 characters per value. Hostile or malformed selectors are rejected (HTTP 422).

| Endpoint | Purpose |
|---|---|
| `POST /api/recipes/suggest` | `{url, item?}` Propose a recipe and a preview run; `item` pins the container. Returns `recipe`, `candidates`, `preview` |
| `POST /api/recipes/run` | `{recipe, url?, max_pages?, preview?}` Apply a recipe. Returns `rows`, `pages`, `health` (per-field status) and, when healthy, a `baseline` (fill rates and examples) |
| `POST /api/recipes/heal` | `{recipe, url?}` Returns `status` (`healthy`, `healed`, `needs_review`, `partial`, `gave_up`, `blocked`), `changes` (old/new selector, confidence, examples), `proposed` recipe, `sample_rows`, `health_before`/`health_after`. Saves nothing |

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
| `POST /api/research` | Research run: `{topic, providers?, domains?, max_sources (<=20), fetch}`. Finds sources, fetches each through the guarded fetcher, returns them with provenance (provider, query, rank, time found) and fetch status (`ok`, `bot_check`, `robots`, `blocked`, `error`, ...) |
| `GET /api/research/providers` | Which providers are available (SearXNG only when configured) |
| `GET /api/llm/status` | Both backends: Ollama reachability and models, Claude CLI binary/version/sign-in, the aliases offered, and the default. Top-level fields remain Ollama's |
| `POST /api/llm/analyze` | `{instruction, sources:[{id,title,url,text}], backend?: "ollama"\|"claude-cli", model?}`; `model` must be on that backend's allowlist (Claude: `sonnet`, `haiku`). Returns a cited answer (`[S1]`), the source list, and which `backend` and `model` answered |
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
