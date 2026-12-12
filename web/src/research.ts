import { toCsv } from "./export";
import type { AnalyzedSource, BackendName, BackendStatus, LlmStatus, ResearchAnswer, ResearchRecord, ResearchSource } from "./types";

export const MAX_RESEARCH_SOURCES = 20;
export const MAX_DOMAINS = 5;

export const STATUS_LABEL: Record<ResearchSource["fetch"]["status"], string> = {
  ok: "read", bot_check: "bot check", robots: "robots.txt disallows", blocked: "blocked", error: "failed",
  http_error: "HTTP error", not_a_page: "not a web page", skipped: "skipped (time)", not_fetched: "not fetched",
};

export const providerLabel = (p: string) => (p === "wikipedia" ? "Wikipedia" : p === "searxng" ? "SearXNG" : p.startsWith("site:") ? p.slice(5) : p);

/** Sources the model may read: fetched, readable pages with some text. */
export const readable = (s: ResearchSource) => s.fetch.status === "ok" && !!s.result?.page?.text?.trim();

/** Body for /api/llm/analyze: the chosen sources that have text. */
export function analyzeSources(r: ResearchRecord, selected: Set<string>) {
  return r.sources.filter((s) => selected.has(s.id) && readable(s)).map((s) => ({
    id: s.id, title: s.result?.page?.title || s.title, url: s.fetch.final_url || s.url, text: s.result!.page!.text,
  }));
}

export const CLAUDE_MODELS = ["sonnet", "haiku"] as const;
export const BACKEND_LABEL: Record<BackendName, string> = { ollama: "Ollama (local)", "claude-cli": "Claude CLI" };

/** Per-backend status, tolerating an older server that only reports Ollama. */
export function backendStatuses(s: LlmStatus | null): Record<BackendName, BackendStatus> | null {
  if (!s) return null;
  if (s.backends) return s.backends;
  return {
    ollama: { backend: "ollama", model: s.model, available: s.reachable && s.model_available, models: s.models, help: s.help },
    "claude-cli": { backend: "claude-cli", model: "sonnet", available: false, models: [...CLAUDE_MODELS], help: "" },
  };
}

/** The backend to preselect: the server default if it is available, else any available one, else the default. */
export function pickBackend(s: LlmStatus | null): BackendName {
  const b = backendStatuses(s);
  const def: BackendName = s?.default ?? "ollama";
  if (!b || b[def].available) return def;
  const other: BackendName = def === "ollama" ? "claude-cli" : "ollama";
  return b[other].available ? other : def;
}

/** Only the two allowed Claude aliases are ever offered or sent. */
export const claudeModel = (m: string | undefined): (typeof CLAUDE_MODELS)[number] =>
  (CLAUDE_MODELS as readonly string[]).includes(m ?? "") ? (m as (typeof CLAUDE_MODELS)[number]) : "sonnet";

/** What wrote an answer, for the line under it and for exports. */
export function answerAuthor(a: Pick<ResearchAnswer, "backend" | "model">): string {
  return a.backend === "claude-cli" ? `Claude (${a.model}) through your Claude account` : `local model ${a.model}`;
}

export type Piece = { text: string } | { cite: string };

/** Split an answer into text and [S#] citations. Only ids in `known` become citations. */
export function splitCitations(answer: string, known: Set<string>): Piece[] {
  const out: Piece[] = [];
  let last = 0;
  for (const m of answer.matchAll(/\[(S\d+)\]/g)) {
    if (!known.has(m[1])) continue;
    if (m.index! > last) out.push({ text: answer.slice(last, m.index) });
    out.push({ cite: m[1] });
    last = m.index! + m[0].length;
  }
  if (last < answer.length) out.push({ text: answer.slice(last) });
  return out;
}

export const defaultSelection = (r: ResearchRecord) => new Set(r.sources.filter(readable).map((s) => s.id));

export function parseDomains(raw: string): string[] {
  return raw.split(/[\s,]+/).map((d) => d.trim().replace(/^https?:\/\//i, "").replace(/\/.*$/, "")).filter(Boolean).slice(0, MAX_DOMAINS);
}

// ---- exports ----
export const researchSourcesCsv = (r: ResearchRecord) =>
  toCsv(["id", "title", "url", "final_url", "provider", "query", "rank", "found_at", "fetch_status", "http_status", "fetched_at", "snippet"],
    r.sources.map((s) => [s.id, s.title, s.url, s.fetch.final_url, s.provenance.provider, s.provenance.query, s.provenance.rank,
      s.provenance.found_at, s.fetch.status, s.fetch.http_status, s.fetch.fetched_at, s.snippet]));

const oneLine = (s: string) => s.replace(/\s+/g, " ").trim();

/** A Markdown report: the answers (citations kept as [S#]) followed by the sources with provenance. */
export function researchMarkdown(r: ResearchRecord): string {
  const out = [`# Research: ${oneLine(r.topic)}`, "", `Run ${r.started} · ${r.sources.length} sources · providers: ${r.providers.join(", ") || "none"}`, ""];
  for (const a of r.answers) {
    out.push(`## ${oneLine(a.instruction)}`, "", a.answer.trim(), "", `_Written by ${answerAuthor(a)} from ${a.sources.filter((s) => s.used).length} sources. Check it against the sources below._`, "");
  }
  out.push("## Sources", "");
  for (const s of r.sources) {
    const src = s.provenance;
    out.push(`- **[${s.id}]** [${oneLine(s.title) || s.url}](${s.url})`);
    out.push(`  - Found by ${providerLabel(src.provider)}, rank ${src.rank}, query "${oneLine(src.query)}" at ${src.found_at}`);
    out.push(`  - Fetch: ${STATUS_LABEL[s.fetch.status]}${s.fetch.http_status ? ` (HTTP ${s.fetch.http_status})` : ""}${s.fetch.fetched_at ? ` at ${s.fetch.fetched_at}` : ""}`);
    if (s.snippet) out.push(`  - ${oneLine(s.snippet)}`);
  }
  out.push("");
  return out.join("\n");
}

export const answerSources = (a: ResearchAnswer): AnalyzedSource[] => a.sources.filter((s) => s.used);
