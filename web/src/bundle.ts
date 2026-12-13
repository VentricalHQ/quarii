import { cleanRecipe } from "./recipes";
import type { Item } from "./types";

export const BUNDLE_FORMAT = "quarri-bundle";
export const BUNDLE_VERSION = 4; // v2 added endpoint items, v3 research items, v4 recipe items; older bundles still import
const MAX_BYTES = 100 * 1024 * 1024;

export interface Bundle { format: string; version: number; created: string; items: Item[] }

export function makeBundle(items: Item[]): Bundle {
  return { format: BUNDLE_FORMAT, version: BUNDLE_VERSION, created: new Date().toISOString(), items };
}

function cleanResearch(r: Item["research"] | undefined): Item["research"] {
  if (!r || typeof r.topic !== "string" || !Array.isArray(r.sources)) return undefined;
  return {
    ...r,
    providers: Array.isArray(r.providers) ? r.providers : [],
    warnings: Array.isArray(r.warnings) ? r.warnings : [],
    answers: Array.isArray(r.answers) ? r.answers : [],
    sources: r.sources.filter((s) => s && typeof s.id === "string" && typeof s.url === "string" && s.fetch && s.provenance),
  };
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
    if (!raw || (raw.kind !== "page" && raw.kind !== "discovery" && raw.kind !== "media" && raw.kind !== "crawl" && raw.kind !== "endpoint" && raw.kind !== "research" && raw.kind !== "recipe") || typeof raw.url !== "string" ||
        typeof raw.title !== "string" || typeof raw.host !== "string") continue; // skip malformed entries
    if (raw.kind === "research" && !cleanResearch(raw.research)) continue; // a research item without a record is useless
    const recipe = raw.kind === "recipe" ? cleanRecipe(raw.recipe) : null;
    if (raw.kind === "recipe" && !recipe) continue; // a recipe item without a usable recipe is useless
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
      research: cleanResearch(raw.research),
      recipe: recipe ?? undefined,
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
