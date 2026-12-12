import { tableFrom } from "./endpoints";
import type { CrawlRecord, EndpointResult, Feed, Finding, Item, PageData, SitemapData } from "./types";

type Cell = string | number | boolean | null | undefined;

/** One CSV cell. Values that a spreadsheet would run as a formula get a leading apostrophe,
 * because scraped text is untrusted. */
export function csvCell(v: Cell): string {
  let s = v === null || v === undefined ? "" : String(v);
  if (/^[=+\-@\t\r]/.test(s)) s = `'${s}`;
  return /[",\n\r]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s;
}

export function toCsv(header: string[], rows: Cell[][]): string {
  return [header, ...rows].map((r) => r.map(csvCell).join(",")).join("\r\n") + "\r\n";
}

export const toJsonl = (records: unknown[]): string => records.map((r) => JSON.stringify(r)).join("\n") + (records.length ? "\n" : "");

const flat = (v: unknown): Cell => (v !== null && typeof v === "object" ? JSON.stringify(v) : (v as Cell));

// ---- one page ----
export const linksCsv = (p: PageData) => toCsv(["url", "text", "internal"], p.links.map((l) => [l.url, l.text, l.internal]));
export const imagesCsv = (p: PageData) => toCsv(["url", "alt"], p.images.map((i) => [i.url, i.alt]));
export const headingsCsv = (p: PageData) => toCsv(["level", "text"], p.headings.map((h) => [h.level, h.text]));
export const mediaCsv = (p: PageData) => toCsv(["url", "kind", "title", "source"], (p.media ?? []).map((m) => [m.url, m.kind, m.title, m.source]));
export const tableCsv = (t: string[][]) => toCsv(t[0] ?? [], t.slice(1));

export function pageMarkdown(title: string, url: string, p: PageData): string {
  const meta = [p.author, p.published?.slice(0, 10)].filter(Boolean).join(" · ");
  const out = [`# ${(p.title || title).replace(/\n/g, " ")}`, "", `Source: ${url}`];
  if (meta) out.push(meta);
  out.push("", p.text.trim(), "");
  return out.join("\n");
}

export function pageRecord(url: string, title: string, p: PageData) {
  return {
    url, title, description: p.description, author: p.author, published: p.published, language: p.language,
    text: p.text, headings: p.headings, links: p.links, images: p.images, tables: p.tables, media: p.media ?? [],
  };
}

// ---- discovery ----
export const findingsCsv = (f: Finding[]) => toCsv(["kind", "label", "url", "note"], f.map((x) => [x.kind, x.label, x.url, x.note]));

// ---- endpoint results ----
export interface Tabular { header: string[]; rows: Cell[][]; records: unknown[] }

/** The records of an endpoint result, as a table (null when there is nothing record-like to export). */
export function endpointTabular(res: EndpointResult): Tabular | null {
  if (res.kind === "feed") {
    const f = res.data as Feed;
    const header = ["title", "link", "date", "author", "summary", "enclosures"];
    return { header, records: f.entries, rows: f.entries.map((e) => [e.title, e.link, e.date, e.author, e.summary, e.enclosures.map((x) => x.url).join(" ")]) };
  }
  if (res.kind === "sitemap") {
    const s = res.data as SitemapData;
    return { header: ["loc", "lastmod"], records: s.items, rows: s.items.map((i) => [i.loc, i.lastmod]) };
  }
  if (res.kind === "json") {
    const t = tableFrom(res.data, Infinity);
    if (!t) return null;
    return { header: t.columns, records: t.rows, rows: t.rows.map((r) => t.columns.map((c) => flat(r[c]))) };
  }
  return null;
}

// ---- crawls ----
export const crawlPagesCsv = (c: CrawlRecord) =>
  toCsv(["url", "final_url", "status", "depth", "rendered", "title", "words"], c.pages.map((p) => [p.url, p.final_url, p.status, p.depth, p.rendered, p.title, p.words]));
export const crawlFilesCsv = (c: CrawlRecord) => toCsv(["url", "content_type", "bytes"], c.files.map((f) => [f.url, f.content_type, f.bytes]));
export const crawlJsonl = (c: CrawlRecord) => toJsonl(c.pages.map((p) => ({ ...pageRecord(p.final_url, p.title, p.page), status: p.status, depth: p.depth })));
export const crawlMarkdown = (c: CrawlRecord) => c.pages.map((p) => pageMarkdown(p.title, p.final_url, p.page)).join("\n---\n\n");

// ---- the whole session ----
function sessionPages(items: Item[]): { url: string; title: string; page: PageData }[] {
  const out: { url: string; title: string; page: PageData }[] = [];
  for (const i of items) {
    if (i.kind === "page" && i.fetch?.page) out.push({ url: i.fetch.final_url || i.url, title: i.title, page: i.fetch.page });
    if (i.kind === "crawl") for (const p of i.crawl?.pages ?? []) out.push({ url: p.final_url, title: p.title, page: p.page });
  }
  return out;
}
export const sessionMarkdown = (items: Item[]) => sessionPages(items).map((p) => pageMarkdown(p.title, p.url, p.page)).join("\n---\n\n");
export const sessionJsonl = (items: Item[]) => toJsonl(sessionPages(items).map((p) => pageRecord(p.url, p.title, p.page)));
export const sessionLinksCsv = (items: Item[]) =>
  toCsv(["from", "url", "text", "internal"], sessionPages(items).flatMap((p) => p.page.links.map((l) => [p.url, l.url, l.text, l.internal])));
export const sessionPageCount = (items: Item[]) => sessionPages(items).length;

export const safeName = (s: string) => s.replace(/[^A-Za-z0-9._-]+/g, "_").slice(0, 80) || "quarri";
