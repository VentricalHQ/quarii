import { useRef, useState } from "react";
import { downloadUrl, imageSrc, runSearch } from "../api";
import { KIND_LABEL, downloadable, mediaTitle, playable } from "../media";
import { Player } from "./Player";
import { Icon } from "../Icon";
import { Markdown, slug, wordCount } from "../markdown";
import { EndpointsPane } from "./Endpoints";
import { ExportMenu, saveAs } from "./ExportMenu";
import { findingsCsv, headingsCsv, imagesCsv, linksCsv, mediaCsv, pageMarkdown, tableCsv } from "../export";
import type { EndpointRecord, Finding, Item, MediaInfo, PageData, SearchResponse } from "../types";

const PREVIEW_LIMIT = 24;
export type Tab = "Text" | "Headings" | "Links" | "Images" | "Media" | "Tables" | "Data";
export const TABS: Tab[] = ["Text", "Headings", "Links", "Images", "Media", "Tables", "Data"];

const KIND_ICON: Record<string, string> = {
  documented_api: "code", internal_endpoint: "code", feed: "rss", sitemap: "map",
  structured_data: "braces", embedded_state: "braces", search: "search", link: "arrow",
};

export function ldTypes(page: PageData): string[] {
  const out: string[] = [];
  const visit = (n: unknown) => {
    if (Array.isArray(n)) return n.forEach(visit);
    if (n && typeof n === "object") {
      const o = n as Record<string, unknown>;
      const t = o["@type"];
      for (const x of Array.isArray(t) ? t : [t]) if (typeof x === "string" && !out.includes(x)) out.push(x);
      if (o["@graph"]) visit(o["@graph"]);
    }
  };
  visit(page.json_ld);
  return out.slice(0, 3);
}

/** What the fetched page itself reveals, without any extra requests. */
export function pageFindings(page: PageData | undefined): Finding[] {
  if (!page) return [];
  const out: Finding[] = (page.feeds ?? []).map((f) => ({ kind: "feed", url: f.url, label: f.title, note: f.type }));
  const types = ldTypes(page);
  if (types.length) out.push({ kind: "structured_data", url: null, label: "Structured data", note: `schema.org ${types.join(", ")}` });
  const keys = Object.keys(page.embedded_state);
  if (keys.length) out.push({ kind: "embedded_state", url: null, label: "Framework data", note: keys.join(", ") });
  return out;
}

export function pathOf(url: string): string {
  try { const u = new URL(url); return u.pathname + u.search || "/"; } catch { return url; }
}

export function EmptyState({ examples, onTry }: { examples: string[]; onTry: (u: string) => void }) {
  return (
    <div className="doc">
      <div className="doc-body centered">
        <div className="empty">
          <h4>Fetch a page to begin</h4>
          <p>Paste a public URL above. Quarri reads it politely, shows you the text, links and data, and keeps
            everything in this tab until you export it.</p>
          <p>Use <b>Discover</b> to find a site&rsquo;s feeds, sitemap, APIs and built-in search.</p>
          <div className="try">
            {examples.map((u) => <button key={u} className="chip" onClick={() => onTry(u)}>{u.replace(/^https?:\/\//, "")}</button>)}
          </div>
        </div>
      </div>
    </div>
  );
}

function Notice({ children, err }: { children: React.ReactNode; err?: boolean }) {
  return <div className={`notice${err ? " err" : ""}`}>{children}</div>;
}

export function tabText(page: PageData, tab: Tab): string {
  switch (tab) {
    case "Text": return page.text;
    case "Headings": return page.headings.map((h) => `${"  ".repeat(h.level - 1)}${h.text}`).join("\n");
    case "Links": return page.links.map((l) => l.url).join("\n");
    case "Images": return page.images.map((i) => i.url).join("\n");
    case "Media": return (page.media ?? []).map((m) => m.url).join("\n");
    case "Tables": return page.tables.map((t) => t.map((r) => r.join("\t")).join("\n")).join("\n\n");
    case "Data": return JSON.stringify({ json_ld: page.json_ld, embedded_state: page.embedded_state }, null, 2);
  }
}

export function PageView({
  item, tab, setTab, bodyRef, onCopy, onJson, onArchive, onImportHtml,
}: {
  item: Item; tab: Tab; setTab: (t: Tab) => void; bodyRef: React.RefObject<HTMLDivElement | null>;
  onCopy: (text: string) => void; onJson: () => void;
  onArchive: (url: string) => void; onImportHtml: (url: string) => void;
}) {
  const f = item.fetch!;
  const page = f.page;
  const [previews, setPreviews] = useState(false);
  const [linkFilter, setLinkFilter] = useState<"all" | "internal" | "external">("all");
  const meta = page ? [page.author, page.published?.slice(0, 10), `${wordCount(page.text).toLocaleString()} words`].filter(Boolean) : [];

  return (
    <div className="doc">
      <div className="tabs" role="tablist">
        {(page ? TABS : (["Text"] as Tab[])).map((t) => (
          <button key={t} role="tab" aria-selected={tab === t} className={`tab${tab === t ? " on" : ""}`} onClick={() => setTab(t)}>{t}{t === "Media" && !!page?.media?.length && <span className="count">{page.media.length}</span>}</button>
        ))}
        <div className="acts">
          <button className="btn ghost sm" onClick={() => onCopy(page ? tabText(page, tab) : f.text ?? "")}><Icon name="copy" />Copy</button>
          <ExportMenu options={page ? [
            { label: "Page as Markdown (.md)", run: () => saveAs(`${item.host}-${item.title}`, "md", pageMarkdown(item.title, f.final_url, page)) },
            { label: "Page as JSON", run: onJson },
            { label: "Links (.csv)", run: () => saveAs(`${item.host}-links`, "csv", linksCsv(page)), disabled: !page.links.length },
            { label: "Images (.csv)", run: () => saveAs(`${item.host}-images`, "csv", imagesCsv(page)), disabled: !page.images.length },
            { label: "Headings (.csv)", run: () => saveAs(`${item.host}-headings`, "csv", headingsCsv(page)), disabled: !page.headings.length },
            { label: "Media (.csv)", run: () => saveAs(`${item.host}-media`, "csv", mediaCsv(page)), disabled: !page.media?.length },
          ] : [{ label: "Page as JSON", run: onJson }]} />
        </div>
      </div>
      <div className="doc-body" ref={bodyRef}>
        {f.warning && (
          <Notice>
            {f.warning}
            {f.challenge && (
              <div className="notice-acts">
                <button className="btn sm" onClick={() => onArchive(f.final_url)}><Icon name="globe" />Try the archive copy</button>
                <button className="btn sm" onClick={() => onImportHtml(f.final_url)}><Icon name="up" />Import HTML I saved</button>
                <span className="muted">Open the page in your own browser, save it (Save As, HTML), then import the file.</span>
              </div>
            )}
          </Notice>
        )}
        {f.truncated && <Notice>This page was larger than the 5 MB limit, so only the first part was read.</Notice>}
        {f.method === "browser" && <Notice>Rendered with a browser ({f.render_reason}).</Notice>}
        {!page && <pre>{f.text ?? `No text content (${f.content_type || "unknown type"}, ${f.bytes} bytes).`}</pre>}
        {page && tab === "Text" && (
          <>
            <h4>{page.title ?? item.title}</h4>
            <div className="by">{meta.join(" · ")}</div>
            {page.text ? <Markdown text={page.text} skipTitle={page.title} /> : <p className="muted">No readable text was found on this page.</p>}
          </>
        )}
        {page && tab === "Headings" && (
          <div className="rows">
            {page.headings.length === 0 && <p className="muted">No headings found.</p>}
            {page.headings.map((h, i) => (
              <div className="row" key={i} style={{ paddingLeft: (h.level - 1) * 20 }}>
                <div className="a"><div className="t">{h.text}</div></div><span className="pill">h{h.level}</span>
              </div>
            ))}
          </div>
        )}
        {page && tab === "Links" && (
          <>
            <div className="filters">
              {(["all", "internal", "external"] as const).map((k) => (
                <button key={k} className={`chip${linkFilter === k ? " on" : ""}`} onClick={() => setLinkFilter(k)}>
                  {k} ({page.links.filter((l) => k === "all" || (k === "internal") === l.internal).length})
                </button>
              ))}
            </div>
            <div className="rows">
              {page.links.filter((l) => linkFilter === "all" || (linkFilter === "internal") === l.internal).map((l) => (
                <div className="row" key={l.url}>
                  <div className="a"><div className="t">{l.text || "(no text)"}</div><div className="u">{l.url}</div></div>
                  <span className={`pill${l.internal ? "" : " ext"}`}>{l.internal ? "internal" : "external"}</span>
                </div>
              ))}
            </div>
          </>
        )}
        {page && tab === "Images" && (
          <div className="rows">
            {page.images.length === 0 && <p className="muted">No images found.</p>}
            {page.images.length > 0 && (
              <p style={{ margin: 0 }}>
                <button className="btn sm" onClick={() => setPreviews((v) => !v)}>{previews ? "Hide previews" : `Show previews (first ${Math.min(PREVIEW_LIMIT, page.images.length)})`}</button>{" "}
                <span className="muted">Previews load through Quarri, one at a time, so your browser never contacts the source.</span>
              </p>
            )}
            {page.images.map((im, n) => (
              <div className="row" key={im.url} style={{ alignItems: "center" }}>
                {previews && n < PREVIEW_LIMIT && <img className="thumb" src={imageSrc(im.url)} alt="" loading="lazy" onError={(e) => { e.currentTarget.style.visibility = "hidden"; }} />}
                <div className="a"><div className="t">{im.alt || "(no description)"}</div><div className="u">{im.url}</div></div>
                <a className="btn ghost sm" href={downloadUrl(im.url)}><Icon name="down" />Save</a>
              </div>
            ))}
          </div>
        )}
        {page && tab === "Media" && <MediaList media={page.media ?? []} onCopy={onCopy} />}
        {page && tab === "Tables" && (
          <>
            {page.tables.length === 0 && <p className="muted" style={{ marginTop: 24 }}>No tables found.</p>}
            {page.tables.map((t, i) => (
              <div key={i}>
                <p style={{ textAlign: "right", margin: "14px 0 0" }}><button className="btn ghost sm" onClick={() => saveAs(`${item.host}-table-${i + 1}`, "csv", tableCsv(t))}><Icon name="down" />Table {i + 1} (.csv)</button></p>
                <table><tbody>{t.map((r, j) => <tr key={j}>{r.map((c, k) => (j === 0 ? <th key={k}>{c}</th> : <td key={k}>{c}</td>))}</tr>)}</tbody></table>
              </div>
            ))}
          </>
        )}
        {page && tab === "Data" && (
          <>
            <h5 className="sect">Structured data (JSON-LD)</h5>
            {page.json_ld.length ? <pre>{JSON.stringify(page.json_ld, null, 2)}</pre> : <p className="muted">None on this page.</p>}
            <h5 className="sect">Framework state</h5>
            {Object.keys(page.embedded_state).length ? <pre>{JSON.stringify(page.embedded_state, null, 2).slice(0, 60000)}</pre> : <p className="muted">None on this page.</p>}
            {!!f.api_calls?.length && (
              <>
                <h5 className="sect">JSON calls the page made</h5>
                <div className="rows">
                  {f.api_calls.map((c) => (
                    <div className="row" key={c.url}>
                      <div className="a"><div className="t">{c.method} {c.status} · {c.bytes} bytes</div><div className="u">{c.url}</div></div>
                      <span className="pill warn">undocumented</span>
                    </div>
                  ))}
                </div>
              </>
            )}
          </>
        )}
      </div>
    </div>
  );
}

function MediaRow({ m, playing, onPlay, onCopy }: { m: MediaInfo; playing: boolean; onPlay: () => void; onCopy: (t: string) => void }) {
  return (
    <div className="row" style={{ alignItems: "center" }}>
      <div className="a">
        <div className="t">{mediaTitle(m)}</div>
        <div className="u">{m.url}</div>
        {m.kind === "dash" && <div className="muted">DASH streams are listed but not played yet. Copy the link to use it elsewhere.</div>}
        {m.kind === "embed" && <div className="muted">Hosted by another site, so it opens there instead of playing here.</div>}
      </div>
      <span className="pill">{KIND_LABEL[m.kind]}</span>
      {playable(m.kind) && <button className={`btn sm ${playing ? "out" : "pri"}`} onClick={onPlay}>{playing ? "Close" : "Play"}</button>}
      {downloadable(m.kind) && <a className="btn ghost sm" href={downloadUrl(m.url)}><Icon name="down" />Download</a>}
      {m.kind === "embed" && <a className="btn ghost sm" href={m.url} target="_blank" rel="noopener noreferrer"><Icon name="arrow" />Open</a>}
      <button className="btn ghost sm" aria-label="Copy link" onClick={() => onCopy(m.url)}><Icon name="copy" /></button>
    </div>
  );
}

function MediaList({ media, onCopy }: { media: MediaInfo[]; onCopy: (t: string) => void }) {
  const [playing, setPlaying] = useState<string | null>(null);
  const current = media.find((m) => m.url === playing);
  return (
    <>
      {current && <Player media={current} />}
      {media.length === 0 && <p className="muted" style={{ marginTop: 24 }}>No audio or video found on this page. Some sites load it with scripts after you press play; Quarri only lists what the page itself exposes.</p>}
      <div className="rows">
        {media.map((m) => (
          <MediaRow key={m.url} m={m} playing={m.url === playing} onPlay={() => setPlaying(m.url === playing ? null : m.url)} onCopy={onCopy} />
        ))}
      </div>
    </>
  );
}

export function MediaView({ item, onCopy }: { item: Item; onCopy: (t: string) => void }) {
  const m = item.media!;
  return (
    <div className="doc">
      <div className="tabs"><span className="tab on">Player</span>
        <div className="acts"><button className="btn ghost sm" onClick={() => onCopy(m.url)}><Icon name="copy" />Copy link</button></div>
      </div>
      <div className="doc-body">
        <h4>{mediaTitle(m)}</h4>
        <div className="by">{KIND_LABEL[m.kind]} · {item.host}</div>
        <Player media={m} showTitle={false} />
        {downloadable(m.kind) && <p><a className="btn out sm" href={downloadUrl(m.url)}><Icon name="down" />Download file</a></p>}
      </div>
    </div>
  );
}

function SearchBox({ template, onFetchMany }: { template: string; onFetchMany: (urls: string[]) => void }) {
  const [q, setQ] = useState("");
  const [busy, setBusy] = useState(false);
  const [res, setRes] = useState<SearchResponse | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [sel, setSel] = useState<Set<string>>(new Set());

  const go = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!q.trim()) return;
    setBusy(true); setErr(null); setRes(null); setSel(new Set());
    try { setRes(await runSearch(template, q.trim())); }
    catch (x) { setErr(x instanceof Error ? x.message : "Search failed."); }
    finally { setBusy(false); }
  };
  const toggle = (u: string) => setSel((s) => { const n = new Set(s); if (n.has(u)) n.delete(u); else if (n.size < 10) n.add(u); return n; });

  return (
    <>
      <div className="find-search">
        <form onSubmit={go}>
          <input value={q} onChange={(e) => setQ(e.target.value)} placeholder="Search this site…" aria-label="Search this site" />
          <button className="btn pri sm" disabled={busy || !q.trim()}>{busy ? "Searching…" : "Search"}</button>
        </form>
      </div>
      {err && <div className="results"><Notice err>{err}</Notice></div>}
      {res && (
        <div className="results">
          {res.warnings.map((w) => <Notice key={w}>{w}</Notice>)}
          {res.results.map((r) => (
            <label className="r" key={r.url}>
              <input type="checkbox" checked={sel.has(r.url)} onChange={() => toggle(r.url)} />
              <div><div className="t">{r.title}</div>{r.snippet && <div className="s">{r.snippet}</div>}<div className="u">{r.url}</div></div>
            </label>
          ))}
          {res.results.length > 0 && (
            <div style={{ marginTop: 10 }}>
              <button className="btn out sm" disabled={!sel.size} onClick={() => onFetchMany([...sel])}>
                <Icon name="down" />Fetch {sel.size || ""} selected{sel.size >= 10 ? " (max 10)" : ""}
              </button>
            </div>
          )}
        </div>
      )}
    </>
  );
}

export function DiscoveryView({
  item, onOpen, onFetchMany, onCopy, onSaveEndpoint, onFetchPage,
}: {
  item: Item; onOpen: (f: Finding) => void; onFetchMany: (urls: string[]) => void; onCopy: (t: string) => void;
  onSaveEndpoint: (r: EndpointRecord, host: string) => void; onFetchPage: (u: string) => void;
}) {
  const findings = item.findings ?? [];
  const [tab, setTab] = useState<"findings" | "endpoints">("findings");
  const [preset, setPreset] = useState<string | null>(null);
  const explorable = (f: Finding) => !!f.url && ["feed", "sitemap", "documented_api", "internal_endpoint"].includes(f.kind);
  return (
    <div className="doc">
      <div className="tabs">
        <button className={`tab${tab === "findings" ? " on" : ""}`} onClick={() => setTab("findings")}>Discovery</button>
        <button className={`tab${tab === "endpoints" ? " on" : ""}`} onClick={() => setTab("endpoints")}>Endpoints</button>
        <div className="acts"><button className="btn ghost sm" onClick={() => onCopy(findings.map((f) => f.url ?? f.label).join("\n"))}><Icon name="copy" />Copy</button>
          <ExportMenu options={[{ label: "Findings (.csv)", run: () => saveAs(`${item.host}-discovery`, "csv", findingsCsv(findings)), disabled: !findings.length }]} /></div>
      </div>
      <div className="doc-body">
        {tab === "endpoints" ? (
          <EndpointsPane findings={findings} preset={preset} onSave={(r) => onSaveEndpoint(r, item.host)} onFetchPage={onFetchPage} onCopy={onCopy} />
        ) : (<>
        <h4>{item.host}</h4>
        <div className="by">{findings.length} things this site publishes about itself</div>
        {findings.length === 0 && <p className="muted">Nothing found at the standard locations.</p>}
        <div className="rows">
          {findings.map((f, i) => (
            <div key={`${f.kind}-${f.url}-${i}`}>
              <div className="row" style={{ alignItems: "center" }}>
                <div className="find-ic"><Icon name={KIND_ICON[f.kind] ?? "arrow"} /></div>
                <div className="a"><div className="t">{f.label}</div><div className="u">{f.url ?? f.note}</div>{f.url && f.note && <div className="muted">{f.note}</div>}</div>
                {f.kind === "internal_endpoint" && <span className="pill warn">undocumented</span>}
                {f.url && f.kind !== "search" && (
                  <>
                    <button className="btn ghost sm" onClick={() => onCopy(f.url!)}><Icon name="copy" /></button>
                    {explorable(f) && <button className="btn ghost sm" onClick={() => { setPreset(f.url); setTab("endpoints"); }}><Icon name="code" />Explore</button>}
                    <button className="btn ghost sm" onClick={() => onOpen(f)}><Icon name="down" />Fetch</button>
                  </>
                )}
              </div>
              {f.kind === "search" && f.url && <SearchBox template={f.url} onFetchMany={onFetchMany} />}
            </div>
          ))}
        </div>
        </>)}
      </div>
    </div>
  );
}

export function Rail({
  findings, headings, activeHeading, onOpen, onHeading,
}: {
  findings: Finding[]; headings: { level: number; text: string }[]; activeHeading: number;
  onOpen: (f: Finding) => void; onHeading: (i: number) => void;
}) {
  return (
    <div className="rail">
      <div className="rail-scroll">
        <h6>Found on this site</h6>
        {findings.length === 0 && <p className="none">Nothing yet. Press Discover to look for feeds, a sitemap, APIs and site search.</p>}
        {findings.slice(0, 8).map((f, i) => (
          <button className="find" key={`${f.kind}-${f.url}-${i}`} onClick={() => onOpen(f)}>
            <div className="ic"><Icon name={KIND_ICON[f.kind] ?? "arrow"} /></div>
            <div><div className="t">{f.label}</div><div className="u">{f.url ? pathOf(f.url) : f.note}</div></div>
            <span className="go"><Icon name="arrow" /></span>
          </button>
        ))}
        {headings.length > 0 && (
          <div className="outline">
            <h6>On this page</h6>
            {headings.filter((h) => h.level <= 3).slice(0, 30).map((h, i) => (
              <button key={i} className={`${i === activeHeading ? "on" : ""}${h.level > 1 ? " sub" : ""}`.trim()} onClick={() => onHeading(i)}>{h.text}</button>
            ))}
          </div>
        )}
      </div>
      <div className="note"><b>Polite by default.</b> Public pages only, robots.txt respected, one request per 2 seconds per site.</div>
    </div>
  );
}

export function scrollToHeading(body: HTMLDivElement | null, text: string, isTitle: boolean) {
  if (!body) return;
  if (isTitle) { body.scrollTo({ top: 0, behavior: "smooth" }); return; }
  body.querySelector(`#${CSS.escape(slug(text))}`)?.scrollIntoView({ block: "start", behavior: "smooth" });
}

export function useBodyRef() {
  return useRef<HTMLDivElement | null>(null);
}
