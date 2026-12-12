export interface Heading { level: number; text: string }
export interface LinkInfo { url: string; text: string; internal: boolean }
export interface ImageInfo { url: string; alt: string }
export interface FeedInfo { url: string; title: string; type: string }

export interface MediaInfo {
  url: string;
  kind: "video" | "audio" | "hls" | "dash" | "embed";
  mime?: string;
  title?: string;
  source?: string;
}

export interface PageData {
  title: string | null;
  description: string | null;
  canonical: string | null;
  language: string | null;
  author: string | null;
  published: string | null;
  text: string;
  headings: Heading[];
  links: LinkInfo[];
  images: ImageInfo[];
  tables: string[][][];
  json_ld: unknown[];
  embedded_state: Record<string, unknown>;
  feeds?: FeedInfo[];
  media?: MediaInfo[];
}

export interface ApiCall { url: string; method: string; status: number; content_type: string; bytes: number; sample: string }

export interface FetchResult {
  url: string;
  final_url: string;
  status: number;
  content_type: string;
  truncated: boolean;
  redirects: string[];
  elapsed_ms: number;
  bytes: number;
  method: "static" | "browser" | "imported";
  challenge?: string;
  render_reason?: string;
  api_calls?: ApiCall[];
  warning?: string;
  page?: PageData;
  text?: string;
}

export interface Finding { kind: string; url: string | null; label: string; note: string }

export interface SearchEndpoint { template: string; source: string; label: string }
export interface SearchResultItem { url: string; title: string; snippet: string; page: number }
export interface SearchResponse {
  search_url: string;
  results: SearchResultItem[];
  pages: { url: string; found: number; method: string }[];
  warnings: string[];
}

export interface Item {
  id: string;
  kind: "page" | "discovery" | "media" | "crawl" | "endpoint" | "research";
  created: number;
  url: string;
  host: string;
  title: string;
  exported: boolean;
  fetch?: FetchResult;
  findings?: Finding[];
  media?: MediaInfo;
  crawl?: CrawlRecord;
  endpoint?: EndpointRecord;
  research?: ResearchRecord;
}

export interface CrawlSpecUI {
  seed: string;
  scope: "host" | "domain" | "prefix";
  max_pages: number;
  max_depth: number;
  use_sitemap: boolean;
  include: string[];
  exclude: string[];
}
export interface CrawledPage {
  url: string; final_url: string; status: number; depth: number; rendered: boolean;
  title: string; words: number; page: PageData; api_calls?: ApiCall[];
}
export interface CrawlIssue { kind: "error" | "skipped" | "warning"; url: string; message: string }
export interface CrawlFile { url: string; content_type: string; bytes: number }
export interface CrawlStats { pages: number; assets: number; errors: number; skipped: number; rendered: number; queued: number; elapsed: number }
export type CrawlState = "queued" | "running" | "done" | "cancelled" | "failed" | "interrupted";
export interface CrawlRecord {
  jobId: string;
  spec: CrawlSpecUI;
  state: CrawlState;
  stats: CrawlStats;
  stop_reason?: string;
  pages: CrawledPage[];
  files: CrawlFile[];
  issues: CrawlIssue[];
}

export interface EndpointParam { name: string; value: string; in: "query" | "path"; required?: boolean; note?: string }
export interface EndpointRequest {
  url: string;                 // may contain {name} placeholders for path parameters
  method: "GET" | "POST";
  params: EndpointParam[];
  body?: string;
  allowPost: boolean;          // never saved as true: POST is re-enabled per endpoint, per session
}
export interface Feed {
  format: string; title: string; link: string;
  entries: { title: string; link: string; date: string; summary: string; author: string;
    enclosures: { url: string; type: string; length?: string | number | null }[] }[];
}
export interface SitemapData { type: "index" | "urlset"; items: { loc: string; lastmod: string }[] }
export interface EndpointResult {
  request_url: string; method: string; status: number; content_type: string; bytes: number;
  truncated: boolean; elapsed_ms: number; redirects: string[];
  kind: "json" | "feed" | "sitemap" | "text";
  data: unknown;
  stored_truncated?: boolean;  // the saved copy is a shortened sample
}
export type EndpointView = "table" | "tree" | "entries" | "raw";
export interface EndpointRecord { request: EndpointRequest; result?: EndpointResult; view: EndpointView }
export interface OpenApiOperation {
  method: string; path: string; base: string; summary: string; has_body: boolean;
  params: { name: string; in: string; required: boolean; type: string; default?: unknown; enum?: unknown[] | null; description: string }[];
}
export interface OpenApiDoc { title: string; base: string; operations: OpenApiOperation[] }

export type SourceFetchStatus = "ok" | "bot_check" | "robots" | "blocked" | "error" | "http_error" | "not_a_page" | "skipped" | "not_fetched";
export interface ResearchSource {
  id: string;                  // S1, S2 ... the id the model cites
  url: string;
  title: string;
  snippet: string;
  provenance: { provider: string; query: string; rank: number; found_at: string };
  fetch: { status: SourceFetchStatus; http_status: number | null; final_url: string | null; fetched_at: string | null; detail: string };
  result?: FetchResult;        // the extracted page, when it was fetched and readable
}
export type BackendName = "ollama" | "claude-cli";
export interface AnalyzedSource { id: string; title: string; url: string; used: boolean; truncated: boolean }
export interface ResearchAnswer {
  instruction: string; answer: string; model: string; backend?: BackendName; created: number; // backend absent on older saved answers = ollama
 
  sources: AnalyzedSource[]; cited: string[]; unknown_citations: string[];
}
export interface ResearchRecord {
  topic: string;
  providers: string[];
  started: string;
  elapsed_s: number;
  warnings: string[];
  sources: ResearchSource[];
  answers: ResearchAnswer[];
}
export interface BackendStatus { backend: BackendName; model: string; available: boolean; models: string[]; help: string; version?: string | null; logged_in?: boolean | null; offered?: string[] }
export interface LlmStatus {
  backend: string; model: string; reachable: boolean; models: string[]; model_available: boolean; help: string; // Ollama, kept for older servers
  default?: BackendName; backends?: { ollama: BackendStatus & { reachable?: boolean; model_available?: boolean }; "claude-cli": BackendStatus };
}
