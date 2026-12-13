import { useCallback, useEffect, useMemo, useReducer, useRef, useState } from "react";
import { ApiError, describeError, discover, extractHtml, fetchPage, lookupArchive, normalizeUrl, suggestRecipe } from "./api";
import { bundleFilename, downloadText, makeBundle, parseBundle } from "./bundle";
import { Icon } from "./Icon";
import { ExportMenu, saveAs } from "./components/ExportMenu";
import { sessionJsonl, sessionLinksCsv, sessionMarkdown, sessionPageCount } from "./export";
import { CrawlPanel, CrawlView } from "./components/Crawl";
import { EndpointView } from "./components/Endpoints";
import { cancelCrawl, crawlEventsUrl, runResearch, startCrawl } from "./api";
import { ResearchPanel, ResearchView, type ResearchSpec } from "./components/Research";
import { RecipePanel, RecipeView } from "./components/Recipes";
import { isRecipeFile, parseRecipeFile } from "./recipes";
import { CRAWL_EVENTS, applyCrawlEvents, crawlBody, initialCrawl, isActive, toFetchResult, type CrawlEvent } from "./crawl";
import { Loader, Logo } from "./components/Logo";
import {
  DiscoveryView, EmptyState, MediaView, PageView, Rail, TABS, pageFindings, scrollToHeading,
  type Tab,
} from "./components/Views";
import { mediaKindOf, playable } from "./media";
import type { CrawlSpecUI, CrawledPage, EndpointRecord, Finding, Item, Recipe, RecipeRun, RecipeSuggestion, ResearchRecord, ResearchSource } from "./types";

const EXAMPLES = ["https://en.wikipedia.org/wiki/Quarry", "https://quotes.toscrape.com/js/", "https://news.ycombinator.com"];

type State = { items: Item[]; activeId: string | null };
type Action =
  | { type: "add"; item: Item }
  | { type: "addMany"; items: Item[] }
  | { type: "select"; id: string }
  | { type: "remove"; id: string }
  | { type: "crawlEvents"; id: string; events: CrawlEvent[] }
  | { type: "endpoint"; id: string; record: EndpointRecord }
  | { type: "research"; id: string; record: ResearchRecord }
  | { type: "recipe"; id: string; recipe: Recipe }
  | { type: "exported" };

function reducer(s: State, a: Action): State {
  switch (a.type) {
    case "add": return { items: [a.item, ...s.items], activeId: a.item.id };
    case "addMany": {
      const known = new Set(s.items.map((i) => i.id));
      const fresh = a.items.filter((i) => !known.has(i.id));
      return { items: [...fresh, ...s.items], activeId: fresh[0]?.id ?? s.activeId };
    }
    case "select": return { ...s, activeId: a.id };
    case "remove": {
      const items = s.items.filter((i) => i.id !== a.id);
      return { items, activeId: s.activeId === a.id ? (items[0]?.id ?? null) : s.activeId };
    }
    case "crawlEvents":
      return { ...s, items: s.items.map((i) => (i.id === a.id && i.crawl ? { ...i, exported: false, crawl: applyCrawlEvents(i.crawl, a.events) } : i)) };
    case "endpoint":
      return { ...s, items: s.items.map((i) => (i.id === a.id ? { ...i, exported: false, endpoint: a.record } : i)) };
    case "research":
      return { ...s, items: s.items.map((i) => (i.id === a.id ? { ...i, exported: false, research: a.record } : i)) };
    case "recipe":
      return { ...s, items: s.items.map((i) => (i.id === a.id ? { ...i, exported: false, recipe: a.recipe, title: a.recipe.name, url: a.recipe.url, host: hostOf(a.recipe.url) } : i)) };
    case "exported": return { ...s, items: s.items.map((i) => ({ ...i, exported: true })) };
  }
}

const pathOfUrl = (u: string) => { try { const p = new URL(u); return p.pathname + p.search; } catch { return u; } };
const hostOf = (u: string) => { try { return new URL(u).hostname; } catch { return u; } };
const lastSegment = (u: string) => { try { const p = new URL(u).pathname.split("/").filter(Boolean); return p[p.length - 1]; } catch { return undefined; } };

export function App() {
  const [{ items, activeId }, dispatch] = useReducer(reducer, { items: [], activeId: null });
  const [url, setUrl] = useState("");
  const [busy, setBusy] = useState<null | "fetch" | "discover" | "recipe">(null);
  const [error, setError] = useState<{ text: string; robots: boolean } | null>(null);
  const [tab, setTab] = useState<Tab>("Text");
  const [activeHeading, setActiveHeading] = useState(0);
  const [toast, setToast] = useState<string | null>(null);
  const bodyRef = useRef<HTMLDivElement | null>(null);
  const [crawlOpen, setCrawlOpen] = useState(false);
  const [researchOpen, setResearchOpen] = useState(false);
  const [recipeOpen, setRecipeOpen] = useState(false);
  const [draft, setDraft] = useState<{ recipe: Recipe; candidates: RecipeSuggestion["candidates"]; preview: RecipeRun; rev: number } | null>(null);
  const [showDraft, setShowDraft] = useState(false);
  const [researching, setResearching] = useState<{ since: number; abort: AbortController } | null>(null);
  const [, setTick] = useState(0); // re-render each second while a run is going
  const live = useRef<{ itemId: string; jobId: string; es: EventSource; buf: CrawlEvent[]; timer: number } | null>(null);
  const fileRef = useRef<HTMLInputElement | null>(null);
  const importOrigin = useRef<string | null>(null);

  const active = items.find((i) => i.id === activeId) ?? null;
  const crawling = items.some((i) => i.crawl && isActive(i.crawl));
  const unsaved = items.filter((i) => !i.exported).length;

  // Warn before the tab closes while there is research that has not been exported.
  useEffect(() => {
    if (!unsaved) return;
    const h = (e: BeforeUnloadEvent) => { e.preventDefault(); e.returnValue = ""; };
    window.addEventListener("beforeunload", h);
    return () => window.removeEventListener("beforeunload", h);
  }, [unsaved]);

  // If the tab goes away mid-crawl, tell the server to stop so it does not keep fetching for nobody.
  useEffect(() => {
    const h = () => { if (live.current) navigator.sendBeacon(`/api/crawls/${live.current.jobId}/cancel`); };
    window.addEventListener("pagehide", h);
    return () => window.removeEventListener("pagehide", h);
  }, []);

  const endLive = () => {
    const l = live.current;
    if (!l) return;
    clearInterval(l.timer); l.es.close();
    if (l.buf.length) dispatch({ type: "crawlEvents", id: l.itemId, events: l.buf.splice(0) });
    live.current = null;
  };

  const beginCrawl = async (spec: CrawlSpecUI) => {
    setError(null);
    try {
      const job = await startCrawl(crawlBody(spec));
      const itemId = crypto.randomUUID();
      const host = hostOf(spec.seed);
      dispatch({ type: "add", item: { id: itemId, kind: "crawl", created: Date.now(), url: spec.seed, host, title: `Crawl · ${host}`, exported: false, crawl: initialCrawl(job.id, spec) } });
      setCrawlOpen(false);
      const es = new EventSource(crawlEventsUrl(job.id));
      const l = { itemId, jobId: job.id, es, buf: [] as CrawlEvent[], timer: 0 };
      // Events arrive one by one; fold them into state a few times a second instead of once per page.
      l.timer = window.setInterval(() => { if (l.buf.length) dispatch({ type: "crawlEvents", id: itemId, events: l.buf.splice(0) }); }, 250);
      for (const t of CRAWL_EVENTS) {
        es.addEventListener(t, (e) => {
          l.buf.push(JSON.parse((e as MessageEvent).data));
          if (t === "finished") endLive();
        });
      }
      es.onerror = () => { // a closed stream means the job is gone (server restarted or job expired)
        if (es.readyState === EventSource.CLOSED && live.current === l) { l.buf.push({ type: "interrupted" }); endLive(); }
      };
      live.current = l;
    } catch (e) { setError(describeError(e)); }
  };

  const stopCrawl = async () => {
    const l = live.current;
    if (!l) return;
    try { await cancelCrawl(l.jobId); } catch { /* it may have just finished */ }
  };

  const openCrawled = (p: CrawledPage) => {
    const id = `crawled:${p.url}`;
    const existing = items.find((i) => i.id === id);
    if (existing) { select(id); return; }
    dispatch({ type: "add", item: { id, kind: "page", created: Date.now(), url: p.final_url, host: hostOf(p.final_url), title: p.title, exported: false, fetch: toFetchResult(p) } });
    setTab("Text"); setActiveHeading(0);
  };

  useEffect(() => () => { endLive(); }, []);

  useEffect(() => {
    if (!researching) return;
    const t = window.setInterval(() => setTick((n) => n + 1), 1000);
    return () => clearInterval(t);
  }, [researching]);
  const researchElapsed = researching ? Math.round((Date.now() - researching.since) / 1000) : 0;

  const beginResearch = async (spec: ResearchSpec) => {
    setError(null);
    const abort = new AbortController();
    setResearching({ since: Date.now(), abort });
    try {
      const out = await runResearch(spec, abort.signal);
      const record: ResearchRecord = { topic: out.topic, providers: out.providers, started: out.started, elapsed_s: out.elapsed_s, warnings: out.warnings, sources: out.sources, answers: [] };
      dispatch({ type: "add", item: { id: crypto.randomUUID(), kind: "research", created: Date.now(), url: `research:${out.topic}`, host: "research", title: `Research · ${out.topic}`, exported: false, research: record } });
      setResearchOpen(false);
    } catch (e) { setError(describeError(e)); }
    finally { setResearching(null); }
  };

  const openSource = (itemId: string, s: ResearchSource) => {
    if (!s.result) return;
    const id = `research:${itemId}:${s.id}`;
    if (items.some((i) => i.id === id)) { select(id); return; }
    const title = s.result.page?.title?.trim() || s.title;
    dispatch({ type: "add", item: { id, kind: "page", created: Date.now(), url: s.result.final_url, host: hostOf(s.result.final_url), title, exported: false, fetch: s.result } });
    setTab("Text"); setActiveHeading(0);
  };

  useEffect(() => { if (!toast) return; const t = setTimeout(() => setToast(null), 3000); return () => clearTimeout(t); }, [toast]);

  const addMedia = (url: string, kind: NonNullable<ReturnType<typeof mediaKindOf>>) => {
    dispatch({ type: "add", item: { id: crypto.randomUUID(), kind: "media", created: Date.now(), url, host: hostOf(url), title: lastSegment(url) ?? hostOf(url), exported: false, media: { url, kind } } });
    setBusy(null);
  };

  const doFetch = useCallback(async (raw: string) => {
    const target = normalizeUrl(raw);
    if (!target) return;
    setUrl(target); setError(null);
    const direct = mediaKindOf(target);
    if (direct && playable(direct)) { addMedia(target, direct); return; } // a media link: play it, don't read it as a page
    setBusy("fetch");
    try {
      const res = await fetchPage(target);
      const served = mediaKindOf(res.final_url, res.content_type);
      if (served && playable(served)) { addMedia(res.final_url, served); return; }
      const title = res.page?.title?.trim() || lastSegment(res.final_url) || hostOf(res.final_url);
      dispatch({ type: "add", item: { id: crypto.randomUUID(), kind: "page", created: Date.now(), url: res.final_url, host: hostOf(res.final_url), title, exported: false, fetch: res } });
      setTab("Text"); setActiveHeading(0);
    } catch (e) { setError(describeError(e)); }
    finally { setBusy(null); }
  }, []);

  const doDiscover = useCallback(async (raw: string) => {
    const target = normalizeUrl(raw);
    if (!target) return;
    setUrl(target); setBusy("discover"); setError(null);
    try {
      const res = await discover(target);
      const host = hostOf(target);
      dispatch({ type: "add", item: { id: crypto.randomUUID(), kind: "discovery", created: Date.now(), url: target, host, title: host, exported: false, findings: res.findings } });
    } catch (e) { setError(describeError(e)); }
    finally { setBusy(null); }
  }, []);

  const fetchMany = useCallback(async (urls: string[]) => {
    setBusy("fetch"); setError(null);
    let failed = 0;
    for (const u of urls) {
      try {
        const res = await fetchPage(u);
        const title = res.page?.title?.trim() || lastSegment(res.final_url) || hostOf(res.final_url);
        dispatch({ type: "add", item: { id: crypto.randomUUID(), kind: "page", created: Date.now(), url: res.final_url, host: hostOf(res.final_url), title, exported: false, fetch: res } });
      } catch { failed += 1; }
    }
    setBusy(null); setTab("Text");
    setToast(failed ? `Fetched ${urls.length - failed} of ${urls.length} pages` : `Fetched ${urls.length} pages`);
  }, []);

  const createRecipe = async (pin?: string) => {
    const target = normalizeUrl(url);
    if (!target) return;
    setUrl(target); setBusy("recipe"); setError(null);
    try {
      const s = await suggestRecipe(target, pin);
      setDraft((d) => ({ recipe: s.recipe, candidates: s.candidates, preview: s.preview, rev: (d?.rev ?? 0) + 1 }));
      setShowDraft(true); setRecipeOpen(false);
    } catch (e) { setError(describeError(e)); }
    finally { setBusy(null); }
  };

  const saveDraft = () => {
    if (!draft) return;
    const r = draft.recipe;
    const id = crypto.randomUUID();
    dispatch({ type: "add", item: { id, kind: "recipe", created: Date.now(), url: r.url, host: hostOf(r.url), title: r.name, exported: false, recipe: r } });
    setDraft(null); setShowDraft(false); setToast("Recipe saved to this session");
  };

  const saveEndpoint = (record: EndpointRecord, host: string) => {
    const r = { ...record, request: { ...record.request, allowPost: false } };
    dispatch({ type: "add", item: { id: crypto.randomUUID(), kind: "endpoint", created: Date.now(), url: r.request.url, host, title: `${r.request.method} ${pathOfUrl(r.request.url)}`, exported: false, endpoint: r } });
    setToast("Saved to this session");
  };

  const copy = useCallback(async (text: string) => {
    try { await navigator.clipboard.writeText(text); setToast("Copied"); } catch { setToast("Could not copy"); }
  }, []);

  const select = (id: string) => {
    dispatch({ type: "select", id });
    setShowDraft(false);
    const it = items.find((i) => i.id === id);
    if (it) { setUrl(it.url); setError(null); setTab("Text"); setActiveHeading(0); bodyRef.current?.scrollTo({ top: 0 }); }
  };

  const exportBundle = () => {
    if (!items.length) return;
    downloadText(bundleFilename(), JSON.stringify(makeBundle(items)));
    dispatch({ type: "exported" });
    setToast("Bundle downloaded");
  };

  const importFile = async (file: File | undefined) => {
    if (!file) return;
    const origin = importOrigin.current ?? (url.trim() ? normalizeUrl(url) : undefined);
    importOrigin.current = null;
    try {
      if (/\.html?$/i.test(file.name) || file.type === "text/html") {
        if (file.size > 5 * 1024 * 1024) throw new Error("That HTML file is larger than 5 MB.");
        const res = await extractHtml(await file.text(), origin);
        const host = origin ? hostOf(origin) : "imported file";
        const title = res.page?.title?.trim() || file.name;
        dispatch({ type: "add", item: { id: crypto.randomUUID(), kind: "page", created: Date.now(), url: origin ?? file.name, host, title, exported: false, fetch: res } });
        setTab("Text"); setActiveHeading(0); setError(null); setToast("HTML imported");
      } else {
        const text = await file.text();
        if (/\.recipe\.json$/i.test(file.name) || isRecipeFile(text)) {
          const r = parseRecipeFile(text);
          dispatch({ type: "add", item: { id: crypto.randomUUID(), kind: "recipe", created: Date.now(), url: r.url, host: hostOf(r.url), title: r.name, exported: false, recipe: r } });
          setShowDraft(false); setRecipeOpen(false); setError(null); setToast("Recipe imported");
        } else {
          dispatch({ type: "addMany", items: parseBundle(text) }); setToast("Bundle imported");
        }
      }
    } catch (e) { setError(e instanceof Error && !(e instanceof ApiError) ? { text: e.message, robots: false } : describeError(e)); }
    if (fileRef.current) fileRef.current.value = "";
  };

  const importHtmlFor = (origin: string) => { importOrigin.current = origin; fileRef.current?.click(); };

  const tryArchive = async (target: string) => {
    setBusy("fetch"); setError(null);
    try {
      const snap = await lookupArchive(target);
      setToast("Reading the Internet Archive's copy");
      await doFetch(snap.snapshot_url);
    } catch (e) { setError(describeError(e)); setBusy(null); }
  };

  const openFinding = (f: Finding) => {
    if (f.url) doFetch(f.url);
    else if (f.kind === "structured_data" || f.kind === "embedded_state") setTab("Data");
  };

  const railFindings = useMemo(() => {
    if (!active) return [];
    const own = active.kind === "page" ? pageFindings(active.fetch?.page) : [];
    const disc = items.find((i) => i.kind === "discovery" && i.host === active.host);
    const merged = [...own, ...(disc?.findings ?? []).filter((f) => f.kind !== "search" && f.kind !== "link")];
    const seen = new Set<string>();
    return merged.filter((f) => { const k = `${f.kind}|${f.url ?? f.label}`; if (seen.has(k)) return false; seen.add(k); return true; });
  }, [active, items]);

  const headings = active?.fetch?.page?.headings ?? [];
  const f = active?.fetch;

  return (
    <div className="app">
      <aside>
        <div className="brand"><Logo size={28} /><b>quarri</b></div>
        <div className="side">
          <h6>This session</h6>
          {items.length === 0 && !draft && <p className="empty-note">Pages you fetch appear here.</p>}
          {draft && <button className={`item${showDraft ? " on" : ""}`} onClick={() => setShowDraft(true)}><div className="t">Draft · {draft.recipe.name}</div><div className="u">Recipe not saved yet</div></button>}
          {items.map((i) => (
            <button key={i.id} className={`item${i.id === activeId ? " on" : ""}`} onClick={() => select(i.id)}>
              <div className="t">{i.title}</div>
              <div className="u">{i.kind === "discovery" ? "Discovery" : i.kind === "endpoint" ? `Endpoint · ${i.host}` : i.kind === "media" ? `Media · ${i.host}` : i.kind === "recipe" ? `Recipe · ${i.recipe?.fields.length ?? 0} fields · ${i.recipe?.mode ?? ""}` : i.kind === "research" ? `Research · ${i.research?.sources.length ?? 0} sources` : i.kind === "crawl" ? `${i.crawl?.pages.length ?? 0} pages · ${i.crawl ? (isActive(i.crawl) ? "crawling" : "done") : ""}` : i.host}{!!i.fetch?.page?.media?.length && ` · ▶ ${i.fetch.page.media.length}`}</div>
              <span className="x" role="button" aria-label="Remove" onClick={(e) => { e.stopPropagation(); dispatch({ type: "remove", id: i.id }); }}><Icon name="x" /></span>
            </button>
          ))}
        </div>
        <div className="foot"><Icon name="lock" />Stored in this tab only</div>
      </aside>

      <main>
        <div className="top">
          <div className={`unsaved${unsaved ? "" : " clean"}`}>
            {unsaved ? `${unsaved} ${unsaved === 1 ? "page" : "pages"} not yet exported` : items.length ? "Everything is exported" : "Nothing fetched yet"}
          </div>
          <input ref={fileRef} className="hidden-input" type="file" accept=".json,.html,.htm,application/json,text/html" onChange={(e) => importFile(e.target.files?.[0])} />
          <button className="btn ghost" onClick={() => fileRef.current?.click()}><Icon name="up" />Import</button>
          <button className="btn ghost" disabled title="Google Drive sync is coming soon"><Icon name="cloud" />Sync to Drive</button>
          <ExportMenu label="Other formats" options={[
            { label: "All pages as Markdown (.md)", run: () => saveAs("quarri-pages", "md", sessionMarkdown(items)), disabled: !sessionPageCount(items) },
            { label: "All pages as JSONL (.jsonl)", run: () => saveAs("quarri-pages", "jsonl", sessionJsonl(items)), disabled: !sessionPageCount(items) },
            { label: "All links (.csv)", run: () => saveAs("quarri-links", "csv", sessionLinksCsv(items)), disabled: !sessionPageCount(items) },
          ]} />
          <button className="btn out" disabled={!items.length} onClick={exportBundle}><Icon name="down" />Export bundle</button>
        </div>

        <form className="bar" onSubmit={(e) => { e.preventDefault(); doFetch(url); }}>
          <div className="field">
            <Icon name="globe" />
            <input value={url} onChange={(e) => setUrl(e.target.value)} placeholder="https://example.com/a-public-page" aria-label="URL" spellCheck={false} autoFocus />
          </div>
          <button className="btn pri" disabled={!!busy || !url.trim()}><Icon name="down" />Fetch</button>
          <button type="button" className="btn" disabled={!!busy || !url.trim()} onClick={() => doDiscover(url)}><Icon name="search" />Discover</button>
          <button type="button" className={`btn${crawlOpen ? " out" : ""}`} disabled={!url.trim() || crawling} title={crawling ? "A crawl is already running in this tab" : undefined} aria-expanded={crawlOpen} onClick={() => setCrawlOpen((o) => !o)}><Icon name="map" />Crawl</button>
          <button type="button" className={`btn${researchOpen ? " out" : ""}`} aria-expanded={researchOpen} onClick={() => setResearchOpen((o) => !o)}><Icon name="book" />Research</button>
          <button type="button" className={`btn${recipeOpen ? " out" : ""}`} aria-expanded={recipeOpen} onClick={() => setRecipeOpen((o) => !o)}><Icon name="braces" />Recipe</button>
        </form>
        {researchOpen && <ResearchPanel running={!!researching} elapsed={researchElapsed} onStart={beginResearch} onStop={() => researching?.abort.abort()} onClose={() => setResearchOpen(false)} />}
        {recipeOpen && <RecipePanel url={normalizeUrl(url)} busy={!!busy} onCreate={() => createRecipe()} onImport={() => fileRef.current?.click()} onClose={() => setRecipeOpen(false)} />}
        {crawlOpen && <CrawlPanel seed={normalizeUrl(url)} busy={crawling} onStart={beginCrawl} onClose={() => setCrawlOpen(false)} />}

        <div className="status" aria-live="polite">
          {busy ? <span className="busy"><Loader size={16} />{busy === "fetch" ? "Fetching…" : busy === "recipe" ? "Reading the page and proposing a recipe…" : "Looking around…"}</span>
            : error ? <span className="bad"><Icon name={error.robots ? "shieldx" : "x"} />{error.text}</span>
            : active?.kind === "page" && f ? (
              <>
                {f.method === "imported" ? <span className="mono">Imported file · not fetched</span> : <span className="ok"><Icon name="shield" />Allowed by robots.txt</span>}
                <span className="sep" /><span className={`mono${f.status >= 400 ? " bad" : ""}`}>{f.status}</span>
                <span className="sep" /><span className="mono">{f.bytes >= 1024 ? `${Math.round(f.bytes / 1024)} KB` : `${f.bytes} B`}</span>
                <span className="sep" /><span className="mono">{f.elapsed_ms} ms</span>
                {f.method === "browser" && <><span className="sep" /><span className="mono">browser</span></>}
              </>
            ) : active?.kind === "discovery" ? <span className="mono">{active.findings?.length ?? 0} findings</span> : null}
        </div>

        <div className="grid">
          <div className="stage">
          {showDraft && draft && (
            <RecipeView key={`draft-${draft.rev}`} draft recipe={draft.recipe} candidates={draft.candidates} initialPreview={draft.preview}
              onChange={(r) => setDraft((d) => (d ? { ...d, recipe: r } : d))} onSave={saveDraft}
              onDiscard={() => { setDraft(null); setShowDraft(false); }} onPickItem={(sel) => createRecipe(sel)} onToast={setToast} />
          )}
          {!showDraft && active?.kind === "recipe" && active.recipe && (
            <RecipeView key={active.id} draft={false} recipe={active.recipe} onToast={setToast}
              onChange={(r) => dispatch({ type: "recipe", id: active.id, recipe: r })} />
          )}
          {!active && !(showDraft && draft) && <EmptyState examples={EXAMPLES} onTry={doFetch} />}
          {!showDraft && active?.kind === "page" && f && (
            <PageView key={active.id} item={active} tab={TABS.includes(tab) ? tab : "Text"} setTab={setTab} bodyRef={bodyRef} onCopy={copy} onArchive={tryArchive} onImportHtml={importHtmlFor}
              onJson={() => downloadText(`${active.host}.json`, JSON.stringify(f, null, 2))} />
          )}
          {!showDraft && active?.kind === "crawl" && active.crawl && (
            <CrawlView key={active.id} item={active} onStop={stopCrawl} onOpen={openCrawled} onCopy={copy}
              onDownload={() => downloadText(`${active.host}-crawl.json`, JSON.stringify({ spec: active.crawl!.spec, stats: active.crawl!.stats, pages: active.crawl!.pages }, null, 2))} />
          )}
          {!showDraft && active?.kind === "research" && active.research && (
            <ResearchView key={active.id} item={active} onOpen={(s) => openSource(active.id, s)}
              onChange={(r) => dispatch({ type: "research", id: active.id, record: r })} />
          )}
          {!showDraft && active?.kind === "media" && active.media && <MediaView key={active.id} item={active} onCopy={copy} />}
          {!showDraft && active?.kind === "discovery" && <DiscoveryView key={active.id} item={active} onOpen={openFinding} onFetchMany={fetchMany} onCopy={copy} onSaveEndpoint={saveEndpoint} onFetchPage={doFetch} />}
          {!showDraft && active?.kind === "endpoint" && active.endpoint && (
            <EndpointView key={active.id} record={active.endpoint} host={active.host} onFetchPage={doFetch} onCopy={copy}
              onChange={(r) => dispatch({ type: "endpoint", id: active.id, record: { ...r, request: { ...r.request } } })} />
          )}
          {busy && (
            <div className="loading" role="status">
              <Loader size={72} tile label="Working" />
              <p>{busy === "fetch" ? "Reading the page politely…" : busy === "recipe" ? "Finding the repeated items and fields…" : "Looking for feeds, APIs and search…"}</p>
            </div>
          )}
          </div>
          <Rail findings={railFindings} headings={headings} activeHeading={activeHeading} onOpen={openFinding}
            onHeading={(i) => {
              setActiveHeading(i);
              const h = headings.filter((x) => x.level <= 3)[i];
              if (h) { setTab("Text"); setTimeout(() => scrollToHeading(bodyRef.current, h.text, h.text === active?.fetch?.page?.title), 0); }
            }} />
        </div>
      </main>
      {toast && <div role="status" style={{ position: "fixed", bottom: 20, left: "50%", transform: "translateX(-50%)", background: "var(--ink-800)", color: "#fff", padding: "8px 16px", borderRadius: 999, fontSize: 13 }}>{toast}</div>}
    </div>
  );
}
