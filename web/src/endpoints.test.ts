import { describe, expect, it } from "vitest";
import { makeBundle, parseBundle } from "./bundle";
import {
  availableViews, capResult, defaultView, endpointCandidates, fillPath, missingRequired, requestFromOperation,
  requestFromUrl, tableFrom,
} from "./endpoints";
import type { EndpointResult, Item } from "./types";

const res = (kind: EndpointResult["kind"], data: unknown): EndpointResult => ({
  request_url: "https://x.com/a", method: "GET", status: 200, content_type: "application/json", bytes: 1,
  truncated: false, elapsed_ms: 1, redirects: [], kind, data,
});

describe("endpoint helpers", () => {
  it("fills path params and flags missing required ones", () => {
    const r = requestFromOperation({
      method: "GET", path: "/pets/{id}", base: "https://api.x.com/v2/", summary: "", has_body: false,
      params: [{ name: "id", in: "path", required: true, type: "string", description: "" },
               { name: "limit", in: "query", required: false, type: "integer", default: 10, description: "" }],
    });
    expect(r.url).toBe("https://api.x.com/v2/pets/{id}");
    expect(missingRequired(r)).toEqual(["id"]);
    r.params[0].value = "a b/c";
    expect(fillPath(r.url, r.params)).toBe("https://api.x.com/v2/pets/a%20b%2Fc");
    expect(r.params[1].value).toBe("10");
  });
  it("splits a typed URL into query parameters", () => {
    const r = requestFromUrl("https://x.com/api?page=2&q=a%20b");
    expect(r.url).toBe("https://x.com/api");
    expect(r.params.map((p) => [p.name, p.value])).toEqual([["page", "2"], ["q", "a b"]]);
    expect(r.allowPost).toBe(false);
  });
  it("lists only explorable findings", () => {
    const f = (kind: string, url: string | null) => ({ kind, url, label: kind, note: "" });
    expect(endpointCandidates([f("feed", "https://x/f"), f("search", "https://x/s?q={query}"), f("sitemap", null), f("internal_endpoint", "https://x/j")]).map((x) => x.kind))
      .toEqual(["feed", "internal_endpoint"]);
  });
  it("finds the table inside a JSON value", () => {
    expect(tableFrom([{ a: 1, b: 2 }, { a: 3, c: 4 }])?.columns).toEqual(["a", "b", "c"]);
    const nested = tableFrom({ meta: 1, data: { items: [{ id: 1 }, { id: 2 }] } });
    expect(nested?.path).toBe("data.items");
    expect(tableFrom({ items: [{ id: 1 }] })?.rows).toHaveLength(1);
    expect(tableFrom({ a: 1 })).toBeNull();
    expect(tableFrom([1, 2, 3])).toBeNull();
  });
  it("chooses views per result kind", () => {
    expect(defaultView(res("feed", {}))).toBe("entries");
    expect(defaultView(res("json", [{ a: 1 }]))).toBe("table");
    expect(defaultView(res("json", { a: 1 }))).toBe("tree");
    expect(availableViews(res("text", "x"))).toEqual(["raw"]);
  });
  it("shortens big results for the session copy", () => {
    const big = res("json", Array.from({ length: 5000 }, (_, i) => ({ i, pad: "x".repeat(200) })));
    const out = capResult(big);
    expect(out.stored_truncated).toBe(true);
    expect((out.data as unknown[]).length).toBe(100);
    expect(capResult(res("json", [{ a: 1 }])).stored_truncated).toBeUndefined();
  });
});

describe("bundle v2", () => {
  const ep: Item = {
    id: "e", kind: "endpoint", created: 1, url: "https://x.com/a", host: "x.com", title: "GET /a", exported: false,
    endpoint: { view: "tree", request: { url: "https://x.com/a", method: "POST", params: [], allowPost: true } },
  };
  it("keeps endpoints but never carries POST permission over", () => {
    const out = parseBundle(JSON.stringify(makeBundle([ep])));
    expect(out[0].kind).toBe("endpoint");
    expect(out[0].endpoint?.request.allowPost).toBe(false);
    expect(JSON.parse(JSON.stringify(makeBundle([ep]))).version).toBe(4);
  });
  it("still imports version 1 bundles", () => {
    const v1 = { format: "quarri-bundle", version: 1, created: "", items: [{ id: "p", kind: "page", created: 1, url: "https://x.com/", host: "x.com", title: "T" }] };
    expect(parseBundle(JSON.stringify(v1))[0].title).toBe("T");
  });
});
