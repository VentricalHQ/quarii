import { useEffect, useRef, useState } from "react";
import { fileSrc, hlsSrc, mediaTitle } from "../media";
import type { MediaInfo } from "../types";

/** Ask the server why a stream did not load, so the message is specific (DRM, blocked, robots.txt…). */
async function explain(src: string, fallback: string): Promise<string> {
  try {
    const r = await fetch(src, { headers: { Range: "bytes=0-0" } });
    if (r.ok) return fallback;
    const j = await r.json().catch(() => ({}));
    return typeof j.detail === "string" ? j.detail : fallback;
  } catch {
    return "Could not reach the Quarri server.";
  }
}

export function Player({ media, showTitle = true }: { media: MediaInfo; showTitle?: boolean }) {
  const ref = useRef<HTMLVideoElement | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [live, setLive] = useState(false);
  const isHls = media.kind === "hls";
  const src = isHls ? hlsSrc(media.url) : fileSrc(media.url);

  useEffect(() => {
    setErr(null); setLive(false);
    const el = ref.current;
    if (!el || !isHls) return;
    let dead = false;
    let hls: { destroy(): void } | undefined;
    import("hls.js").then(({ default: Hls }) => {
      if (dead) return;
      if (Hls.isSupported()) {
        const h = new Hls();
        hls = h;
        h.on(Hls.Events.LEVEL_LOADED, (_e, d) => setLive(!!d.details.live));
        h.on(Hls.Events.ERROR, (_e, data) => {
          if (data.fatal) explain(src, "This stream stopped or uses a format this browser cannot play.").then((m) => !dead && setErr(m));
        });
        h.loadSource(src);
        h.attachMedia(el);
      } else if (el.canPlayType("application/vnd.apple.mpegurl")) {
        el.src = src;
      } else {
        setErr("This browser cannot play streams.");
      }
    });
    return () => { dead = true; hls?.destroy(); el.removeAttribute("src"); el.load(); };
  }, [src, isHls]);

  const audio = media.kind === "audio";
  const common = {
    controls: true, playsInline: true, preload: "metadata" as const, "aria-label": mediaTitle(media),
    onError: () => { if (!isHls) explain(src, "This browser cannot play that format. Try Download instead.").then(setErr); },
  };

  return (
    <div className="player">
      <div className="player-head">
        {showTitle ? <b>{mediaTitle(media)}</b> : <span className="muted">Now playing</span>}
        {live && <span className="live">live</span>}
      </div>
      {audio
        ? <audio key={src} src={src} {...common} ref={ref as unknown as React.RefObject<HTMLAudioElement>} />
        : <video key={src} src={isHls ? undefined : src} {...common} ref={ref} />}
      {err && <div className="notice err" role="alert">{err}</div>}
      <div className="player-foot">Played through Quarri; nothing is stored. <span className="u">{media.url}</span></div>
    </div>
  );
}
