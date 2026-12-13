import { describe, expect, it } from "vitest";
import { makeBundle, parseBundle } from "./bundle";
import { analyzeSources, answerAuthor, backendStatuses, claudeModel, pickBackend, defaultSelection, parseDomains, researchMarkdown, researchSourcesCsv, splitCitations } from "./research";
import type { Item, ResearchRecord, ResearchSource } from "./types";

const src = (id: string, status: ResearchSource["fetch"]["status"], text = "Body text"): ResearchSource => ({
  id, url: `https://a.org/${id}`, title: `Title ${id}`, snippet: "snip",
  provenance: { provider: id === "S3" ? "site:books.toscrape.com" : "wikipedia", query: "granite", rank: 1, found_at: "2026-01-01T00:00:00+00:00" },
  fetch: { status, http_status: 200, final_url: `https://a.org/${id}`, fetched_at: "2026-01-01T00:00:01+00:00", detail: "" },
  result: status === "ok" ? { url: "", final_url: `https://a.org/${id}`, status: 200, content_type: "text/html", truncated: false, redirects: [], elapsed_ms: 1, bytes: 1, method: "static",
    page: { title: `Page ${id}`, description: null, canonical: null, language: null, author: null, published: null, text, headings: [], links: [], images: [], tables: [], json_ld: [], embedded_state: {} } } : undefined,
});

const record = (): ResearchRecord => ({
  topic: "granite", providers: ["wikipedia", "site"], started: "2026-01-01T00:00:00+00:00", elapsed_s: 3.2, warnings: ["site: none"],
  sources: [src("S1", "ok"), src("S2", "bot_check"), src("S3", "ok", "=HYPERLINK(x)")],
  answers: [{ instruction: "Summarise", answer: "Rock [S1]. More [S9].", model: "llama3.2", created: 1,
    sources: [{ id: "S1", title: "t", url: "u", used: true, truncated: false }], cited: ["S1"], unknown_citations: ["S9"] }],
});

const item = (r: ResearchRecord): Item => ({ id: "r", kind: "research", created: 1, url: "research:granite", host: "research", title: "Research · granite", exported: false, research: r });

describe("citations", () => {
  it("links known ids only and keeps text", () => {
    const p = splitCitations("A [S1] and [S9] then [S2][S1].", new Set(["S1", "S2"]));
    expect(p.filter((x) => "cite" in x).map((x) => (x as { cite: string }).cite)).toEqual(["S1", "S2", "S1"]);
    expect(p.map((x) => ("cite" in x ? `[${x.cite}]` : x.text)).join("")).toBe("A [S1] and [S9] then [S2][S1].");
  });
  it("handles no citations", () => {
    expect(splitCitations("plain", new Set(["S1"]))).toEqual([{ text: "plain" }]);
  });
});

describe("selection and analysis input", () => {
  it("only readable sources are selectable and sent", () => {
    const r = record();
    expect([...defaultSelection(r)]).toEqual(["S1", "S3"]);
    const out = analyzeSources(r, new Set(["S1", "S2", "S3"]));
    expect(out.map((s) => s.id)).toEqual(["S1", "S3"]);
    expect(out[0]).toEqual({ id: "S1", title: "Page S1", url: "https://a.org/S1", text: "Body text" });
  });
  it("parses domains", () => {
    expect(parseDomains("https://Books.toscrape.com/x, quotes.toscrape.com  a.org b.org c.org d.org")).toHaveLength(5);
    expect(parseDomains("https://books.toscrape.com/x, ")).toEqual(["books.toscrape.com"].map((d) => d));
  });
});

describe("exports", () => {
  it("csv has provenance and neutralises formulas", () => {
    const csv = researchSourcesCsv(record());
    expect(csv.split("\r\n")[0]).toContain("provider,query,rank,found_at,fetch_status");
    expect(csv).toContain("bot_check");
    const r = record(); r.sources[0].title = "=SUM(A1)";
    expect(researchSourcesCsv(r)).toContain("'=SUM(A1)");
  });
  it("markdown has answer, citations and provenance", () => {
    const md = researchMarkdown(record());
    expect(md).toContain("# Research: granite");
    expect(md).toContain("Rock [S1].");
    expect(md).toContain("**[S2]**");
    expect(md).toContain("Found by books.toscrape.com, rank 1");
    expect(md).toContain("bot check");
  });
});

describe("bundle v3", () => {
  it("round-trips a research item with sources, provenance and answers", () => {
    const b = makeBundle([item(record())]);
    expect(b.version).toBe(4);
    const out = parseBundle(JSON.stringify(b));
    expect(out[0].kind).toBe("research");
    expect(out[0].research?.sources).toHaveLength(3);
    expect(out[0].research?.sources[1].fetch.status).toBe("bot_check");
    expect(out[0].research?.sources[0].provenance.provider).toBe("wikipedia");
    expect(out[0].research?.answers[0].answer).toContain("[S1]");
  });
  it("still imports v1 and v2 bundles", () => {
    const base = { id: "a", kind: "page", created: 1, url: "https://x.org/", host: "x.org", title: "X", exported: false };
    for (const version of [1, 2]) {
      expect(parseBundle(JSON.stringify({ format: "quarri-bundle", version, created: "", items: [base] }))).toHaveLength(1);
    }
    const ep = { ...base, kind: "endpoint", endpoint: { request: { url: "https://x.org/a", method: "POST", params: [], allowPost: true }, view: "raw" } };
    const out = parseBundle(JSON.stringify({ format: "quarri-bundle", version: 2, items: [ep] }));
    expect(out[0].endpoint?.request.allowPost).toBe(false);
  });
  it("drops research items without a usable record and rejects newer versions", () => {
    const bad = { ...item(record()), research: undefined };
    const good = { id: "a", kind: "page", created: 1, url: "https://x.org/", host: "x.org", title: "X" };
    expect(parseBundle(JSON.stringify({ format: "quarri-bundle", version: 3, items: [bad, good] }))).toHaveLength(1);
    expect(() => parseBundle(JSON.stringify({ format: "quarri-bundle", version: 5, items: [good] }))).toThrow(/newer/);
  });
});

describe("backend choice", () => {
  const be = (available: boolean, backend: "ollama" | "claude-cli") => ({ backend, model: "m", available, models: [], help: "" });
  const status = (def: "ollama" | "claude-cli", o: boolean, c: boolean) => ({
    backend: "ollama", model: "llama3.2", reachable: o, models: [], model_available: o, help: "", default: def,
    backends: { ollama: be(o, "ollama"), "claude-cli": be(c, "claude-cli") },
  });
  it("prefers the server default when usable, else the other, else the default", () => {
    expect(pickBackend(status("claude-cli", true, true))).toBe("claude-cli");
    expect(pickBackend(status("claude-cli", true, false))).toBe("ollama");
    expect(pickBackend(status("ollama", false, true))).toBe("claude-cli");
    expect(pickBackend(status("ollama", false, false))).toBe("ollama");
    expect(pickBackend(null)).toBe("ollama");
  });
  it("understands an older Ollama-only status", () => {
    const old = { backend: "ollama", model: "llama3.2", reachable: true, models: ["llama3.2:latest"], model_available: true, help: "" };
    expect(backendStatuses(old)!.ollama.available).toBe(true);
    expect(backendStatuses(old)!["claude-cli"].available).toBe(false);
    expect(pickBackend(old)).toBe("ollama");
  });
  it("only ever yields sonnet or haiku", () => {
    expect(claudeModel("haiku")).toBe("haiku");
    expect(claudeModel("opus")).toBe("sonnet");
    expect(claudeModel(undefined)).toBe("sonnet");
  });
  it("names the author, treating a missing backend as local", () => {
    expect(answerAuthor({ model: "llama3.2" })).toBe("local model llama3.2");
    expect(answerAuthor({ backend: "claude-cli", model: "haiku" })).toContain("Claude (haiku)");
  });
  it("keeps backend with the answer through a version 3 bundle and still reads old answers", () => {
    const r = record();
    r.answers.push({ ...r.answers[0], backend: "claude-cli", model: "sonnet", created: 2 });
    const back = parseBundle(JSON.stringify(makeBundle([item(r)])));
    expect(back[0].research!.answers.map((a) => a.backend)).toEqual([undefined, "claude-cli"]);
    expect(researchMarkdown(back[0].research!)).toContain("Written by Claude (sonnet) through your Claude account");
    expect(researchMarkdown(back[0].research!)).toContain("Written by local model llama3.2");
  });
});
