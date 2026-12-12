import type { MediaInfo } from "./types";

const VIDEO = new Set(["mp4", "m4v", "webm", "mov", "ogv", "mkv"]);
const AUDIO = new Set(["mp3", "m4a", "aac", "ogg", "oga", "opus", "wav", "flac"]);

export type MediaKind = MediaInfo["kind"];

/** What a URL (and optional MIME type) is, going by its extension and type. Mirrors the backend. */
export function mediaKindOf(url: string, mime = ""): MediaKind | null {
  const type = mime.split(";")[0].trim().toLowerCase();
  let ext = "";
  try {
    const last = new URL(url).pathname.split("/").pop() ?? "";
    ext = last.includes(".") ? last.split(".").pop()!.toLowerCase() : "";
  } catch { /* not a URL */ }
  if (ext === "m3u8" || ["application/vnd.apple.mpegurl", "application/x-mpegurl", "audio/mpegurl"].includes(type)) return "hls";
  if (ext === "mpd" || type === "application/dash+xml") return "dash";
  if (VIDEO.has(ext) || type.startsWith("video/")) return "video";
  if (AUDIO.has(ext) || type.startsWith("audio/")) return "audio";
  return null;
}

/** Kinds Quarri can play itself. DASH and third-party embeds are listed but opened at the source. */
export const playable = (k: MediaKind) => k === "video" || k === "audio" || k === "hls";
export const downloadable = (k: MediaKind) => k === "video" || k === "audio";

/** Same-origin URL the player loads, so the browser never contacts the source directly. */
export const fileSrc = (url: string) => `/api/media?kind=file&url=${encodeURIComponent(url)}`;
export const hlsSrc = (url: string) => `/api/hls?url=${encodeURIComponent(url)}`;

export function mediaTitle(m: Pick<MediaInfo, "url" | "title">): string {
  if (m.title) return m.title;
  try {
    const last = decodeURIComponent(new URL(m.url).pathname.split("/").filter(Boolean).pop() ?? "");
    return last || new URL(m.url).hostname;
  } catch { return m.url; }
}

export const KIND_LABEL: Record<MediaKind, string> = {
  video: "video", audio: "audio", hls: "stream", dash: "dash stream", embed: "embed",
};
