import { useEffect, useMemo, useState } from "react";
import { describeError, downloadUrl, loadOpenApi, runEndpoint } from "../api";
import {
  availableViews, capResult, cellText, defaultView, endpointCandidates, missingRequired, operationRunnable,
  rawText, requestFromOperation, requestFromUrl, tableFrom,
} from "../endpoints";
import { Icon } from "../Icon";
import { endpointTabular, toCsv, toJsonl } from "../export";
import { ExportMenu, saveAs } from "./ExportMenu";
import type {
  EndpointParam, EndpointRecord, EndpointResult, EndpointView, Feed, Finding, OpenApiDoc, SitemapData,
} from "../types";

const MAX_ROWS = 200;
const MAX_NODES = 200;
const VIEW_LABEL: Record<EndpointView, string> = { table: "Table", tree: "Tree", entries: "Entries", raw: "Raw" };

/** Only http(s) links are ever rendered as links. */
const safeHref = (u: string) => (/^https?:\/\//i.test(u) ? u : undefined);

export function Tree({ value, name, depth = 0 }: { value: unknown; name?: string; depth?: number }) {
  const label = name !== undefined ? <span className="tk">{name}: </span> : null;
  if (value === null || typeof value !== "object") {
    const cls = typeof value === "string" ? "ts" : "tn";
    return <div className="tl">{label}<span className={cls}>{typeof value === "string" ? JSON.stringify(value) : String(value)}</span></div>;
  }
  const entries = Array.isArray(value) ? value.map((v, i) => [String(i), v] as const) : Object.entries(value);
  const shown = entries.slice(0, MAX_NODES);
  return (
    <details open={depth < 1} className="tree">
      <summary>{label}<span className="muted">{Array.isArray(value) ? `[${entries.length}]` : `{${entries.length}}`}</span></summary>
      <div className="tkids">
        {shown.map(([k, v]) => <Tree key={k} name={k} value={v} depth={depth + 1} />)}
        {entries.length > shown.length && <div className="muted">… {entries.length - shown.length} more</div>}
      </div>
    </details>
  );
}

function TableView({ data }: { data: unknown }) {
  const t = useMemo(() => tableFrom(data), [data]);
  if (!t) return <p className="muted">No list of records found. Try the Tree view.</p>;
  return (
    <>
      <div className="muted">{t.rows.length} rows from <code>{t.path}</code>{t.rows.length > MAX_ROWS && ` · showing the first ${MAX_ROWS}`}</div>
      <div className="tbl-wrap"><table className="tbl">
        <thead><tr>{t.columns.map((c) => <th key={c}>{c}</th>)}</tr></thead>
        <tbody>{t.rows.slice(0, MAX_ROWS).map((r, i) => <tr key={i}>{t.columns.map((c) => <td key={c}>{cellText(r[c])}</td>)}</tr>)}</tbody>
      </table></div>
    </>
  );
}

function FeedEntries({ feed, onFetchPage }: { feed: Feed; onFetchPage: (u: string) => void }) {
  return (
    <>
      <div className="muted">{feed.format.toUpperCase()} · {feed.title || "Untitled feed"} · {feed.entries.length} entries</div>
      <div className="rows">
        {feed.entries.map((e, i) => (
          <div className="row" key={i} style={{ alignItems: "flex-start" }}>
            <div className="a">
              <div className="t">{e.title || e.link || "(no title)"}</div>
              <div className="u">{[e.date, e.author].filter(Boolean).join(" · ")}</div>
              {e.summary && <div className="muted">{e.summary.slice(0, 240)}</div>}
              {e.enclosures.map((en) => safeHref(en.url) && (
                <div key={en.url} className="u"><a href={downloadUrl(en.url)}>{en.type || "file"}: {en.url}</a></div>
              ))}
            </div>
            {safeHref(e.link) && <button className="btn ghost sm" onClick={() => onFetchPage(e.link)}><Icon name="down" />Fetch</button>}
          </div>
        ))}
      </div>
    </>
  );
}

function SitemapEntries({ sm, onFetchPage, onOpenSitemap }: { sm: SitemapData; onFetchPage: (u: string) => void; onOpenSitemap: (u: string) => void }) {
  const [q, setQ] = useState("");
  const items = sm.items.filter((i) => i.loc.toLowerCase().includes(q.toLowerCase()));
  return (
    <>
      <div className="muted">{sm.type === "index" ? "Sitemap index" : "Sitemap"} · {sm.items.length} {sm.type === "index" ? "sitemaps" : "URLs"}</div>
      <input className="filter" placeholder="Filter…" value={q} onChange={(e) => setQ(e.target.value)} aria-label="Filter" />
      <div className="rows">
        {items.slice(0, MAX_ROWS).map((i) => (
          <div className="row" key={i.loc} style={{ alignItems: "center" }}>
            <div className="a"><div className="u">{i.loc}</div>{i.lastmod && <div className="muted">{i.lastmod}</div>}</div>
            {sm.type === "index"
              ? <button className="btn ghost sm" onClick={() => onOpenSitemap(i.loc)}><Icon name="map" />Open</button>
              : <button className="btn ghost sm" onClick={() => onFetchPage(i.loc)}><Icon name="down" />Fetch</button>}
          </div>
        ))}
        {items.length > MAX_ROWS && <div className="muted">… {items.length - MAX_ROWS} more (use the filter)</div>}
      </div>
    </>
  );
}

function ResultView({ result, view, onFetchPage, onOpenSitemap }: {
  result: EndpointResult; view: EndpointView; onFetchPage: (u: string) => void; onOpenSitemap: (u: string) => void;
}) {
  if (view === "table") return <TableView data={result.data} />;
  if (view === "tree") return <Tree value={result.data} />;
  if (view === "entries" && result.kind === "feed") return <FeedEntries feed={result.data as Feed} onFetchPage={onFetchPage} />;
  if (view === "entries" && result.kind === "sitemap") return <SitemapEntries sm={result.data as SitemapData} onFetchPage={onFetchPage} onOpenSitemap={onOpenSitemap} />;
  return <pre className="raw">{rawText(result).slice(0, 200_000)}</pre>;
}

function exportOptions(result: EndpointResult, url: string) {
  const t = endpointTabular(result);
  let name = "endpoint";
  try { const u = new URL(url); name = `${u.hostname}${u.pathname}`; } catch { /* keep the default */ }
  return [
    { label: "Table (.csv)", run: () => t && saveAs(name, "csv", toCsv(t.header, t.rows)), disabled: !t },
    { label: "Records (.jsonl)", run: () => t && saveAs(name, "jsonl", toJsonl(t.records)), disabled: !t },
    { label: "Response as JSON", run: () => saveAs(name, "json", rawText(result)), disabled: result.kind === "text" },
  ];
}

export function Explorer({ record, onChange, onFetchPage, onCopy, onSave }: {
  record: EndpointRecord;
  onChange: (r: EndpointRecord) => void;
  onFetchPage: (u: string) => void;
  onCopy: (t: string) => void;
  onSave?: (r: EndpointRecord) => void;
}) {
  const { request, result } = record;
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const setReq = (patch: Partial<typeof request>) => onChange({ ...record, request: { ...request, ...patch } });
  const setParam = (i: number, patch: Partial<EndpointParam>) =>
    setReq({ params: request.params.map((p, j) => (j === i ? { ...p, ...patch } : p)) });

  const run = async (req = request) => {
    const missing = missingRequired(req);
    if (missing.length) { setError(`Fill in: ${missing.join(", ")}`); return; }
    setBusy(true); setError(null);
    try {
      const res = await runEndpoint(req);
      onChange({ request: req, result: capResult(res), view: defaultView(res) });
    } catch (e) { setError(describeError(e).text); }
    finally { setBusy(false); }
  };

  const openSitemap = (u: string) => { const r = { ...request, url: u, params: [] }; onChange({ ...record, request: r }); void run(r); };
  const views = result ? availableViews(result) : [];

  return (
    <div className="explorer">
      <form className="ep-bar" onSubmit={(e) => { e.preventDefault(); void run(); }}>
        <select aria-label="Method" value={request.method} onChange={(e) => setReq({ method: e.target.value as "GET" | "POST" })}>
          <option value="GET">GET</option>
          <option value="POST" disabled={!request.allowPost}>POST</option>
        </select>
        <input className="ep-url" aria-label="Endpoint URL" value={request.url} spellCheck={false} onChange={(e) => setReq({ url: e.target.value })} />
        <button className="btn pri" disabled={busy || !request.url.trim()}><Icon name="arrow" />{busy ? "Running…" : "Run"}</button>
      </form>

      <label className="ep-post">
        <input type="checkbox" checked={request.allowPost}
          onChange={(e) => setReq({ allowPost: e.target.checked, method: e.target.checked ? request.method : "GET" })} />
        Allow POST for this endpoint <span className="muted">(off by default; it can change data on the other side)</span>
      </label>

      <div className="ep-params">
        {request.params.map((p, i) => (
          <div className="ep-param" key={i}>
            <input aria-label="Parameter name" placeholder="name" value={p.name} readOnly={p.in === "path"} onChange={(e) => setParam(i, { name: e.target.value })} />
            <input aria-label={`Value of ${p.name || "parameter"}`} placeholder={p.in === "path" ? "path value" : "value"} value={p.value} onChange={(e) => setParam(i, { value: e.target.value })} />
            <span className="muted">{p.in === "path" ? "path" : "query"}{p.required ? " · required" : ""}{p.note ? ` · ${p.note}` : ""}</span>
            {p.in === "query" && <button type="button" className="btn ghost sm" aria-label="Remove parameter" onClick={() => setReq({ params: request.params.filter((_, j) => j !== i) })}><Icon name="x" /></button>}
          </div>
        ))}
        <button type="button" className="btn ghost sm" onClick={() => setReq({ params: [...request.params, { name: "", value: "", in: "query" }] })}>+ Add parameter</button>
      </div>

      {request.method === "POST" && request.allowPost && (
        <textarea className="ep-body" aria-label="Request body (JSON)" placeholder='{"key": "value"}' value={request.body ?? ""} onChange={(e) => setReq({ body: e.target.value })} />
      )}

      {error && <div className="bad" role="alert" style={{ marginTop: 10 }}><Icon name="x" />{error}</div>}

      {result && (
        <div className="ep-result">
          <div className="ep-meta">
            <span className={`mono${result.status >= 400 ? " bad" : ""}`}>{result.status}</span>
            <span className="mono">{result.content_type.split(";")[0] || "unknown type"}</span>
            <span className="mono">{result.bytes >= 1024 ? `${Math.round(result.bytes / 1024)} KB` : `${result.bytes} B`}</span>
            <span className="mono">{result.elapsed_ms} ms</span>
            {result.truncated && <span className="pill warn">cut at the size limit</span>}
            {result.stored_truncated && <span className="pill warn">saved copy is a sample</span>}
            <span className="ep-views" role="tablist">
              {views.map((v) => (
                <button key={v} role="tab" aria-selected={record.view === v} className={`vbtn${record.view === v ? " on" : ""}`} onClick={() => onChange({ ...record, view: v })}>{VIEW_LABEL[v]}</button>
              ))}
            </span>
            <button className="btn ghost sm" onClick={() => onCopy(rawText(result))}><Icon name="copy" />Copy</button>
            <ExportMenu options={exportOptions(result, request.url)} />
            {onSave && <button className="btn sm" onClick={() => onSave(record)}><Icon name="down" />Save to session</button>}
          </div>
          <ResultView result={result} view={views.includes(record.view) ? record.view : views[0]} onFetchPage={onFetchPage} onOpenSitemap={openSitemap} />
        </div>
      )}
    </div>
  );
}

/** The Endpoints tab of a discovery: pick a feed / API operation / observed call, edit, run, save. */
export function EndpointsPane({ findings, preset, onSave, onFetchPage, onCopy }: {
  findings: Finding[]; preset: string | null;
  onSave: (r: EndpointRecord) => void; onFetchPage: (u: string) => void; onCopy: (t: string) => void;
}) {
  const candidates = useMemo(() => endpointCandidates(findings), [findings]);
  const [custom, setCustom] = useState("");
  const [record, setRecord] = useState<EndpointRecord | null>(null);
  const [spec, setSpec] = useState<{ doc?: OpenApiDoc; loading?: boolean; error?: string } | null>(null);

  const pick = (f: Finding) => {
    if (!f.url) return;
    if (f.kind === "documented_api") {
      setSpec({ loading: true }); setRecord(null);
      loadOpenApi(f.url).then((doc) => setSpec({ doc })).catch((e) => setSpec({ error: describeError(e).text }));
    } else {
      setSpec(null); setRecord({ request: requestFromUrl(f.url), view: "tree" });
    }
  };
  useEffect(() => { const f = candidates.find((c) => c.url === preset); if (f) pick(f); /* eslint-disable-next-line react-hooks/exhaustive-deps */ }, [preset]);

  return (
    <div>
      <h4>Endpoints</h4>
      <div className="by">Run a feed, sitemap or API call through Quarri's guarded fetcher: GET only unless you enable POST for that endpoint.</div>
      <div className="ep-pick">
        {candidates.map((f) => (
          <button key={`${f.kind}-${f.url}`} className={`ep-cand${record?.request.url === f.url ? " on" : ""}`} onClick={() => pick(f)}>
            <Icon name={f.kind === "feed" ? "rss" : f.kind === "sitemap" ? "map" : "code"} />
            <span><b>{f.label}</b><br /><span className="u">{f.url}</span></span>
            {f.kind === "internal_endpoint" && <span className="pill warn">undocumented</span>}
          </button>
        ))}
        {candidates.length === 0 && <p className="muted">No feeds, sitemaps or APIs were found for this site. You can still enter a URL.</p>}
        <form className="ep-custom" onSubmit={(e) => { e.preventDefault(); if (custom.trim()) { setSpec(null); setRecord({ request: requestFromUrl(custom.trim()), view: "tree" }); } }}>
          <input aria-label="Any public endpoint URL" placeholder="https://example.com/api/items?page=1" value={custom} onChange={(e) => setCustom(e.target.value)} />
          <button className="btn sm" disabled={!custom.trim()}>Use</button>
        </form>
      </div>

      {spec?.loading && <p className="muted">Reading the API description…</p>}
      {spec?.error && <div className="bad" role="alert"><Icon name="x" />{spec.error}</div>}
      {spec?.doc && (
        <div className="ep-ops">
          <div className="muted">{spec.doc.title || "API"} · {spec.doc.operations.length} operations · base {spec.doc.base}</div>
          <div className="rows">
            {spec.doc.operations.map((op, i) => (
              <div className="row" key={i} style={{ alignItems: "center" }}>
                <span className={`pill m-${op.method.toLowerCase()}`}>{op.method}</span>
                <div className="a"><div className="t mono">{op.path}</div>{op.summary && <div className="muted">{op.summary}</div>}</div>
                <button className="btn ghost sm" disabled={!operationRunnable(op)} title={operationRunnable(op) ? undefined : "Only GET and POST can be run"} onClick={() => setRecord({ request: requestFromOperation(op), view: "tree" })}>Use</button>
              </div>
            ))}
          </div>
        </div>
      )}

      {record && <Explorer record={record} onChange={setRecord} onFetchPage={onFetchPage} onCopy={onCopy} onSave={onSave} />}
    </div>
  );
}

/** A saved endpoint in the session: same explorer, edits and re-runs update the item. */
export function EndpointView({ record, host, onChange, onFetchPage, onCopy }: {
  record: EndpointRecord; host: string;
  onChange: (r: EndpointRecord) => void; onFetchPage: (u: string) => void; onCopy: (t: string) => void;
}) {
  return (
    <div className="doc">
      <div className="tabs"><span className="tab on">Endpoint</span></div>
      <div className="doc-body">
        <h4>{host}</h4>
        <Explorer record={record} onChange={onChange} onFetchPage={onFetchPage} onCopy={onCopy} />
      </div>
    </div>
  );
}
