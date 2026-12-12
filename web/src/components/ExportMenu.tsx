import { useEffect, useRef } from "react";
import { downloadText } from "../bundle";
import { Icon } from "../Icon";
import { safeName } from "../export";

export interface ExportOption { label: string; run: () => void; disabled?: boolean }

const MIME = { csv: "text/csv;charset=utf-8", jsonl: "application/x-ndjson", md: "text/markdown;charset=utf-8", json: "application/json" } as const;

/** Save text as a file in the given format. */
export function saveAs(base: string, ext: keyof typeof MIME, text: string) {
  downloadText(`${safeName(base)}.${ext}`, text, MIME[ext]);
}

/** A small "Export" dropdown. Closes when you pick something or click elsewhere. */
export function ExportMenu({ options, label = "Export", ghost = true }: { options: ExportOption[]; label?: string; ghost?: boolean }) {
  const ref = useRef<HTMLDetailsElement | null>(null);
  useEffect(() => {
    const close = (e: MouseEvent) => { if (ref.current?.open && !ref.current.contains(e.target as Node)) ref.current.open = false; };
    document.addEventListener("click", close);
    return () => document.removeEventListener("click", close);
  }, []);
  return (
    <details className="menu" ref={ref}>
      <summary className={`btn${ghost ? " ghost" : ""} sm`}><Icon name="down" />{label}</summary>
      <div className="menu-pop" role="menu">
        {options.map((o) => (
          <button key={o.label} role="menuitem" disabled={o.disabled} onClick={() => { o.run(); if (ref.current) ref.current.open = false; }}>{o.label}</button>
        ))}
      </div>
    </details>
  );
}
