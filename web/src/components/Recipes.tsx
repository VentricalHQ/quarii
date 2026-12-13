import { useEffect, useMemo, useRef, useState } from "react";
import { Icon } from "../Icon";
import { describeError, healRecipe, runRecipe } from "../api";
import { downloadText } from "../bundle";
import {
  EXTRACT_CHOICES, MAX_FIELDS, MAX_ITEMS, MAX_PAGES, MAX_SELECTOR, MAX_URLS, STATUS_TEXT, acceptHeal, applyBaseline,
  cellText, confidenceLabel, newField, parseUrls, recipeFile, recipeFilename, rowsCsv, rowsJsonl, selectorProblem, uniqueName,
  type SourcedRow,
} from "../recipes";
import { ExportMenu, saveAs } from "./ExportMenu";
import { Loader } from "./Logo";
import type { HealChange, Recipe, RecipeHeal, RecipeRun, RecipeSuggestion } from "../types";

const SHOW_ROWS = 100;

export function RecipePanel({ url, busy, onCreate, onImport, onClose }: {
  url: string; busy: boolean; onCreate: () => void; onImport: () => void; onClose: () => void;
}) {
  return (
    <div className="crawl-panel" aria-label="Recipes">
      <div className="crawl-row">
        <span className="grow">
          A <b>recipe</b> is a saved, reusable extraction for one kind of page: a list with repeated items, or a single page. It reads the static HTML with CSS selectors, politely, and when the site changes its layout Quarri finds the new selectors and asks you to approve them.
        </span>
      </div>
      <div className="crawl-row">
        <span className="muted grow">{url ? <>Starts from <span className="mono">{url}</span>. Public pages only; robots.txt respected.</> : "Type a page URL above first."}</span>
        <button type="button" className="btn ghost sm" onClick={onClose}>Close</button>
        <button type="button" className="btn sm" onClick={onImport}><Icon name="up" />Import recipe file</button>
        <button type="button" className="btn pri sm" disabled={!url || busy} onClick={onCreate}>Create from this page</button>
      </div>
    </div>
  );
}

interface UrlRun { url: string; run?: RecipeRun; error?: string }

const pct = (x: number | null | undefined) => (x === null || x === undefined ? "–" : `${Math.round(x * 100)}%`);

function RowsTable({ recipe, rows, withSource }: { recipe: Recipe; rows: SourcedRow[]; withSource: boolean }) {
  if (!rows.length) return <p className="muted">No rows.</p>;
  return (
    <>
      <div className="tbl-wrap">
        <table className="tbl">
          <thead><tr>{withSource && <th>source</th>}{recipe.fields.map((f) => <th key={f.name}>{f.name}</th>)}</tr></thead>
          <tbody>
            {rows.slice(0, SHOW_ROWS).map((r, i) => (
              <tr key={i}>
                {withSource && <td className="mono" title={r.source}>{r.source}</td>}
                {recipe.fields.map((f) => <td key={f.name} title={cellText(r.row[f.name])}>{cellText(r.row[f.name]) || <span className="muted">·</span>}</td>)}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {rows.length > SHOW_ROWS && <div className="muted">Showing the first {SHOW_ROWS} of {rows.length} rows. Export has all of them.</div>}
    </>
  );
}

function HealthTable({ run }: { run: RecipeRun }) {
  return (
    <div className="tbl-wrap">
      <table className="tbl" aria-label="Field health">
        <thead><tr><th>field</th><th>matched</th><th>filled</th><th>last good</th><th>values look like</th><th>status</th></tr></thead>
        <tbody>
          {run.health.fields.map((f) => (
            <tr key={f.name}>
              <td>{f.name}{f.required && <span className="muted"> *</span>}</td>
              <td>{f.matched}</td>
              <td>{pct(f.fill_rate)}</td>
              <td>{pct(f.baseline_fill)}</td>
              <td>{f.pattern ? f.pattern.split(":")[0] : "–"}{f.expected_pattern && !f.pattern_ok ? ` (was ${f.expected_pattern.split(":")[0]})` : ""}</td>
              <td><span className={`pill${f.status === "ok" ? " ok" : " warn"}`}>{STATUS_TEXT[f.status]}</span></td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function HealPanel({ heal, accepted, setAccepted, recipe, onAccept, onReject }: {
  heal: RecipeHeal; accepted: Set<string>; setAccepted: (s: Set<string>) => void; recipe: Recipe; onAccept: () => void; onReject: () => void;
}) {
  const review = heal.thresholds.needs_review_below;
  const toggle = (name: string) => { const n = new Set(accepted); if (n.has(name)) n.delete(name); else n.add(name); setAccepted(n); };
  const fixable = heal.changes.filter((c) => c.status === "healed");
  const sample = heal.proposed ? { ...recipe, fields: heal.proposed.fields } : recipe;
  return (
    <section className="heal" aria-label="Proposed repair">
      <h5 className="sect" style={{ marginTop: 14 }}>Proposed repair</h5>
      <div className={`notice${heal.status === "gave_up" || heal.status === "blocked" ? " err" : ""}`} role="status">{heal.message}</div>
      {heal.changes.length > 0 && (
        <div className="tbl-wrap">
          <table className="tbl" aria-label="Selector changes">
            <thead><tr><th>accept</th><th>part</th><th>old selector</th><th>new selector</th><th>confidence</th><th>sample before → after</th></tr></thead>
            <tbody>
              {heal.changes.map((c: HealChange) => (
                <tr key={c.field}>
                  <td><input type="checkbox" aria-label={`Accept ${c.field}`} checked={accepted.has(c.field)} disabled={c.status !== "healed"} onChange={() => toggle(c.field)} /></td>
                  <td>{c.field === "(items)" ? "item container" : c.field}</td>
                  <td className="mono rc-old" title={c.old ?? ""}>{c.old}</td>
                  <td className="mono rc-new" title={c.new ?? ""}>{c.new ?? "not found"}</td>
                  <td><span className={`pill${c.needs_review ? " warn" : " ok"}`}>{c.status === "healed" ? confidenceLabel(c.confidence, review) : "gave up"}</span></td>
                  <td title={c.note}>{c.old_examples[0] ?? ""} → {c.new_examples[0] ?? "–"}{c.note && <span className="muted"> ({c.note})</span>}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {heal.sample_rows && heal.sample_rows.length > 0 && (
        <>
          <div className="muted" style={{ marginTop: 8 }}>Sample rows with the proposed selectors:</div>
          <RowsTable recipe={sample} rows={heal.sample_rows.map((row) => ({ source: "", row }))} withSource={false} />
        </>
      )}
      <div className="notice-acts">
        <button className="btn pri sm" disabled={!fixable.some((c) => accepted.has(c.field))} onClick={onAccept}>Accept selected</button>
        <button className="btn ghost sm" onClick={onReject}>{fixable.length ? "Reject" : "Dismiss"}</button>
        <span className="muted">Nothing is saved until you accept. Repairs below {Math.round(review * 100)}% confidence start unchecked.</span>
      </div>
    </section>
  );
}

export function RecipeView({ recipe, draft, candidates, initialPreview, onChange, onSave, onDiscard, onPickItem, onToast }: {
  recipe: Recipe; draft: boolean; candidates?: RecipeSuggestion["candidates"]; initialPreview?: RecipeRun;
  onChange: (r: Recipe) => void; onSave?: () => void; onDiscard?: () => void; onPickItem?: (selector: string) => void; onToast: (t: string) => void;
}) {
  const startUrl = recipe.url.replace("{page}", "1");
  const [urlsText, setUrlsText] = useState(startUrl);
  const [runs, setRuns] = useState<UrlRun[]>([]);
  const [running, setRunning] = useState(false);
  const [heal, setHeal] = useState<RecipeHeal | null>(null);
  const [healing, setHealing] = useState(false);
  const [healUrl, setHealUrl] = useState("");
  const [accepted, setAccepted] = useState<Set<string>>(new Set());
  const [err, setErr] = useState<string | null>(null);
  const [preview, setPreview] = useState<RecipeRun | null>(initialPreview ?? null);
  const [previewing, setPreviewing] = useState(false);
  const recipeRef = useRef(recipe);
  recipeRef.current = recipe;

  const urls = parseUrls(urlsText);
  const withSource = runs.length > 1;
  const sourced: SourcedRow[] = useMemo(() => runs.flatMap((r) => (r.run ? r.run.rows.map((row) => ({ source: r.url, row })) : [])), [runs]);
  const shown: SourcedRow[] = draft ? (preview?.rows ?? []).map((row) => ({ source: startUrl, row })) : sourced;
  const unhealthy = runs.find((r) => r.run && !r.run.health.healthy);

  // Live preview while editing a draft: one page, reusing the page that was just fetched.
  const key = JSON.stringify([recipe.item, recipe.mode, recipe.fields.map((f) => [f.name, f.selector, f.extract, f.multiple])]);
  const first = useRef(true);
  useEffect(() => {
    if (!draft) return;
    if (first.current) { first.current = false; return; }
    const r = recipeRef.current;
    if (r.fields.some((f) => selectorProblem(f.selector)) || (r.mode === "list" && selectorProblem(r.item ?? ""))) return;
    let live = true;
    const t = setTimeout(async () => {
      setPreviewing(true);
      try { const out = await runRecipe(r, { url: startUrl, preview: true }); if (live) { setPreview(out); setErr(null); } }
      catch (e) { if (live) setErr(describeError(e).text); }
      finally { if (live) setPreviewing(false); }
    }, 700);
    return () => { live = false; clearTimeout(t); };
  }, [key, draft, startUrl]);

  const setField = (i: number, patch: Partial<Recipe["fields"][0]>) =>
    onChange({ ...recipe, fields: recipe.fields.map((f, j) => (j === i ? { ...f, ...patch } : f)) });

  const doRun = async (r: Recipe = recipe) => {
    const list = urls.length ? urls : startUrl ? [startUrl] : [];
    if (!list.length) { setErr("Enter at least one http(s) URL."); return; }
    setRunning(true); setErr(null); setHeal(null); setRuns([]);
    const out: UrlRun[] = [];
    let current = r;
    for (const u of list) {
      try {
        const run = await runRecipe(current, { url: u });
        out.push({ url: u, run });
        if (run.baseline && !draft) { current = applyBaseline(current, run.baseline); }
      } catch (e) { out.push({ url: u, error: describeError(e).text }); }
      setRuns([...out]);
    }
    if (current !== r) onChange(current);
    setRunning(false);
  };

  const doHeal = async () => {
    if (!unhealthy) return;
    setHealing(true); setErr(null); setHealUrl(unhealthy.url);
    try {
      const h = await healRecipe(recipe, unhealthy.url);
      setHeal(h);
      setAccepted(new Set(h.changes.filter((c) => c.status === "healed" && !c.needs_review).map((c) => c.field)));
    } catch (e) { setErr(describeError(e).text); }
    finally { setHealing(false); }
  };

  const accept = () => {
    if (!heal?.proposed) return;
    const next = acceptHeal(recipe, heal.proposed, heal.changes, accepted);
    onChange(next); setHeal(null);
    onToast("Repair accepted. Run again to check it.");
    doRun(next);
  };

  const problems = recipe.fields.map((f) => selectorProblem(f.selector));
  const fieldRows = recipe.fields;
  return (
    <div className="doc">
      <div className="tabs">
        <span className="tab on">{draft ? "New recipe" : "Recipe"}</span>
        <div className="acts">
          {draft && onDiscard && <button className="btn ghost sm" onClick={onDiscard}>Discard</button>}
          {draft && onSave && <button className="btn pri sm" disabled={problems.some(Boolean)} onClick={onSave}>Save to session</button>}
          <ExportMenu options={[
            { label: "Rows (.csv)", run: () => saveAs(`${recipe.name}-rows`, "csv", rowsCsv(recipe, shown, withSource)), disabled: !shown.length },
            { label: "Rows (.jsonl)", run: () => saveAs(`${recipe.name}-rows`, "jsonl", rowsJsonl(shown, withSource)), disabled: !shown.length },
            { label: "Recipe file (.recipe.json)", run: () => downloadText(recipeFilename(recipe), recipeFile(recipe)) },
          ]} />
        </div>
      </div>
      <div className="doc-body">
        <div className="crawl-row" style={{ marginBottom: 10 }}>
          <label className="grow">Name
            <input value={recipe.name} maxLength={100} onChange={(e) => onChange({ ...recipe, name: e.target.value || "Recipe" })} aria-label="Recipe name" />
          </label>
          <label className="grow">Start URL (use <span className="mono">{"{page}"}</span> for numbered pages)
            <input value={recipe.url} maxLength={2048} onChange={(e) => onChange({ ...recipe, url: e.target.value })} aria-label="Start URL" spellCheck={false} />
          </label>
        </div>
        <div className="crawl-row" style={{ marginBottom: 10 }}>
          <label className="grow">Description
            <input value={recipe.description} maxLength={500} onChange={(e) => onChange({ ...recipe, description: e.target.value })} aria-label="Description" />
          </label>
        </div>
        <div className="crawl-row" style={{ marginBottom: 6 }}>
          {recipe.mode === "list" ? (
            <label className="grow">Item container (one per row)
              <input className="mono" value={recipe.item ?? ""} maxLength={MAX_SELECTOR} onChange={(e) => onChange({ ...recipe, item: e.target.value })} aria-label="Item selector" spellCheck={false} />
            </label>
          ) : <span className="muted grow">Single page: one row per page.</span>}
          {draft && candidates && candidates.length > 1 && recipe.mode === "list" && onPickItem && (
            <label>Other repeated blocks
              <select value="" onChange={(e) => e.target.value && onPickItem(e.target.value)} aria-label="Other candidates">
                <option value="">{candidates.length} candidates…</option>
                {candidates.map((c) => <option key={c.selector} value={c.selector}>{c.selector} ({c.count})</option>)}
              </select>
            </label>
          )}
          <label className="grow">Next-page link (optional)
            <input className="mono" value={recipe.next ?? ""} maxLength={MAX_SELECTOR} onChange={(e) => onChange({ ...recipe, next: e.target.value || null })} aria-label="Next selector" spellCheck={false} placeholder="li.next > a" />
          </label>
          <label>Pages
            <input type="number" min={1} max={MAX_PAGES} value={recipe.max_pages} onChange={(e) => onChange({ ...recipe, max_pages: Math.min(MAX_PAGES, Math.max(1, Number(e.target.value) || 1)) })} aria-label="Max pages" />
          </label>
          <label>Max items
            <input type="number" min={1} max={MAX_ITEMS} value={recipe.max_items} onChange={(e) => onChange({ ...recipe, max_items: Math.min(MAX_ITEMS, Math.max(1, Number(e.target.value) || 1)) })} aria-label="Max items" />
          </label>
        </div>

        <h5 className="sect">Fields</h5>
        <div className="tbl-wrap" style={{ maxHeight: "none" }}>
          <table className="tbl rc-fields" aria-label="Fields">
            <thead><tr><th>name</th><th>selector (relative to the item)</th><th>extract</th><th>many</th><th>required</th><th>example</th><th /></tr></thead>
            <tbody>
              {fieldRows.map((f, i) => (
                <tr key={i}>
                  <td><input value={f.name} maxLength={60} aria-label={`Name of field ${i + 1}`} onChange={(e) => setField(i, { name: uniqueName(recipe, e.target.value, i) })} /></td>
                  <td>
                    <input className="mono" value={f.selector} maxLength={MAX_SELECTOR} spellCheck={false} aria-label={`Selector of ${f.name}`} aria-invalid={!!problems[i]} onChange={(e) => setField(i, { selector: e.target.value })} />
                    {problems[i] && <div className="muted bad">{problems[i]}</div>}
                  </td>
                  <td>
                    <select value={EXTRACT_CHOICES.some((c) => c.value === f.extract) ? f.extract : "custom"} aria-label={`Extract of ${f.name}`} onChange={(e) => e.target.value !== "custom" && setField(i, { extract: e.target.value })}>
                      {EXTRACT_CHOICES.map((c) => <option key={c.value} value={c.value}>{c.label}</option>)}
                      {!EXTRACT_CHOICES.some((c) => c.value === f.extract) && <option value="custom">{f.extract}</option>}
                    </select>
                  </td>
                  <td><input type="checkbox" checked={f.multiple} aria-label={`${f.name} can have many values`} onChange={(e) => setField(i, { multiple: e.target.checked })} /></td>
                  <td><input type="checkbox" checked={f.required} aria-label={`${f.name} is required`} onChange={(e) => setField(i, { required: e.target.checked })} /></td>
                  <td className="muted" title={f.examples[0]}>{f.examples[0] ?? ""}</td>
                  <td><button className="btn ghost sm" aria-label={`Remove ${f.name}`} disabled={recipe.fields.length <= 1} onClick={() => onChange({ ...recipe, fields: recipe.fields.filter((_, j) => j !== i) })}><Icon name="x" /></button></td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        <div className="notice-acts">
          <button className="btn sm" disabled={recipe.fields.length >= MAX_FIELDS} onClick={() => onChange({ ...recipe, fields: [...recipe.fields, newField(recipe)] })}>Add field</button>
          <span className="muted">{recipe.fields.length} of {MAX_FIELDS} fields. Selectors are CSS only and are never run in your browser.</span>
        </div>

        {draft ? (
          <>
            <h5 className="sect">Preview {previewing && <span className="busy"><Loader size={14} /> updating…</span>}</h5>
            {err && <div className="notice err" role="alert">{err}</div>}
            {preview && preview.health.items === 0 && recipe.mode === "list" && <div className="notice">The item selector matches nothing on this page.</div>}
            {preview?.warnings.map((w, i) => <div className="notice" key={i}>{w}</div>)}
            {preview && <div className="muted">{preview.rows.length} rows from {preview.item_count} items on the first page.</div>}
            <RowsTable recipe={recipe} rows={shown} withSource={false} />
          </>
        ) : (
          <>
            <h5 className="sect">Run</h5>
            <label className="rc-urls">URLs to run on (one per line, up to {MAX_URLS})
              <textarea value={urlsText} onChange={(e) => setUrlsText(e.target.value)} rows={Math.min(6, Math.max(2, urls.length + 1))} spellCheck={false} aria-label="URLs to run on" />
            </label>
            <div className="notice-acts">
              <button className="btn pri sm" disabled={running || healing} onClick={() => doRun()}>{running ? "Running…" : `Run on ${urls.length || 1} URL${urls.length > 1 ? "s" : ""}`}</button>
              {running && <span className="busy"><Loader size={16} />Reading politely, about one request a second…</span>}
              <span className="muted">Up to {recipe.max_pages} page{recipe.max_pages > 1 ? "s" : ""} per URL. Rows stay in this tab; only the last good example values are saved with the recipe.</span>
            </div>
            {err && <div className="notice err" role="alert">{err}</div>}
            {runs.map((r) => (
              <div key={r.url} className="rc-run">
                <div className="row" style={{ alignItems: "center" }}>
                  <span className={`pill${r.error || (r.run && !r.run.health.healthy) ? " warn" : " ok"}`}>{r.error ? "failed" : r.run?.health.healthy ? "healthy" : "layout changed"}</span>
                  <div className="a"><div className="u">{r.url}</div>{r.run && <div className="muted">{r.run.rows.length} rows from {r.run.pages.length} page{r.run.pages.length > 1 ? "s" : ""}</div>}</div>
                </div>
                {r.error && <div className="notice err">{r.error}</div>}
                {r.run?.warnings.map((w, i) => <div className="notice" key={i}>{w}</div>)}
              </div>
            ))}
            {unhealthy?.run && !heal && (
              <div className="notice err rc-changed" role="alert">
                <b>The layout has changed.</b> This recipe no longer matches the page the way it used to.
                <ul>{unhealthy.run.health.reasons.map((x, i) => <li key={i}>{x}</li>)}</ul>
                <div className="notice-acts">
                  <button className="btn pri sm" disabled={healing} onClick={doHeal}>{healing ? "Looking for the new layout…" : "Heal"}</button>
                  <span className="muted">Heal searches the page as it is now for replacement selectors. No AI is involved, and nothing changes until you accept.</span>
                </div>
              </div>
            )}
            {heal && <HealPanel heal={heal} accepted={accepted} setAccepted={setAccepted} recipe={recipe} onAccept={accept} onReject={() => setHeal(null)} />}
            {heal && <div className="muted">Checked against {healUrl}.</div>}
            {runs.filter((r) => r.run).map((r) => (
              <details key={r.url} className="rc-health" open={!r.run!.health.healthy}>
                <summary>Health report · {r.url}</summary>
                <HealthTable run={r.run!} />
              </details>
            ))}
            {sourced.length > 0 && <><h5 className="sect">Rows</h5><RowsTable recipe={recipe} rows={sourced} withSource={withSource} /></>}
            {recipe.history.length > 0 && (
              <>
                <h5 className="sect">Repair history</h5>
                <div className="rows">
                  {recipe.history.slice().reverse().map((h, i) => (
                    <div className="row" key={i}><span className="pill mono">{h.field}</span><div className="a"><div className="mono rc-old">{h.old}</div><div className="mono rc-new">{h.new}</div></div><span className="muted">{pct(h.confidence)} · {h.at.slice(0, 10)}</span></div>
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
