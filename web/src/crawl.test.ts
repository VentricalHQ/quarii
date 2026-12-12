import { describe, expect, it } from "vitest";
import { applyCrawlEvents, crawlBody, initialCrawl, isActive, parsePatterns, toFetchResult } from "./crawl";
import { makeBundle, parseBundle } from "./bundle";
import type { CrawlSpecUI, Item } from "./types";

const spec: CrawlSpecUI = { seed: "https://x.com/", scope: "host", max_pages: 10, max_depth: 2, use_sitemap: false, include: [], exclude: [] };
const pageEvent = (url: string, title = "T", text = "one two three") => ({
  type: "page", url, final_url: url, status: 200, depth: 1, rendered: false,
  page: { title, text, links: [], headings: [], images: [], tables: [], json_ld: [], embedded_state: {} },
});

describe("applyCrawlEvents", () => {
  it("starts queued and becomes running", () => {
    const r = initialCrawl("j", spec);
    expect(r.state).toBe("queued");
    expect(isActive(applyCrawlEvents(r, [{ type: "started" }]))).toBe(true);
  });
  it("collects pages, files and issues without mutating the old record", () => {
    const r = initialCrawl("j", spec);
    const next = applyCrawlEvents(r, [
      pageEvent("https://x.com/a", " Title A ", "one two three four"), pageEvent("https://x.com/b", ""),
      { type: "asset", url: "https://x.com/f.pdf", content_type: "application/pdf", bytes: 10 },
      { type: "skipped", url: "https://x.com/c", reason: "robots.txt" },
      { type: "error", url: "https://x.com/d", error: "request timed out" },
      { type: "warning", url: "https://x.com/e", message: "browser render skipped" },
    ]);
    expect(r.pages).toHaveLength(0);
    expect(next.pages.map((p) => [p.title, p.words])).toEqual([["Title A", 4], ["https://x.com/b", 3]]);
    expect(next.files).toHaveLength(1);
    expect(next.issues.map((i) => i.kind)).toEqual(["skipped", "error", "warning"]);
  });
  it("ignores a page it has already seen (reconnects replay events)", () => {
    const once = applyCrawlEvents(initialCrawl("j", spec), [pageEvent("https://x.com/a")]);
    expect(applyCrawlEvents(once, [pageEvent("https://x.com/a")]).pages).toHaveLength(1);
  });
  it("takes stats from progress and the final state from finished", () => {
    let r = applyCrawlEvents(initialCrawl("j", spec), [{ type: "progress", pages: 3, assets: 1, errors: 0, skipped: 2, rendered: 0, queued: 7, elapsed: 4.2 }]);
    expect(r.stats).toMatchObject({ pages: 3, queued: 7, skipped: 2 });
    r = applyCrawlEvents(r, [{ type: "finished", state: "done", summary: { pages: 5, assets: 1, errors: 0, skipped: 2, rendered: 0, elapsed: 9, stop_reason: "page_limit" } }]);
    expect(r.state).toBe("done");
    expect(r.stop_reason).toBe("page_limit");
    expect(r.stats).toMatchObject({ pages: 5, queued: 0 });
    expect(isActive(r)).toBe(false);
  });
  it("marks a lost connection as interrupted, but never overrides a finished crawl", () => {
    const running = applyCrawlEvents(initialCrawl("j", spec), [{ type: "started" }]);
    expect(applyCrawlEvents(running, [{ type: "interrupted" }]).state).toBe("interrupted");
    const done = applyCrawlEvents(running, [{ type: "finished", state: "cancelled", summary: { stop_reason: "cancelled" } }]);
    expect(applyCrawlEvents(done, [{ type: "interrupted" }]).state).toBe("cancelled");
  });
});

describe("crawl request", () => {
  it("parses include/exclude patterns", () => {
    expect(parsePatterns("*/docs/*, */blog/*\n*/docs/*,  ")).toEqual(["*/docs/*", "*/blog/*"]);
    expect(parsePatterns("")).toEqual([]);
  });
  it("clamps the page limit to what the UI offers", () => {
    expect(crawlBody({ ...spec, max_pages: 99999 }).max_pages).toBe(500);
    expect(crawlBody({ ...spec, max_pages: 0 }).max_pages).toBe(1);
    expect(crawlBody(spec).seeds).toEqual(["https://x.com/"]);
  });
  it("opens a crawled page in the normal page viewer", () => {
    const r = applyCrawlEvents(initialCrawl("j", spec), [pageEvent("https://x.com/a")]);
    const f = toFetchResult(r.pages[0]);
    expect(f.page?.title).toBe("T");
    expect(f.method).toBe("static");
  });
});

describe("bundle with a crawl", () => {
  const crawlItem = (state: "running" | "done"): Item => ({
    id: "c", kind: "crawl", created: 1, url: "https://x.com/", host: "x.com", title: "Crawl · x.com", exported: false,
    crawl: { ...applyCrawlEvents(initialCrawl("j", spec), [pageEvent("https://x.com/a")]), state },
  });
  it("round-trips a finished crawl", () => {
    const out = parseBundle(JSON.stringify(makeBundle([crawlItem("done")])));
    expect(out[0].crawl?.pages).toHaveLength(1);
    expect(out[0].crawl?.state).toBe("done");
  });
  it("a crawl that was still running when exported comes back as interrupted", () => {
    expect(parseBundle(JSON.stringify(makeBundle([crawlItem("running")])))[0].crawl?.state).toBe("interrupted");
  });
});
