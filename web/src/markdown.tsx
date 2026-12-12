import type { ReactNode } from "react";

export type Block =
  | { type: "heading"; level: number; text: string }
  | { type: "paragraph"; text: string }
  | { type: "list"; ordered: boolean; items: string[] }
  | { type: "pre"; text: string };

export function slug(text: string): string {
  return text.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "") || "section";
}

/** A deliberately small markdown reader for extracted article text. It never produces HTML. */
export function parseMarkdown(src: string): Block[] {
  const blocks: Block[] = [];
  const lines = src.replace(/\r/g, "").split("\n");
  let para: string[] = [];
  let list: { ordered: boolean; items: string[] } | null = null;
  let pre: string[] | null = null;
  const flushPara = () => { if (para.length) { blocks.push({ type: "paragraph", text: para.join(" ") }); para = []; } };
  const flushList = () => { if (list) { blocks.push({ type: "list", ...list }); list = null; } };

  for (const line of lines) {
    if (line.trim().startsWith("```")) {
      if (pre) { blocks.push({ type: "pre", text: pre.join("\n") }); pre = null; }
      else { flushPara(); flushList(); pre = []; }
      continue;
    }
    if (pre) { pre.push(line); continue; }
    const h = /^(#{1,6})\s+(.*)$/.exec(line);
    const li = /^\s*(?:[-*+]|(\d+)[.)])\s+(.*)$/.exec(line);
    if (h) { flushPara(); flushList(); blocks.push({ type: "heading", level: h[1].length, text: h[2].trim() }); }
    else if (li) {
      flushPara();
      const ordered = li[1] !== undefined;
      if (!list || list.ordered !== ordered) { flushList(); list = { ordered, items: [] }; }
      list.items.push(li[2].trim());
    } else if (/^\s*\|/.test(line)) { flushPara(); flushList(); blocks.push({ type: "pre", text: line }); }
    else if (!line.trim()) { flushPara(); flushList(); }
    else { flushList(); para.push(line.trim()); }
  }
  if (pre) blocks.push({ type: "pre", text: pre.join("\n") });
  flushPara(); flushList();

  // Merge consecutive table rows into one block.
  const merged: Block[] = [];
  for (const b of blocks) {
    const prev = merged[merged.length - 1];
    if (b.type === "pre" && prev?.type === "pre" && b.text.startsWith("|") && prev.text.startsWith("|")) {
      prev.text += "\n" + b.text;
    } else merged.push(b);
  }
  return merged;
}

/** Clean inline markdown for display. Output is React text nodes only, never HTML. */
export function cleanInline(text: string): string {
  return text
    .replace(/<\/?[a-z][^>]*>/gi, "") // stray HTML such as <sup>
    .replace(/\\\[(?:\d+|edit|citation needed)\\\]/gi, "") // footnote markers and [edit] links
    .replace(/\\([\\`*_{}[\]()#+\-.!])/g, "$1") // unescape markdown escapes
    .replace(/\s{2,}/g, " ")
    .trim();
}

export function renderInline(text: string): ReactNode[] {
  return cleanInline(text)
    .split(/(\*\*[^*]+\*\*|\*[^*\s][^*]*\*)/g)
    .filter(Boolean)
    .map((part, i) =>
      part.startsWith("**") && part.endsWith("**") && part.length > 4 ? <strong key={i}>{part.slice(2, -2)}</strong>
      : part.startsWith("*") && part.endsWith("*") && part.length > 2 ? <em key={i}>{part.slice(1, -1)}</em>
      : part,
    );
}

export function wordCount(text: string): number {
  return text.trim() ? text.trim().split(/\s+/).length : 0;
}

export function Markdown({ text, skipTitle }: { text: string; skipTitle?: string | null }): ReactNode {
  let skipped = false;
  return parseMarkdown(text).map((b, i) => {
    if (b.type === "heading") {
      if (!skipped && skipTitle && b.text.trim() === skipTitle.trim()) { skipped = true; return null; }
      return <h5 key={i} id={slug(b.text)}>{renderInline(b.text)}</h5>;
    }
    if (b.type === "paragraph") return <p key={i}>{renderInline(b.text)}</p>;
    if (b.type === "list") {
      const Tag = b.ordered ? "ol" : "ul";
      return <Tag key={i}>{b.items.map((t, j) => <li key={j}>{renderInline(t)}</li>)}</Tag>;
    }
    return <pre key={i}>{b.text}</pre>;
  });
}
