import { describe, expect, it } from "vitest";
import { crawlJsonl, csvCell, endpointTabular, pageMarkdown, sessionJsonl, sessionMarkdown, tableCsv, toCsv, toJsonl } from "./export";
import type { CrawlRecord, EndpointResult, Item, PageData } from "./types";

const page = (text: string): PageData => ({
  title: "T", description: null, canonical: null, language: null, author: "Ann", published: "2026-01-02T00:00:00Z", text,
  headings: [], links: [{ url: "https://x.com/a", text: "A, b", internal: true }], images: [], tables: [], json_ld: [], embedded_state: {},
});

describe("csv", () => {
  it("quotes commas, quotes and newlines", () => {
    expect(csvCell('a,"b"\nc')).toBe('"a,""b""\nc"');
    expect(toCsv(["a", "b"], [[1, null], ["x", true]])).toBe("a,b\r\n1,\r\nx,true\r\n");
  });
  it("defuses spreadsheet formulas", () => {
    for (const bad of ["=1+1", "+cmd", "-2", "@SUM(A1)", "\tx"]) expect(csvCell(bad).startsWith("'") || csvCell(bad).startsWith('"\'')).toBe(true);
    expect(csvCell("normal")).toBe("normal");
  });
  it("turns an extracted table into csv with its first row as header", () => {
    expect(tableCsv([["h1", "h2"], ["a", "b"]])).toBe("h1,h2\r\na,b\r\n");
  });
});

describe("jsonl and markdown", () => {
  it("writes one json value per line", () => {
    expect(toJsonl([{ a: 1 }, { b: "x\ny" }])).toBe('{"a":1}\n{"b":"x\\ny"}\n');
    expect(toJsonl([])).toBe("");
  });
  it("makes a markdown page with source and meta", () => {
    const md = pageMarkdown("Fallback", "https://x.com/a", page("Hello world"));
    expect(md).toContain("# T");
    expect(md).toContain("Source: https://x.com/a");
    expect(md).toContain("Ann · 2026-01-02");
    expect(md).toContain("Hello world");
  });
});

describe("session and crawl exports", () => {
  const items: Item[] = [
    { id: "1", kind: "page", created: 1, url: "https://x.com/a", host: "x.com", title: "A", exported: false, fetch: { url: "u", final_url: "https://x.com/a", status: 200, content_type: "", truncated: false, redirects: [], elapsed_ms: 1, bytes: 1, method: "static", page: page("one") } },
    { id: "2", kind: "discovery", created: 1, url: "https://x.com", host: "x.com", title: "x.com", exported: false, findings: [] },
  ];
  it("includes only pages", () => {
    expect(sessionJsonl(items).trim().split("\n")).toHaveLength(1);
    expect(sessionMarkdown(items)).toContain("one");
  });
  it("exports crawled pages", () => {
    const c = { pages: [{ url: "u", final_url: "https://x.com/b", status: 200, depth: 1, rendered: false, title: "B", words: 2, page: page("two") }], files: [], issues: [] } as unknown as CrawlRecord;
    const rec = JSON.parse(crawlJsonl(c));
    expect(rec).toMatchObject({ url: "https://x.com/b", depth: 1, text: "two" });
  });
});

describe("endpoint results", () => {
  const res = (kind: EndpointResult["kind"], data: unknown): EndpointResult => ({ request_url: "", method: "GET", status: 200, content_type: "", bytes: 1, truncated: false, elapsed_ms: 1, redirects: [], kind, data });
  it("flattens json records, keeping every column", () => {
    const t = endpointTabular(res("json", { items: Array.from({ length: 3 }, (_, i) => ({ id: i, meta: { a: i }, c1: 1, c2: 2, c3: 3, c4: 4, c5: 5, c6: 6, c7: 7, c8: 8, c9: 9, c10: 10, c11: 11, c12: 12, c13: 13 })) }))!;
    expect(t.header).toHaveLength(15);
    expect(t.rows[1][1]).toBe('{"a":1}');
  });
  it("handles feeds and sitemaps, and nothing for text", () => {
    const feed = { format: "rss", title: "", link: "", entries: [{ title: "T", link: "l", date: "d", summary: "s", author: "a", enclosures: [{ url: "e1", type: "" }, { url: "e2", type: "" }] }] };
    expect(endpointTabular(res("feed", feed))!.rows[0][5]).toBe("e1 e2");
    expect(endpointTabular(res("sitemap", { type: "urlset", items: [{ loc: "u", lastmod: "" }] }))!.header).toEqual(["loc", "lastmod"]);
    expect(endpointTabular(res("text", "x"))).toBeNull();
    expect(endpointTabular(res("json", { a: 1 }))).toBeNull();
  });
});
