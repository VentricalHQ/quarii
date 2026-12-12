/** Quarri mark: three nested terraces, seen from above. `tile` draws the ink app-icon square. */
function Shapes({ tile }: { tile: boolean }) {
  const c = tile ? "#fff" : "currentColor";
  return (
    <>
      <rect className="l l1" style={{ ["--o" as string]: 0.35 }} x="11" y="11" width="42" height="42" rx="7" fill="none" stroke={c} strokeWidth="3" opacity="0.35" />
      <rect className="l l2" style={{ ["--o" as string]: 0.65 }} x="18" y="18" width="28" height="28" rx="5" fill="none" stroke={c} strokeWidth="3" opacity="0.65" />
      <rect className="l l3" style={{ ["--o" as string]: 1 }} x="25" y="25" width="14" height="14" rx="3" fill={c} />
    </>
  );
}

export function Logo({ size = 28 }: { size?: number }) {
  return (
    <svg viewBox="0 0 64 64" width={size} height={size} role="img" aria-label="Quarri">
      <rect width="64" height="64" rx="16" fill="#0E0D0B" />
      <Shapes tile />
    </svg>
  );
}

/** The loader: the terraces fill in one after another, as if the pit is being dug out. */
export function Loader({ size = 16, tile = false, label }: { size?: number; tile?: boolean; label?: string }) {
  return (
    <svg className="loader" viewBox="0 0 64 64" width={size} height={size} role="img" aria-label={label ?? "Loading"}>
      {tile && <rect width="64" height="64" rx="16" fill="#0E0D0B" />}
      <Shapes tile={tile} />
    </svg>
  );
}
