import type {
  EndpointParam, EndpointRecord, EndpointRequest, EndpointResult, Feed, Finding, OpenApiOperation, SitemapData,
} from "./types";

const STORE_LIMIT = 400_000; // characters of JSON kept in a saved endpoint item

/** Replace {name} placeholders in a path with the path parameter values. */
export function fillPath(url: string, params: EndpointParam[]): string {
  let out = url;
  for (const p of params) {
    if (p.in === "path") out = out.split(`{${p.name}}`).join(encodeURIComponent(p.value));
  }
  return out;
}

export function missingRequired(r: EndpointRequest): string[] {
  return r.params.filter((p) => p.required && p.value === "").map((p) => p.name);
}

/** The endpoints worth exploring among a site's findings. */
export function endpointCandidates(findings: Finding[]): Finding[] {
  return findings.filter((f) => f.url && ["feed", "sitemap", "documented_api", "internal_endpoint"].includes(f.kind));
}

export function requestFromUrl(url: string): EndpointRequest {
  let params: EndpointParam[] = [];
  let base = url;
  try {
    const u = new URL(url);
    params = [...u.searchParams.entries()].map(([name, value]) => ({ name, value, in: "query" as const }));
    u.search = "";
    base = u.toString();
  } catch { /* leave as typed */ }
  return { url: base, method: "GET", params, allowPost: false };
}

export function requestFromOperation(op: OpenApiOperation): EndpointRequest {
  const base = op.base.replace(/\/+$/, "");
  return {
    url: base + op.path,
    method: op.method === "POST" ? "POST" : "GET",
    allowPost: false,
    body: op.has_body ? "{}" : undefined,
    params: op.params.map((p) => ({
      name: p.name, in: p.in === "path" ? "path" : "query",
      value: p.default !== undefined && p.default !== null ? String(p.default) : p.enum?.length ? String(p.enum[0]) : "",
      required: p.required, note: [p.type, p.description].filter(Boolean).join(" · "),
    })),
  };
}

export const operationRunnable = (op: OpenApiOperation) => op.method === "GET" || op.method === "POST";

export function cellText(v: unknown): string {
  if (v === null || v === undefined) return "";
  if (typeof v === "object") { const s = JSON.stringify(v); return s.length > 120 ? `${s.slice(0, 117)}…` : s; }
  return String(v);
}

export interface TableShape { path: string; columns: string[]; rows: Record<string, unknown>[] }

const isRow = (x: unknown): x is Record<string, unknown> => !!x && typeof x === "object" && !Array.isArray(x);

/** Find the array of records in a JSON value (the value itself, or the first one a level or two down). */
export function tableFrom(data: unknown, maxCols = 12): TableShape | null {
  const asTable = (arr: unknown[], path: string): TableShape | null => {
    const rows = arr.filter(isRow);
    if (rows.length < 1 || rows.length < arr.length / 2) return null;
    const cols: string[] = [];
    for (const r of rows.slice(0, 200)) for (const k of Object.keys(r)) if (!cols.includes(k)) cols.push(k);
    return { path, columns: cols.slice(0, maxCols), rows };
  };
  if (Array.isArray(data)) return asTable(data, "$");
  if (!isRow(data)) return null;
  for (const [k, v] of Object.entries(data)) if (Array.isArray(v)) { const t = asTable(v, k); if (t) return t; }
  for (const [k, v] of Object.entries(data)) {
    if (!isRow(v)) continue;
    for (const [k2, v2] of Object.entries(v)) if (Array.isArray(v2)) { const t = asTable(v2, `${k}.${k2}`); if (t) return t; }
  }
  return null;
}

export function defaultView(res: EndpointResult): EndpointRecord["view"] {
  if (res.kind === "feed") return "entries";
  if (res.kind === "json") return tableFrom(res.data) ? "table" : "tree";
  if (res.kind === "sitemap") return "entries";
  return "raw";
}

export function availableViews(res: EndpointResult): EndpointRecord["view"][] {
  if (res.kind === "feed" || res.kind === "sitemap") return ["entries", "tree", "raw"];
  if (res.kind === "json") return tableFrom(res.data) ? ["table", "tree", "raw"] : ["tree", "raw"];
  return ["raw"];
}

/** Shorten a result so a saved endpoint item stays small. */
export function capResult(res: EndpointResult): EndpointResult {
  if (JSON.stringify(res.data).length <= STORE_LIMIT) return res;
  let data: unknown = res.data;
  if (res.kind === "feed") {
    const f = res.data as Feed;
    data = { ...f, entries: f.entries.slice(0, 100) };
  } else if (res.kind === "sitemap") {
    const s = res.data as SitemapData;
    data = { ...s, items: s.items.slice(0, 2000) };
  } else if (res.kind === "text") {
    data = String(res.data).slice(0, STORE_LIMIT);
  } else if (Array.isArray(res.data)) {
    data = res.data.slice(0, 100);
  } else if (isRow(res.data)) {
    const o: Record<string, unknown> = {};
    for (const [k, v] of Object.entries(res.data)) o[k] = Array.isArray(v) ? v.slice(0, 100) : v;
    data = o;
  }
  if (JSON.stringify(data).length > STORE_LIMIT) data = "(too large to keep in the session; run it again to see the data)";
  return { ...res, data, stored_truncated: true };
}

export function rawText(res: EndpointResult): string {
  return typeof res.data === "string" ? res.data : JSON.stringify(res.data, null, 2);
}
