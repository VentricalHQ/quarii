import { describe, expect, it } from "vitest";
import { downloadable, fileSrc, hlsSrc, mediaKindOf, mediaTitle, playable } from "./media";

describe("mediaKindOf", () => {
  it("recognises files, streams and types", () => {
    expect(mediaKindOf("https://x.com/a/clip.MP4?token=1")).toBe("video");
    expect(mediaKindOf("https://x.com/talk.mp3")).toBe("audio");
    expect(mediaKindOf("https://x.com/live/index.m3u8")).toBe("hls");
    expect(mediaKindOf("https://x.com/stream", "application/vnd.apple.mpegurl; charset=utf-8")).toBe("hls");
    expect(mediaKindOf("https://x.com/a.mpd")).toBe("dash");
    expect(mediaKindOf("https://x.com/blob", "video/webm")).toBe("video");
  });
  it("ignores pages and things that only look like media", () => {
    expect(mediaKindOf("https://x.com/page.html")).toBeNull();
    expect(mediaKindOf("https://x.com/mp4")).toBeNull();
    expect(mediaKindOf("not a url")).toBeNull();
  });
});

describe("playback urls", () => {
  it("always go through Quarri's own origin, fully encoded", () => {
    expect(fileSrc("https://x.com/a b.mp4?x=1&y=2")).toBe("/api/media?kind=file&url=https%3A%2F%2Fx.com%2Fa%20b.mp4%3Fx%3D1%26y%3D2");
    expect(hlsSrc("https://x.com/i.m3u8")).toBe("/api/hls?url=https%3A%2F%2Fx.com%2Fi.m3u8");
  });
  it("knows what can be played and downloaded", () => {
    expect([playable("hls"), playable("embed"), playable("dash")]).toEqual([true, false, false]);
    expect([downloadable("video"), downloadable("hls")]).toEqual([true, false]);
  });
  it("titles from the file name when the page gave none", () => {
    expect(mediaTitle({ url: "https://x.com/a/My%20Talk.mp4", title: "" })).toBe("My Talk.mp4");
    expect(mediaTitle({ url: "https://x.com/a.mp4", title: "Debate" })).toBe("Debate");
  });
});
