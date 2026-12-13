import { describe, expect, it } from "vitest";
import { BUNDLE_VERSION, makeBundle, parseBundle } from "./bundle";
import {
  acceptHeal, applyBaseline, cleanRecipe, newField, parseRecipeFile, parseUrls, recipeFile, recipeFilename, rowsCsv, rowsJsonl, uniqueName,
} from "./recipes";
import type { HealChange, Item, Recipe } from "./types";

const field = (name: string, selector: string, over: Partial<Recipe["fields"][0]> = {}): Recipe["fields"][0] => ({
  name, selector, extract: "text", multiple: false, required: false, examples: [], baseline_fill: null, fingerprint: null, ...over,
});
const recipe = (over: Partial<Recipe> = {}): Recipe => ({
  version: 1, name: "Shop", description: "", url: "https://shop.test/shop", mode: "list", item: "li.product-card", item_fingerprint: null,
  fields: [field("title", "h3 > a", { required: true, examples: ["Blue Widget"], baseline_fill: 1 }), field("price", "span.price", { baseline_fill: 1 })],
  next: "li.next > a", max_pages: 2, max_items: 200, baseline_items: 6, history: [], ...over,
});
const item = (r: Recipe): Item => ({ id: "r1", kind: "recipe", created: 1, url: r.url, host: "shop.test", title: r.name, exported: false, recipe: r });

describe("recipe file", () => {
  it("round-trips through a standalone .recipe.json", () => {
    const r = recipe({ history: [{ at: "2026-01-01T00:00:00Z", field: "price", old: "a", new: "b", confidence: 0.83 }] });
    const back = parseRecipeFile(recipeFile(r));
    expect(back).toEqual(r);
    expect(back.history[0].confidence).toBe(0.83);
    expect(recipeFilename(r)).toBe("Shop.recipe.json");
  });
  it("rejects other files", () => {
    expect(() => parseRecipeFile("nope")).toThrow(/valid JSON/);
    expect(() => parseRecipeFile(JSON.stringify({ format: "quarri-bundle" }))).toThrow(/not a Quarri recipe/);
    expect(() => parseRecipeFile(JSON.stringify({ format: "quarri-recipe", version: 9, recipe: recipe() }))).toThrow(/newer/);
    expect(() => parseRecipeFile(JSON.stringify({ format: "quarri-recipe", version: 1, recipe: { name: "x", fields: [] } }))).toThrow(/not usable/);
  });
  it("clamps and cleans untrusted values to the server's caps", () => {
    const dirty = {
      ...recipe(), max_pages: 99, max_items: 99999, next: "x".repeat(400), description: "d".repeat(900),
      fields: [
        ...Array.from({ length: 40 }, (_, i) => field(`f${i}`, "h1")),
        field("f0", "dup"), field("long", "x".repeat(301)), { name: 5, selector: "h1" }, field("bad", "h1", { extract: "onclick" }),
      ],
    };
    const r = cleanRecipe(dirty)!;
    expect(r.fields).toHaveLength(30);
    expect(r.max_pages).toBe(10);
    expect(r.max_items).toBe(1000);
    expect(r.next).toBeNull();
    expect(r.description).toHaveLength(500);
    expect(cleanRecipe({ ...recipe(), fields: [field("bad", "h1", { extract: "onclick" })] })!.fields[0].extract).toBe("text");
    expect(cleanRecipe({ ...recipe(), item: null })).toBeNull(); // a list recipe needs an item selector
    expect(cleanRecipe({ name: "x", mode: "single", fields: [field("a", "h1"), field("a", "h2")] })!.fields).toHaveLength(1);
    expect(cleanRecipe(null)).toBeNull();
  });
});

describe("bundle v4", () => {
  it("is version 4 and round-trips recipe items", () => {
    expect(BUNDLE_VERSION).toBe(4);
    const r = recipe();
    const out = parseBundle(JSON.stringify(makeBundle([item(r)])));
    expect(out).toHaveLength(1);
    expect(out[0].kind).toBe("recipe");
    expect(out[0].recipe).toEqual(r);
    expect(out[0].exported).toBe(true);
  });
  it("skips recipe items without a usable recipe and refuses newer bundles", () => {
    const bad = { ...item(recipe()), recipe: { name: "x", fields: [] } };
    expect(() => parseBundle(JSON.stringify({ format: "quarri-bundle", version: 4, items: [bad] }))).toThrow(/no usable/);
    expect(() => parseBundle(JSON.stringify({ format: "quarri-bundle", version: 5, items: [] }))).toThrow(/newer/);
  });
  it("still imports v1, v2 and v3 bundles", () => {
    const page = { id: "p", kind: "page", created: 1, url: "https://e.com/", host: "e.com", title: "E" };
    const research = { id: "s", kind: "research", created: 1, url: "research:x", host: "research", title: "Research", research: { topic: "x", providers: [], started: "", elapsed_s: 1, warnings: [], answers: [], sources: [{ id: "S1", url: "u", title: "t", snippet: "", provenance: {}, fetch: {} }] } };
    const endpoint = { id: "e", kind: "endpoint", created: 1, url: "https://e.com/api", host: "e.com", title: "GET /api", endpoint: { request: { url: "https://e.com/api", method: "POST", params: [], allowPost: true }, view: "raw" } };
    for (const [version, items] of [[1, [page]], [2, [page, endpoint]], [3, [page, endpoint, research]]] as const) {
      const out = parseBundle(JSON.stringify({ format: "quarri-bundle", version, created: "", items }));
      expect(out).toHaveLength(items.length);
      expect(out.every((i) => i.exported)).toBe(true);
    }
    // POST stays off after an import, as before
    expect(parseBundle(JSON.stringify({ format: "quarri-bundle", version: 3, items: [endpoint] }))[0].endpoint?.request.allowPost).toBe(false);
  });
});

describe("baseline and healing", () => {
  it("keeps only last-good examples and fill rates", () => {
    const r = applyBaseline(recipe(), { items: 8, fields: { price: { fill_rate: 0.9, examples: ["$1", "$2"], pattern: "price" }, other: { fill_rate: 1, examples: [], pattern: "" } } });
    expect(r.baseline_items).toBe(8);
    expect(r.fields[1].baseline_fill).toBe(0.9);
    expect(r.fields[1].examples).toEqual(["$1", "$2"]);
    expect(r.fields[0].examples).toEqual(["Blue Widget"]); // not in the baseline: untouched
    expect(JSON.stringify(r)).not.toContain("rows");
  });
  const proposed = recipe({
    item: "li.item-tile",
    fields: [field("title", "h3.item-name > a", { required: true, examples: ["Blue Widget"], baseline_fill: 1 }), field("price", "span.item-cost", { baseline_fill: 1, examples: ["$19.99"] })],
    history: [
      { at: "t1", field: "price", old: "span.price", new: "span.item-cost", confidence: 0.77 },
      { at: "t1", field: "title", old: "h3 > a", new: "h3.item-name > a", confidence: 0.82 },
      { at: "t1", field: "(items)", old: "li.product-card", new: "li.item-tile", confidence: 0.85 },
    ],
  });
  const change = (field: string, status: HealChange["status"] = "healed"): HealChange => ({
    field, old: "o", new: status === "healed" ? "n" : null, confidence: 0.8, needs_review: false, status, note: "", old_examples: [], new_examples: [],
  });
  it("applies only accepted repairs", () => {
    const old = recipe();
    const changes = [change("(items)"), change("title"), change("price")];
    const some = acceptHeal(old, proposed, changes, new Set(["price"]));
    expect(some.item).toBe("li.product-card");
    expect(some.fields[0].selector).toBe("h3 > a");
    expect(some.fields[1].selector).toBe("span.item-cost");
    expect(some.fields[1].examples).toEqual(["$19.99"]);
    expect(some.history.map((h) => h.field)).toEqual(["price"]);
    const all = acceptHeal(old, proposed, changes, new Set(["(items)", "title", "price"]));
    expect(all.item).toBe("li.item-tile");
    expect(all.fields.map((f) => f.selector)).toEqual(["h3.item-name > a", "span.item-cost"]);
    expect(all.history).toHaveLength(3);
    expect(old.fields[1].selector).toBe("span.price"); // the original object is never mutated
  });
  it("never applies a field that was not found, and does not duplicate history", () => {
    const old = recipe();
    const out = acceptHeal(old, proposed, [change("price", "not_found")], new Set(["price"]));
    expect(out.fields[1].selector).toBe("span.price");
    const once = acceptHeal(old, proposed, [change("price")], new Set(["price"]));
    const twice = acceptHeal(once, proposed, [change("price")], new Set(["price"]));
    expect(twice.history).toHaveLength(1);
  });
});

describe("rows and editing", () => {
  const rows = [
    { source: "https://a.test/1", row: { title: "=HYPERLINK(\"x\")", price: "$5", tags: ["a", "b"] } },
    { source: "https://a.test/2", row: { title: "Plain, with comma", price: null, tags: [] } },
  ];
  const r = recipe({ fields: [field("title", "a"), field("price", "b"), field("tags", "c", { multiple: true })] });
  it("escapes formulas in CSV and joins multiple values", () => {
    const csv = rowsCsv(r, rows, false);
    expect(csv.split("\r\n")[0]).toBe("title,price,tags");
    expect(csv).toContain("\"'=HYPERLINK(\"\"x\"\")\"");
    expect(csv).toContain("a | b");
    expect(csv).toContain('"Plain, with comma",,');
    expect(rowsCsv(r, rows, true).split("\r\n")[0]).toBe("source,title,price,tags");
  });
  it("writes JSONL with optional source", () => {
    const lines = rowsJsonl(rows, true).trim().split("\n").map((l) => JSON.parse(l));
    expect(lines[0].source).toBe("https://a.test/1");
    expect(lines[0].tags).toEqual(["a", "b"]);
    expect(Object.keys(JSON.parse(rowsJsonl(rows, false).split("\n")[0]))).not.toContain("source");
  });
  it("parses URL lists", () => {
    const text = "https://a.test/1\n\nftp://x\njavascript:alert(1)\nhttps://a.test/1\n  https://b.test/2  \n" + Array.from({ length: 40 }, (_, i) => `https://c.test/${i}`).join("\n");
    const urls = parseUrls(text);
    expect(urls.slice(0, 2)).toEqual(["https://a.test/1", "https://b.test/2"]);
    expect(urls).toHaveLength(20);
  });
  it("names new fields uniquely", () => {
    expect(newField(r).name).toBe("field_4");
    expect(uniqueName(r, "title", 1)).toBe("title_2");
    expect(uniqueName(r, "title", 0)).toBe("title");
  });
});
