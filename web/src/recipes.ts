import { toCsv, toJsonl } from "./export";
import type { HealChange, Recipe, RecipeBaseline, RecipeField, RecipeRow, RecipeValue } from "./types";

export const RECIPE_FORMAT = "quarri-recipe";
export const RECIPE_FILE_VERSION = 1;
export const MAX_FIELDS = 30;
export const MAX_SELECTOR = 300;
export const MAX_ITEMS = 1000;
export const MAX_PAGES = 10;
export const MAX_URLS = 20;
const EXTRACT = /^(text|href|src|attr:[A-Za-z_][A-Za-z0-9_:.-]{0,40})$/;

export const EXTRACT_CHOICES: { value: string; label: string }[] = [
  { value: "text", label: "text" }, { value: "href", label: "link (href)" }, { value: "src", label: "image (src)" },
  { value: "attr:title", label: "title attribute" }, { value: "attr:datetime", label: "datetime attribute" }, { value: "attr:content", label: "content attribute" },
];

const str = (v: unknown, max: number, fallback = ""): string => (typeof v === "string" ? v.slice(0, max) : fallback);
const num = (v: unknown, lo: number, hi: number, fallback: number): number =>
  typeof v === "number" && Number.isFinite(v) ? Math.min(hi, Math.max(lo, Math.round(v))) : fallback;
const strs = (v: unknown, n: number, max: number): string[] => (Array.isArray(v) ? v.filter((x): x is string => typeof x === "string").slice(0, n).map((x) => x.slice(0, max)) : []);

function cleanFingerprint(raw: unknown): RecipeField["fingerprint"] {
  if (!raw || typeof raw !== "object") return null;
  const f = raw as Record<string, unknown>;
  const attrs: Record<string, string> = {};
  if (f.attrs && typeof f.attrs === "object") {
    for (const [k, v] of Object.entries(f.attrs as Record<string, unknown>).slice(0, 8)) if (typeof v === "string") attrs[k.slice(0, 40)] = v.slice(0, 80);
  }
  const shape: Record<string, number> = {};
  if (f.shape && typeof f.shape === "object") {
    for (const [k, v] of Object.entries(f.shape as Record<string, unknown>).slice(0, 40)) if (typeof v === "number") shape[k.slice(0, 20)] = v;
  }
  return {
    tag: str(f.tag, 30), classes: strs(f.classes, 12, 80), attrs, ancestors: strs(f.ancestors, 6, 80),
    position: num(f.position, 0, 100000, 0), siblings: num(f.siblings, 0, 100000, 0),
    pattern: str(f.pattern, 20), text: str(f.text, 200), shape,
  };
}

/** Validate an untrusted recipe (from a file or a bundle) and clamp it to the same caps the server enforces.
 * Returns null when it is not usable. Selectors are only ever sent back to the server, never run in the browser. */
export function cleanRecipe(raw: unknown): Recipe | null {
  if (!raw || typeof raw !== "object") return null;
  const r = raw as Record<string, unknown>;
  if (typeof r.name !== "string" || !Array.isArray(r.fields)) return null;
  const mode = r.mode === "single" ? "single" : "list";
  const fields: RecipeField[] = [];
  const seen = new Set<string>();
  for (const f of r.fields.slice(0, MAX_FIELDS) as Record<string, unknown>[]) {
    if (!f || typeof f.name !== "string" || typeof f.selector !== "string" || !f.name.trim() || !f.selector.trim()) continue;
    const name = f.name.trim().slice(0, 60);
    if (seen.has(name) || f.selector.length > MAX_SELECTOR) continue;
    seen.add(name);
    fields.push({
      name, selector: f.selector.trim(), extract: typeof f.extract === "string" && EXTRACT.test(f.extract) ? f.extract : "text",
      multiple: f.multiple === true, required: f.required === true, examples: strs(f.examples, 5, 200),
      baseline_fill: typeof f.baseline_fill === "number" ? Math.min(1, Math.max(0, f.baseline_fill)) : null,
      fingerprint: cleanFingerprint(f.fingerprint),
    });
  }
  const item = typeof r.item === "string" && r.item.trim() && r.item.length <= MAX_SELECTOR ? r.item.trim() : null;
  if (!fields.length || (mode === "list" && !item)) return null;
  const history = Array.isArray(r.history) ? (r.history as Record<string, unknown>[]).filter((h) => h && typeof h.field === "string").slice(-50).map((h) => ({
    at: str(h.at, 40), field: str(h.field, 60), old: str(h.old, MAX_SELECTOR), new: str(h.new, MAX_SELECTOR), confidence: typeof h.confidence === "number" && Number.isFinite(h.confidence) ? Math.min(1, Math.max(0, h.confidence)) : 0,
  })) : [];
  return {
    version: 1, name: r.name.trim().slice(0, 100) || "Recipe", description: str(r.description, 500), url: str(r.url, 2048), mode, item,
    item_fingerprint: cleanFingerprint(r.item_fingerprint), fields,
    next: typeof r.next === "string" && r.next.trim() && r.next.length <= MAX_SELECTOR ? r.next.trim() : null,
    max_pages: num(r.max_pages, 1, MAX_PAGES, 1), max_items: num(r.max_items, 1, MAX_ITEMS, 200),
    baseline_items: typeof r.baseline_items === "number" ? num(r.baseline_items, 0, 100000, 0) : null, history,
  };
}

/** The standalone `.recipe.json` file. */
export function recipeFile(recipe: Recipe): string {
  return JSON.stringify({ format: RECIPE_FORMAT, version: RECIPE_FILE_VERSION, recipe }, null, 2);
}
export const recipeFilename = (recipe: Recipe) => `${recipe.name.replace(/[^A-Za-z0-9._-]+/g, "_").slice(0, 60) || "recipe"}.recipe.json`;

export function isRecipeFile(text: string): boolean {
  try { return (JSON.parse(text) as { format?: unknown })?.format === RECIPE_FORMAT; } catch { return false; }
}

export function parseRecipeFile(text: string): Recipe {
  if (text.length > 2 * 1024 * 1024) throw new Error("That file is too large to be a Quarri recipe.");
  let data: { format?: unknown; version?: unknown; recipe?: unknown } | null;
  try { data = JSON.parse(text); } catch { throw new Error("That file is not valid JSON."); }
  if (!data || data.format !== RECIPE_FORMAT) throw new Error("That is not a Quarri recipe file.");
  if (typeof data.version !== "number" || data.version > RECIPE_FILE_VERSION) throw new Error("This recipe was made by a newer version of Quarri.");
  const r = cleanRecipe(data.recipe);
  if (!r) throw new Error("The recipe in that file is not usable.");
  return r;
}

// ---- editing ----
export function newField(recipe: Recipe): RecipeField {
  let i = recipe.fields.length + 1;
  while (recipe.fields.some((f) => f.name === `field_${i}`)) i += 1;
  return { name: `field_${i}`, selector: "", extract: "text", multiple: false, required: false, examples: [], baseline_fill: null, fingerprint: null };
}

/** A field name another field does not already use. */
export function uniqueName(recipe: Recipe, wanted: string, except: number): string {
  const base = wanted.trim().slice(0, 60) || "field";
  let name = base, n = 2;
  while (recipe.fields.some((f, i) => i !== except && f.name === name)) name = `${base.slice(0, 55)}_${n++}`;
  return name;
}

export function selectorProblem(sel: string): string | null {
  if (!sel.trim()) return "Enter a CSS selector.";
  if (sel.length > MAX_SELECTOR) return `At most ${MAX_SELECTOR} characters.`;
  return null;
}

/** What a healthy run teaches the recipe: fill rates and a few example values, never the rows. */
export function applyBaseline(recipe: Recipe, b: RecipeBaseline): Recipe {
  return {
    ...recipe, baseline_items: b.items,
    fields: recipe.fields.map((f) => {
      const x = b.fields[f.name];
      return x ? { ...f, baseline_fill: x.fill_rate, examples: x.examples.length ? x.examples.slice(0, 5) : f.examples } : f;
    }),
  };
}

/** Apply the accepted repairs from a heal proposal to the recipe. Fields the user did not accept keep their old
 * selector. The proposal's new fingerprints and examples come with the accepted fields. */
export function acceptHeal(recipe: Recipe, proposed: Recipe, changes: HealChange[], accepted: Set<string>): Recipe {
  const ok = changes.filter((c) => c.status === "healed" && accepted.has(c.field));
  const names = new Set(ok.map((c) => c.field));
  const out: Recipe = {
    ...recipe,
    item: names.has("(items)") ? proposed.item : recipe.item,
    item_fingerprint: names.has("(items)") ? proposed.item_fingerprint : recipe.item_fingerprint,
    baseline_items: names.has("(items)") ? proposed.baseline_items : recipe.baseline_items,
    fields: recipe.fields.map((f) => (names.has(f.name) ? proposed.fields.find((p) => p.name === f.name) ?? f : f)),
    history: [...recipe.history, ...proposed.history.filter((h) => names.has(h.field) && !recipe.history.some((o) => o.at === h.at && o.field === h.field && o.new === h.new))].slice(-50),
  };
  return out;
}

// ---- rows ----
export const cellText = (v: RecipeValue | undefined): string => (Array.isArray(v) ? v.join(" | ") : v ?? "");

export interface SourcedRow { source: string; row: RecipeRow }

/** CSV of rows. Cells go through csvCell, so a value that starts with = + - or @ cannot run as a formula. */
export function rowsCsv(recipe: Recipe, rows: SourcedRow[], withSource: boolean): string {
  const names = recipe.fields.map((f) => f.name);
  return toCsv(withSource ? ["source", ...names] : names, rows.map((r) => [...(withSource ? [r.source] : []), ...names.map((n) => cellText(r.row[n]))]));
}
export const rowsJsonl = (rows: SourcedRow[], withSource: boolean): string => toJsonl(rows.map((r) => (withSource ? { source: r.source, ...r.row } : r.row)));

/** One URL per line, http(s) only, no duplicates, at most MAX_URLS. */
export function parseUrls(text: string): string[] {
  const out: string[] = [];
  for (const line of text.split(/\r?\n/)) {
    const t = line.trim();
    if (/^https?:\/\/\S+$/i.test(t) && !out.includes(t)) out.push(t);
  }
  return out.slice(0, MAX_URLS);
}

export const STATUS_TEXT: Record<string, string> = {
  ok: "ok", missing: "not found", collapsed: "mostly empty", pattern_changed: "values changed", empty: "empty",
};
export const confidenceLabel = (c: number, review: number) => `${Math.round(c * 100)}%${c < review ? " · needs review" : ""}`;
