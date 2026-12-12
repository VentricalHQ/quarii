import type { Item } from "./types";

export const BUNDLE_FORMAT = "quarri-bundle";
export const BUNDLE_VERSION = 2; // v2 adds endpoint items; v1 bundles still import
const MAX_BYTES = 100 * 1024 * 1024;

export interface Bundle { format: string; version: number; created: string; items: Item[] }

export function makeBundle(items: Item[]): Bundle {
  return { format: BUNDLE_FORMAT, version: BUNDLE_VERSION, created: new Date().toISOString(), items };
}

/** Parse and validate an uploaded bundle. Throws a readable Error if it is not one of ours. */
export function parseBundle(text: string): Item[] {
  if (text.length > MAX_BYTES) throw new Error("That file is too large to be a Quarri bundle.");
  let data: unknown;
  try {
    data = JSON.parse(text);
  } catch {
    throw new Error("That file is not valid JSON.");
  }
  const b = data as Partial<Bundle> | null;
  if (!b || b.format !== BUNDLE_FORMAT) throw new Error("That is not a Quarri bundle.");
  if (typeof b.version !== "number" || b.version > BUNDLE_VERSION) {
    throw new Error("This bundle was made by a newer version of Quarri.");
  }
  if (!Array.isArray(b.items)) throw new Error("The bundle has no items.");
  const items: Item[] = [];
  for (const raw of b.items as Partial<Item>[]) {
    if (!raw || (raw.kind !== "page" && raw.kind !== "discovery" && raw.kind !== "media" && raw.kind !== "crawl" && raw.kind !== "endpoint") || typeof raw.url !== "string" ||
        typeof raw.title !== "string" || typeof raw.host !== "string") continue; // skip malformed entries
    items.push({
      id: typeof raw.id === "string" ? raw.id : crypto.randomUUID(),
      kind: raw.kind,
      created: typeof raw.created === "number" ? raw.created : Date.now(),
      url: raw.url,
      host: raw.host,
      title: raw.title,
      exported: true,
      fetch: raw.fetch,
      findings: raw.findings,
      media: raw.media,
      endpoint: raw.endpoint && raw.endpoint.request
        ? { ...raw.endpoint, request: { ...raw.endpoint.request, allowPost: false } } // POST is never carried over
        : undefined,
      crawl: raw.crawl && (raw.crawl.state === "running" || raw.crawl.state === "queued")
        ? { ...raw.crawl, state: "interrupted" } // the job did not survive the tab
        : raw.crawl,
    });
  }
  if (!items.length) throw new Error("The bundle has no usable items.");
  return items;
}

export function downloadText(filename: string, text: string, type = "application/json") {
  const a = document.createElement("a");
  a.href = URL.createObjectURL(new Blob([text], { type }));
  a.download = filename;
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 1000);
}

export function bundleFilename(): string {
  return `quarri-${new Date().toISOString().slice(0, 10)}.quarri.json`;
}
