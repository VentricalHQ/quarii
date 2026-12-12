import { useState } from "react";
import { Icon } from "../Icon";
import { downloadUrl } from "../api";
import { crawlFilesCsv, crawlJsonl, crawlMarkdown, crawlPagesCsv } from "../export";
import { ExportMenu, saveAs } from "./ExportMenu";
import { STATE_LABEL, STOP_REASON, UI_MAX_PAGES, isActive, parsePatterns } from "../crawl";
import type { CrawlSpecUI, CrawledPage, Item } from "../types";

export function CrawlPanel({ seed, busy, onStart, onClose }: {
  seed: string; busy: boolean; onStart: (s: CrawlSpecUI) => void; onClose: () => void;
}) {
  const [scope, setScope] = useState<CrawlSpecUI["scope"]>("host");
  const [maxPages, setMaxPages] = useState(50);
  const [depth, setDepth] = useState(2);
  const [sitemap, setSitemap] = useState(false);
  const [include, setInclude] = useState("");
  const [exclude, setExclude] = useState("");
  const submit = (e: React.FormEvent) => {
    e.preventDefault();
    onStart({ seed, scope, max_pages: maxPages, max_depth: depth, use_sitemap: sitemap, include: parsePatterns(include), exclude: parsePatterns(exclude) });
  };
  return (
    <form className="crawl-panel" onSubmit={submit} aria-label="Crawl options">
      <div className="crawl-row">
        <label>Stay within
          <select value={scope} onChange={(e) => setScope(e.target.value as CrawlSpecUI["scope"])}>
            <option value="host">this host only</option>
            <option value="prefix">this path and below</option>
            <option value="domain">the whole domain</option>
          </select>
        </label>
        <label>Up to
          <input type="number" min={1} max={UI_MAX_PAGES} value={maxPages} onChange={(e) => setMaxPages(Number(e.target.value) || 1)} /> pages
        </label>
        <label>Links deep
          <input type="number" min={0} max={5} value={depth} onChange={(e) => setDepth(Math.min(5, Math.max(0, Number(e.target.value) || 0)))} />
        </label>
        <label className="check"><input type="checkbox" checked={sitemap} onChange={(e) => setSitemap(e.target.checked)} />Also use the sitemap</label>
      </div>
      <div className="crawl-row">
        <label className="grow">Only URLs matching
          <input value={include} onChange={(e) => setInclude(e.target.value)} placeholder="*/docs/*, */blog/*  (optional)" spellCheck={false} />
        </label>
        <label className="grow">Skip URLs matching
          <input value={exclude} onChange={(e) => setExclude(e.target.value)} placeholder="*/login*, *?print=*  (optional)" spellCheck={false} />
        </label>
      </div>
      <div className="crawl-row">
        <span className="muted grow">Polite: robots.txt respected, about one request a second, public pages only. Starts from <span className="mono">{seed}</span>.</span>
        <button type="button" className="btn ghost sm" onClick={onClose}>Cancel</button>
        <button className="btn pri sm" disabled={busy}>Start crawl</button>
      </div>
    </form>
  );
}

type CrawlTab = "Pages" | "Issues" | "Files";
const PAGE_STEP = 200;

export function CrawlView({ item, onStop, onOpen, onCopy, onDownload }: {
  item: Item; onStop: () => void; onOpen: (p: CrawledPage) => void; onCopy: (t: string) => void; onDownload: () => void;
}) {
  const c = item.crawl!;
  const [tab, setTab] = useState<CrawlTab>("Pages");
  const [filter, setFilter] = useState("");
  const [shown, setShown] = useState(PAGE_STEP);
  const active = isActive(c);
  const pct = Math.min(100, Math.round((c.stats.pages / Math.max(1, c.spec.max_pages)) * 100));
  const q = filter.trim().toLowerCase();
  const pages = q ? c.pages.filter((p) => p.title.toLowerCase().includes(q) || p.url.toLowerCase().includes(q)) : c.pages;
  const counts: Record<CrawlTab, number> = { Pages: c.pages.length, Issues: c.issues.length, Files: c.files.length };

  return (
    <div className="doc">
      <div className="tabs" role="tablist">
        {(["Pages", "Issues", "Files"] as CrawlTab[]).map((t) => (
          <button key={t} role="tab" aria-selected={tab === t} className={`tab${tab === t ? " on" : ""}`} onClick={() => setTab(t)}>
            {t}<span className="count">{counts[t]}</span>
          </button>
        ))}
        <div className="acts">
          <button className="btn ghost sm" onClick={() => onCopy(c.pages.map((p) => p.final_url).join("\n"))}><Icon name="copy" />Copy URLs</button>
          <ExportMenu options={[
            { label: "Pages (.csv)", run: () => saveAs(`${item.host}-crawl-pages`, "csv", crawlPagesCsv(c)), disabled: !c.pages.length },
            { label: "Pages with text (.jsonl)", run: () => saveAs(`${item.host}-crawl`, "jsonl", crawlJsonl(c)), disabled: !c.pages.length },
            { label: "All pages as Markdown (.md)", run: () => saveAs(`${item.host}-crawl`, "md", crawlMarkdown(c)), disabled: !c.pages.length },
            { label: "Files (.csv)", run: () => saveAs(`${item.host}-crawl-files`, "csv", crawlFilesCsv(c)), disabled: !c.files.length },
            { label: "Everything as JSON", run: onDownload },
          ]} />
        </div>
      </div>
      <div className="doc-body">
        <h4>{item.host}</h4>
        <div className="by">
          <span className={`state ${c.state}`}>{STATE_LABEL[c.state]}</span>
          {!active && c.stop_reason && <> · {STOP_REASON[c.stop_reason] ?? c.stop_reason}</>}
          {c.state === "interrupted" && <> · The server job did not survive; pages gathered so far are kept.</>}
        </div>
        <div className="progress" role="progressbar" aria-valuenow={pct} aria-valuemin={0} aria-valuemax={100} aria-label="Crawl progress">
          <div style={{ width: `${pct}%` }} />
        </div>
        <div className="stats">
          <div><b>{c.stats.pages}</b><span>of {c.spec.max_pages} pages</span></div>
          <div><b>{c.stats.queued}</b><span>waiting</span></div>
          <div><b>{c.stats.errors + c.stats.skipped}</b><span>issues</span></div>
          <div><b>{c.stats.assets}</b><span>files</span></div>
          <div><b>{Math.round(c.stats.elapsed)}s</b><span>elapsed</span></div>
          {active && <button className="btn out sm stop" onClick={onStop}>Stop</button>}
        </div>

        {tab === "Pages" && (
          <>
            {c.pages.length > 6 && <input className="filter" value={filter} onChange={(e) => { setFilter(e.target.value); setShown(PAGE_STEP); }} placeholder="Filter pages…" aria-label="Filter pages" />}
            {c.pages.length === 0 && <p className="muted">{active ? "Waiting for the first page…" : "No pages were collected."}</p>}
            <div className="rows">
              {pages.slice(0, shown).map((p) => (
                <div className="row" key={p.url} style={{ alignItems: "center" }}>
                  <div className="a"><div className="t">{p.title}</div><div className="u">{p.final_url}</div></div>
                  {p.rendered && <span className="pill">browser</span>}
                  <span className={`pill${p.status >= 400 ? " warn" : ""}`}>{p.status}</span>
                  <span className="pill">depth {p.depth}</span>
                  <span className="pill">{p.words.toLocaleString()} words</span>
                  <button className="btn ghost sm" onClick={() => onOpen(p)}><Icon name="arrow" />Open</button>
                </div>
              ))}
            </div>
            {pages.length > shown && <p><button className="btn sm" onClick={() => setShown((n) => n + PAGE_STEP)}>Show {Math.min(PAGE_STEP, pages.length - shown)} more</button></p>}
          </>
        )}
        {tab === "Issues" && (
          <div className="rows">
            {c.issues.length === 0 && <p className="muted">Nothing went wrong.</p>}
            {c.issues.map((i, n) => (
              <div className="row" key={n}>
                <div className="a"><div className="t">{i.message}</div><div className="u">{i.url}</div></div>
                <span className={`pill${i.kind === "error" ? " warn" : ""}`}>{i.kind}</span>
              </div>
            ))}
          </div>
        )}
        {tab === "Files" && (
          <div className="rows">
            {c.files.length === 0 && <p className="muted">No non-page files were linked within scope.</p>}
            {c.files.map((f) => (
              <div className="row" key={f.url}>
                <div className="a"><div className="t">{f.url.split("/").pop() || f.url}</div><div className="u">{f.url}</div></div>
                <span className="pill">{f.content_type.split(";")[0] || "file"}</span>
                <span className="pill">{f.bytes >= 1024 ? `${Math.round(f.bytes / 1024)} KB` : `${f.bytes} B`}</span>
                <a className="btn ghost sm" href={downloadUrl(f.url)}><Icon name="down" />Download</a>
              </div>
            ))}
          </div>
        )}
      </div>
    </div>
  );
}
