import { useEffect, useRef, useState } from "react";
import { Icon } from "../Icon";
import { analyze, describeError, llmStatus, researchProviders } from "../api";
import { Loader } from "./Logo";
import { ExportMenu, saveAs } from "./ExportMenu";
import {
  BACKEND_LABEL, CLAUDE_MODELS, MAX_RESEARCH_SOURCES, STATUS_LABEL, analyzeSources, answerAuthor, backendStatuses,
  claudeModel, defaultSelection, parseDomains, pickBackend, providerLabel, readable,
  researchMarkdown, researchSourcesCsv, splitCitations,
} from "../research";
import type { BackendName, Item, LlmStatus, ResearchAnswer, ResearchRecord, ResearchSource } from "../types";

export interface ResearchSpec { topic: string; providers: string[]; domains: string[]; max_sources: number; fetch: boolean }

export function ResearchPanel({ running, elapsed, onStart, onStop, onClose }: {
  running: boolean; elapsed: number; onStart: (s: ResearchSpec) => void; onStop: () => void; onClose: () => void;
}) {
  const [topic, setTopic] = useState("");
  const [wiki, setWiki] = useState(true);
  const [site, setSite] = useState(false);
  const [searx, setSearx] = useState(false);
  const [domains, setDomains] = useState("");
  const [max, setMax] = useState(8);
  const [fetchPages, setFetchPages] = useState(true);
  const [avail, setAvail] = useState<{ searxng: boolean } | null>(null);
  useEffect(() => { researchProviders().then(setAvail).catch(() => setAvail({ searxng: false })); }, []);

  const doms = parseDomains(domains);
  const providers = [wiki && "wikipedia", site && "site", searx && "searxng"].filter(Boolean) as string[];
  const ok = topic.trim().length >= 2 && providers.length > 0 && (!site || doms.length > 0);
  const submit = (e: React.FormEvent) => {
    e.preventDefault();
    if (ok && !running) onStart({ topic: topic.trim(), providers, domains: site ? doms : [], max_sources: max, fetch: fetchPages });
  };
  return (
    <form className="crawl-panel" onSubmit={submit} aria-label="Research options">
      <div className="crawl-row">
        <label className="grow">Topic
          <input value={topic} onChange={(e) => setTopic(e.target.value)} placeholder="e.g. granite countertops" spellCheck={false} aria-label="Research topic" autoFocus />
        </label>
        <label>Sources
          <input type="number" min={1} max={MAX_RESEARCH_SOURCES} value={max} onChange={(e) => setMax(Math.min(MAX_RESEARCH_SOURCES, Math.max(1, Number(e.target.value) || 1)))} />
        </label>
        <label className="check"><input type="checkbox" checked={fetchPages} onChange={(e) => setFetchPages(e.target.checked)} />Read the pages</label>
      </div>
      <div className="crawl-row">
        <label className="check"><input type="checkbox" checked={wiki} onChange={(e) => setWiki(e.target.checked)} />Wikipedia</label>
        <label className="check"><input type="checkbox" checked={site} onChange={(e) => setSite(e.target.checked)} />Search these sites</label>
        <label className="check" title={avail?.searxng ? undefined : "Not configured: the operator sets QUARRI_SEARXNG_URL"}>
          <input type="checkbox" checked={searx} disabled={!avail?.searxng} onChange={(e) => setSearx(e.target.checked)} />SearXNG{avail && !avail.searxng ? " (not configured)" : ""}
        </label>
        {site && (
          <label className="grow">Domains (up to 5, their own search is used)
            <input value={domains} onChange={(e) => setDomains(e.target.value)} placeholder="quotes.toscrape.com, books.toscrape.com" spellCheck={false} aria-label="Site domains" />
          </label>
        )}
      </div>
      <div className="crawl-row">
        <span className="muted grow">
          {running
            ? <span className="busy"><Loader size={16} />Finding sources and reading pages politely… {elapsed}s of at most 60s</span>
            : "Public sources only. robots.txt respected, about one request a second per site. Bot-check pages are reported, never bypassed."}
        </span>
        <button type="button" className="btn ghost sm" onClick={onClose}>Close</button>
        {running
          ? <button type="button" className="btn out sm" onClick={onStop}>Stop</button>
          : <button className="btn pri sm" disabled={!ok}>Run research</button>}
      </div>
    </form>
  );
}

const STATUS_CLASS = (s: ResearchSource) => (s.fetch.status === "ok" ? "" : s.fetch.status === "not_fetched" ? "" : " warn");

function Answer({ a, known, onJump }: { a: ResearchAnswer; known: Set<string>; onJump: (id: string) => void }) {
  return (
    <div className="answer">
      <div className="q">{a.instruction}</div>
      {a.answer.split(/\n{2,}/).map((para, i) => (
        <p key={i}>{splitCitations(para, known).map((p, j) => "cite" in p
          ? <button key={j} type="button" className="cite" onClick={() => onJump(p.cite)} title={`Go to source ${p.cite}`}>{p.cite}</button>
          : <span key={j}>{p.text}</span>)}</p>
      ))}
      <div className="muted">Written by {answerAuthor(a)} from {a.sources.filter((s) => s.used).length} sources
        {a.sources.some((s) => s.truncated) && ", long pages were shortened"}. It can be wrong: check the cited sources.
        {a.unknown_citations.length > 0 && ` It also cited ${a.unknown_citations.join(", ")}, which were not provided.`}</div>
    </div>
  );
}

export function ResearchView({ item, onChange, onOpen }: {
  item: Item; onChange: (r: ResearchRecord) => void; onOpen: (s: ResearchSource) => void;
}) {
  const r = item.research!;
  const [selected, setSelected] = useState<Set<string>>(() => defaultSelection(r));
  const [instruction, setInstruction] = useState("Summarise what these sources say about the topic, and note where they disagree.");
  const [llm, setLlm] = useState<LlmStatus | null>(null);
  const [backend, setBackend] = useState<BackendName>("ollama");
  const [cModel, setCModel] = useState<(typeof CLAUDE_MODELS)[number]>("sonnet");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [flash, setFlash] = useState<string | null>(null);
  const listRef = useRef<HTMLDivElement | null>(null);
  const known = new Set(r.sources.map((s) => s.id));
  const usable = analyzeSources(r, selected);

  useEffect(() => {
    llmStatus().then((st) => {
      setLlm(st); setBackend(pickBackend(st));
      setCModel(claudeModel(st.backends?.["claude-cli"].model));
    }).catch(() => setLlm(null));
  }, []);
  const statuses = backendStatuses(llm);
  const current = statuses?.[backend] ?? null;
  const claude = backend === "claude-cli";

  const jump = (id: string) => {
    setFlash(id);
    listRef.current?.querySelector(`[data-source="${id}"]`)?.scrollIntoView({ block: "center", behavior: "smooth" });
    setTimeout(() => setFlash(null), 1600);
  };
  const toggle = (id: string) => setSelected((s) => { const n = new Set(s); if (n.has(id)) n.delete(id); else n.add(id); return n; });

  const run = async (e: React.FormEvent) => {
    e.preventDefault();
    setBusy(true); setErr(null);
    try {
      const out = await analyze(instruction.trim(), usable, { backend, model: claude ? cModel : undefined });
      onChange({ ...r, answers: [...r.answers, { ...out, instruction: instruction.trim(), created: Date.now() }] });
    } catch (x) { setErr(describeError(x).text); }
    finally { setBusy(false); }
  };

  const counts = r.sources.reduce<Record<string, number>>((m, s) => ({ ...m, [s.fetch.status]: (m[s.fetch.status] ?? 0) + 1 }), {});
  const flagged = counts.bot_check ?? 0;

  return (
    <div className="doc">
      <div className="tabs">
        <span className="tab on">Research</span>
        <div className="acts">
          <ExportMenu options={[
            { label: "Report with sources and answers (.md)", run: () => saveAs(`research-${item.title}`, "md", researchMarkdown(r)) },
            { label: "Sources with provenance (.csv)", run: () => saveAs(`research-${item.title}-sources`, "csv", researchSourcesCsv(r)), disabled: !r.sources.length },
          ]} />
        </div>
      </div>
      <div className="doc-body">
        <h4>{r.topic}</h4>
        <div className="by">{r.sources.length} sources from {r.providers.map(providerLabel).join(", ")} · {r.elapsed_s}s · {r.started.slice(0, 16).replace("T", " ")} UTC</div>
        {r.warnings.map((w, i) => <div className="notice" key={i}>{w}</div>)}
        {flagged > 0 && <div className="notice">{flagged} {flagged === 1 ? "page is" : "pages are"} behind a bot check. Quarri does not get past those, so they were not read. Open the site in your own browser, save the page, and use Import.</div>}

        <h5 className="sect">Sources</h5>
        <div className="rows" ref={listRef}>
          {r.sources.length === 0 && <p className="muted">No sources were found for that topic.</p>}
          {r.sources.map((s) => (
            <div className={`row src${flash === s.id ? " flash" : ""}`} key={s.id} data-source={s.id} style={{ alignItems: "center" }}>
              <input type="checkbox" aria-label={`Use ${s.id} for analysis`} checked={selected.has(s.id)} disabled={!readable(s)} onChange={() => toggle(s.id)} />
              <span className="pill ext mono">{s.id}</span>
              <div className="a">
                <div className="t">{s.title || s.url}</div>
                <div className="u">{s.fetch.final_url || s.url}</div>
                {s.snippet && <div className="muted" style={{ fontSize: 12.5, margin: "2px 0" }}>{s.snippet}</div>}
              </div>
              <span className="pill" title={`Query: ${s.provenance.query}`}>{providerLabel(s.provenance.provider)} #{s.provenance.rank}</span>
              <span className={`pill${STATUS_CLASS(s)}`} title={s.fetch.detail || undefined}>{STATUS_LABEL[s.fetch.status]}</span>
              <button className="btn ghost sm" disabled={!s.result?.page} onClick={() => onOpen(s)}><Icon name="arrow" />Open</button>
            </div>
          ))}
        </div>

        <h5 className="sect">Analyze</h5>
        <div className="crawl-row" style={{ marginBottom: 6 }}>
          <label>Model
            <select value={backend} onChange={(e) => setBackend(e.target.value as BackendName)} aria-label="Analysis backend">
              {(["ollama", "claude-cli"] as BackendName[]).map((b) => (
                <option key={b} value={b}>{BACKEND_LABEL[b]}{statuses && !statuses[b].available ? " (unavailable)" : ""}{llm?.default === b ? " · default" : ""}</option>
              ))}
            </select>
          </label>
          {claude && (
            <label>Claude model
              <select value={cModel} onChange={(e) => setCModel(claudeModel(e.target.value))} aria-label="Claude model">
                {CLAUDE_MODELS.map((m) => <option key={m} value={m}>{m === "sonnet" ? "Sonnet" : "Haiku"}</option>)}
              </select>
            </label>
          )}
        </div>
        {llm && !claude && !llm.reachable && (
          <div className="notice" role="note">
            <b>No local model is running.</b> Quarri can summarise these sources with a model on your own computer, so nothing leaves it.
            Install Ollama from ollama.com, run <span className="mono">ollama pull {llm.model}</span>, and keep it running, then reload this page.
            If it uses another address or model, set <span className="mono">QUARRI_OLLAMA_URL</span> / <span className="mono">QUARRI_OLLAMA_MODEL</span> before starting Quarri.
          </div>
        )}
        {llm && !claude && llm.reachable && !llm.model_available && (
          <div className="notice" role="note">Ollama is running but does not have <span className="mono">{llm.model}</span>. Run <span className="mono">ollama pull {llm.model}</span> (installed: {llm.models.join(", ") || "none"}).</div>
        )}
        {claude && current && !current.available && (
          <div className="notice" role="note">
            <b>Claude CLI was not found on this computer.</b> Install Claude Code and sign in (run <span className="mono">claude</span> once), or set <span className="mono">ANTHROPIC_API_KEY</span> in
            the environment Quarri is started from, then reload this page. A different location can be set with <span className="mono">QUARRI_CLAUDE_BIN</span>.
          </div>
        )}
        {claude && current?.available && current.logged_in === false && (
          <div className="notice" role="note">Claude Code is installed but does not look signed in. Run <span className="mono">claude</span> and sign in, or set <span className="mono">ANTHROPIC_API_KEY</span> in the environment Quarri is started from.</div>
        )}
        <div className="muted" role="note" style={{ marginBottom: 6 }}>
          {claude
            ? "Choosing Claude CLI sends the text of the selected sources to Anthropic through your Claude account. Claude runs with all tools turned off and sees nothing else on this computer."
            : "Ollama runs on this computer: the selected sources' text stays local."}
        </div>
        <form className="analyze" onSubmit={run}>
          <input value={instruction} onChange={(e) => setInstruction(e.target.value)} aria-label="Instruction for the model" spellCheck />
          <button className="btn pri sm" disabled={busy || !usable.length || instruction.trim().length < 3 || (current !== null && !current.available)}>
            {busy ? "Thinking…" : claude ? `Analyze with Claude (${cModel})` : "Analyze with local model"}
          </button>
        </form>
        <div className="muted">{usable.length} of {r.sources.length} sources selected. Page text is passed as untrusted data, about 6,000 characters each and 24,000 in total.</div>
        {err && <div className="notice err" role="alert">{err}</div>}
        {r.answers.map((a) => <Answer key={a.created} a={a} known={known} onJump={jump} />)}
      </div>
    </div>
  );
}
