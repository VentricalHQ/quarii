import { describe, expect, it } from "vitest";
import { makeBundle, parseBundle } from "./bundle";
import { cleanInline, parseMarkdown, slug, wordCount } from "./markdown";
import { normalizeUrl } from "./api";
import type { Item } from "./types";

const item = (over: Partial<Item> = {}): Item => ({
  id: "a", kind: "page", created: 1, url: "https://example.com/", host: "example.com",
  title: "Example", exported: false, ...over,
});

describe("bundle", () => {
  it("round-trips and marks imported items as exported", () => {
    const out = parseBundle(JSON.stringify(makeBundle([item()])));
    expect(out).toHaveLength(1);
    expect(out[0].exported).toBe(true);
    expect(out[0].title).toBe("Example");
  });
  it("keeps media items and the media found on pages", () => {
    const m = item({ id: "m", kind: "media", media: { url: "https://x.com/a.m3u8", kind: "hls" } });
    const out = parseBundle(JSON.stringify(makeBundle([m])));
    expect(out[0].kind).toBe("media");
    expect(out[0].media).toEqual({ url: "https://x.com/a.m3u8", kind: "hls" });
  });
  it("rejects things that are not bundles", () => {
    expect(() => parseBundle("not json")).toThrow(/valid JSON/);
    expect(() => parseBundle(JSON.stringify({ format: "other" }))).toThrow(/not a Quarri bundle/);
    expect(() => parseBundle(JSON.stringify({ format: "quarri-bundle", version: 99, items: [] }))).toThrow(/newer/);
    expect(() => parseBundle(JSON.stringify({ format: "quarri-bundle", version: 1, items: [] }))).toThrow(/no usable/);
  });
  it("skips malformed entries but keeps good ones", () => {
    const b = { ...makeBundle([item()]), items: [item(), { kind: "page" }, null, { kind: "x", url: "u", host: "h", title: "t" }] };
    expect(parseBundle(JSON.stringify(b))).toHaveLength(1);
  });
});

describe("markdown", () => {
  it("parses headings, lists, paragraphs and tables", () => {
    const blocks = parseMarkdown("# Title\n\nHello\nworld\n\n- a\n- b\n\n1. one\n\n| x | y |\n| - | - |");
    expect(blocks.map((b) => b.type)).toEqual(["heading", "paragraph", "list", "list", "pre"]);
    expect(blocks[1]).toMatchObject({ text: "Hello world" });
    expect(blocks[3]).toMatchObject({ ordered: true });
  });
  it("helpers", () => {
    expect(slug("What changes for installers?")).toBe("what-changes-for-installers");
    expect(wordCount(" one two  three ")).toBe(3);
    expect(wordCount("")).toBe(0);
  });
});

describe("inline cleanup", () => {
  it("strips stray html, footnote markers and escapes", () => {
    expect(cleanInline("Granite.<sup>\\[3\\]</sup> Done \\[edit\\]")).toBe("Granite. Done");
    expect(cleanInline("a \\* b \\(c\\)")).toBe("a * b (c)");
    expect(cleanInline("<script>alert(1)</script>x")).toBe("alert(1)x");
  });
});

describe("normalizeUrl", () => {
  it("adds https only when there is no scheme", () => {
    expect(normalizeUrl("example.com/a")).toBe("https://example.com/a");
    expect(normalizeUrl(" http://x.org ")).toBe("http://x.org");
    expect(normalizeUrl("  ")).toBe("");
  });
});
