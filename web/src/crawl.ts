import type { CrawlRecord, CrawlSpecUI, CrawlStats, CrawledPage, FetchResult } from "./types";
import type { CrawlRequestBody } from "./api";
import { wordCount } from "./markdown";

export const CRAWL_EVENTS = ["started", "page", "asset", "skipped", "error", "warning", "progress", "finished"] as const;
export const UI_MAX_PAGES = 500;

export interface CrawlEvent { type: string; [k: string]: any } // eslint-disable-line @typescript-eslint/no-explicit-any

const ZERO: CrawlStats = { pages: 0, assets: 0, errors: 0, skipped: 0, rendered: 0, queued: 0, elapsed: 0 };

export function initialCrawl(jobId: string, spec: CrawlSpecUI): CrawlRecord {
  return { jobId, spec, state: "queued", stats: { ...ZERO }, pages: [], files: [], issues: [] };
}

/** Comma- or newline-separated glob patterns, trimmed and de-duplicated. */
export function parsePatterns(text: string): string[] {
  return [...new Set(text.split(/[\n,]/).map((s) => s.trim()).filter(Boolean))].slice(0, 20);
}

export function crawlBody(spec: CrawlSpecUI): CrawlRequestBody {
  return {
    seeds: [spec.seed], scope: spec.scope, max_pages: Math.min(Math.max(1, spec.max_pages), UI_MAX_PAGES),
    max_depth: spec.max_depth, use_sitemap: spec.use_sitemap, include: spec.include, exclude: spec.exclude,
  };
}

/** Fold a batch of server events into the record. Pure: returns a new record. */
export function applyCrawlEvents(rec: CrawlRecord, events: CrawlEvent[]): CrawlRecord {
  if (!events.length) return rec;
  const out: CrawlRecord = { ...rec, stats: { ...rec.stats }, pages: [...rec.pages], files: [...rec.files], issues: [...rec.issues] };
  const seen = new Set(out.pages.map((p) => p.url));
  for (const e of events) {
    switch (e.type) {
      case "started": out.state = "running"; break;
      case "page": {
        if (seen.has(e.url)) break;
        seen.add(e.url);
        const page = e.page;
        out.pages.push({
          url: e.url, final_url: e.final_url, status: e.status, depth: e.depth, rendered: !!e.rendered,
          title: page?.title?.trim() || e.final_url, words: wordCount(page?.text ?? ""), page, api_calls: e.api_calls,
        });
        break;
      }
      case "asset": out.files.push({ url: e.url, content_type: e.content_type, bytes: e.bytes }); break;
      case "skipped": out.issues.push({ kind: "skipped", url: e.url, message: e.reason }); break;
      case "error": out.issues.push({ kind: "error", url: e.url, message: e.error }); break;
      case "warning": out.issues.push({ kind: "warning", url: e.url, message: e.message }); break;
      case "progress": {
        const { pages, assets, errors, skipped, rendered, queued, elapsed } = e;
        out.stats = { pages, assets, errors, skipped, rendered, queued, elapsed };
        break;
      }
      case "finished":
        out.state = e.state;
        out.stop_reason = e.summary?.stop_reason;
        if (e.summary) {
          const { pages, assets, errors, skipped, rendered, elapsed } = e.summary;
          if (typeof pages === "number") out.stats = { ...out.stats, pages, assets, errors, skipped, rendered, elapsed, queued: 0 };
        }
        break;
      case "interrupted": if (out.state === "queued" || out.state === "running") out.state = "interrupted"; break;
    }
  }
  return out;
}

export const isActive = (c: CrawlRecord) => c.state === "queued" || c.state === "running";

export const STATE_LABEL: Record<CrawlRecord["state"], string> = {
  queued: "Waiting", running: "Crawling", done: "Finished", cancelled: "Stopped", failed: "Failed", interrupted: "Interrupted",
};

export const STOP_REASON: Record<string, string> = {
  completed: "Visited everything in scope.", page_limit: "Reached the page limit.", time_limit: "Reached the time limit.",
  cancelled: "Stopped by you.", error: "Stopped by an error.",
};

/** A crawled page as the page viewer expects it. */
export function toFetchResult(p: CrawledPage): FetchResult {
  return {
    url: p.url, final_url: p.final_url, status: p.status, content_type: "text/html", truncated: false,
    redirects: [], elapsed_ms: 0, bytes: 0, method: p.rendered ? "browser" : "static", api_calls: p.api_calls, page: p.page,
  };
}
