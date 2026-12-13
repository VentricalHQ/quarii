import { fillPath } from "./endpoints";
import type { Recipe, RecipeHeal, RecipeRun, RecipeSuggestion, BackendName, EndpointRequest, EndpointResult, FetchResult, Finding, LlmStatus, ResearchAnswer, ResearchSource, OpenApiDoc, SearchEndpoint, SearchResponse } from "./types";

export class ApiError extends Error {
  constructor(message: string, public status: number) {
    super(message);
  }
}

async function post<T>(path: string, body: unknown, signal?: AbortSignal): Promise<T> {
  let res: Response;
  try {
    res = await fetch(path, {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify(body),
      signal,
    });
  } catch (e) {
    if (e instanceof DOMException && e.name === "AbortError") throw new ApiError("Stopped.", 0);
    throw new ApiError("Could not reach the Quarri server.", 0);
  }
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new ApiError(typeof data.detail === "string" ? data.detail : res.statusText, res.status);
  return data as T;
}

/** Add https:// when the user typed a bare host. */
export function normalizeUrl(input: string): string {
  const t = input.trim();
  if (!t) return "";
  return /^[a-z][a-z0-9+.-]*:\/\//i.test(t) ? t : `https://${t}`;
}

export const fetchPage = (url: string) => post<FetchResult>("/api/fetch", { url });
export const discover = (url: string, observe = false) =>
  post<{ url: string; findings: Finding[] }>("/api/discover", { url, observe });
export const detectSearch = (url: string) =>
  post<{ endpoints: SearchEndpoint[] }>("/api/search/detect", { url });
export const runSearch = (template: string, query: string) =>
  post<SearchResponse>("/api/search", { template, query, max_pages: 2, max_results: 30 });
export interface CrawlRequestBody {
  seeds: string[]; scope: string; max_pages: number; max_depth: number; use_sitemap: boolean;
  include: string[]; exclude: string[];
}
export const startCrawl = (body: CrawlRequestBody) => post<{ id: string; state: string }>("/api/crawls", body);
export const cancelCrawl = (id: string) => post<{ ok: boolean }>(`/api/crawls/${id}/cancel`, {});
export const crawlEventsUrl = (id: string) => `/api/crawls/${id}/events`;
export const lookupArchive = (url: string) => post<{ snapshot_url: string; timestamp: string }>("/api/archive/lookup", { url });
export const extractHtml = (html: string, url?: string) => post<FetchResult>("/api/extract", { html, url: url || null });
export const runEndpoint = (r: EndpointRequest) =>
  post<EndpointResult>("/api/endpoint/run", {
    url: fillPath(r.url, r.params),
    method: r.method,
    params: r.params.filter((p) => p.in === "query" && p.name.trim() && p.value !== "").map((p) => [p.name, p.value]),
    body: r.method === "POST" && r.body ? r.body : null,
    headers: r.method === "POST" && r.body ? { "Content-Type": "application/json" } : {},
    allow_post: r.allowPost,
  });
export const loadOpenApi = (url: string) => post<OpenApiDoc>("/api/endpoint/openapi", { url });
export interface ResearchRun {
  topic: string; started: string; elapsed_s: number; providers: string[]; warnings: string[]; sources: ResearchSource[];
}
export const runResearch = (body: { topic: string; providers: string[]; domains: string[]; max_sources: number; fetch: boolean }, signal?: AbortSignal) =>
  post<ResearchRun>("/api/research", body, signal);
export const researchProviders = () => fetch("/api/research/providers").then((r) => r.json() as Promise<{ wikipedia: boolean; searxng: boolean; site: boolean }>);
export const llmStatus = () => fetch("/api/llm/status").then((r) => r.json() as Promise<LlmStatus>);
export const analyze = (instruction: string, sources: { id: string; title: string; url: string; text: string }[],
  choice?: { backend: BackendName; model?: string }) =>
  post<Omit<ResearchAnswer, "instruction" | "created">>("/api/llm/analyze", { instruction, sources, ...(choice ?? {}) });
export const suggestRecipe = (url: string, item?: string) => post<RecipeSuggestion>("/api/recipes/suggest", { url, item: item || null });
export const runRecipe = (recipe: Recipe, opts: { url?: string; maxPages?: number; preview?: boolean } = {}) =>
  post<RecipeRun>("/api/recipes/run", { recipe, url: opts.url || null, max_pages: opts.maxPages ?? null, preview: !!opts.preview });
export const healRecipe = (recipe: Recipe, url?: string) => post<RecipeHeal>("/api/recipes/heal", { recipe, url: url || null });
export const imageSrc = (url: string) => `/api/image?url=${encodeURIComponent(url)}`;
export const downloadUrl = (url: string) => `/api/download?url=${encodeURIComponent(url)}`;

/** Human message for an API error, with the robots.txt case called out. */
export function describeError(e: unknown): { text: string; robots: boolean } {
  if (e instanceof ApiError) {
    if (e.status === 403 && /robots/i.test(e.message)) return { text: "Blocked by robots.txt", robots: true };
    return { text: e.message, robots: false };
  }
  return { text: "Something went wrong.", robots: false };
}
