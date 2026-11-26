/**
 * Normalize Even Hub events into a small gesture vocabulary.
 *
 * Event codes (SDK 0.0.16 OsEventTypeList): 0 click, 1 scroll top,
 * 2 scroll bottom, 3 double click, 4/5 foreground enter/exit, 9/10 long
 * press start/release. Protobuf→JSON drops zero values, so a text/sys event
 * with no eventType is a click.
 *
 * Sys events also carry eventSource (EventSourceType): 1 right temple,
 * 2 ring, 3 left temple. It is passed along so approvals can use
 * left = allow / right = deny.
 */
import type { EvenAppBridge, EvenHubEvent } from "@evenrealities/even_hub_sdk";

export type Gesture =
  | "tap"
  | "double"
  | "up"
  | "down"
  | "hold"
  | "release"
  | "foreground"
  | "background";

export type Side = "left" | "right" | "ring";

const SOURCES: Record<number, Side> = { 1: "right", 2: "ring", 3: "left" };

/** eventSource may arrive as the number or the enum name (e.g. TOUCH_EVENT_FROM_GLASSES_L). */
function toSide(raw: unknown): Side | undefined {
  if (raw === undefined || raw === null) return undefined;
  if (typeof raw === "string" && !/^\d+$/.test(raw)) {
    if (/GLASSES_L$/i.test(raw)) return "left";
    if (/GLASSES_R$/i.test(raw)) return "right";
    if (/RING$/i.test(raw)) return "ring";
    return undefined;
  }
  return SOURCES[Number(raw)];
}

const CODES: Record<number, Gesture> = {
  0: "tap",
  1: "up",
  2: "down",
  3: "double",
  4: "foreground",
  5: "background",
  9: "hold",
  10: "release",
};

function toBytes(v: unknown): Uint8Array | null {
  if (v instanceof Uint8Array) return v;
  if (v instanceof ArrayBuffer) return new Uint8Array(v);
  if (Array.isArray(v)) return Uint8Array.from(v as number[]);
  if (typeof v === "string") {
    try {
      const bin = atob(v);
      const out = new Uint8Array(bin.length);
      for (let i = 0; i < bin.length; i++) out[i] = bin.charCodeAt(i);
      return out;
    } catch {
      return null;
    }
  }
  return null;
}

export function wireInput(
  bridge: EvenAppBridge,
  onGesture: (g: Gesture, side?: Side) => void,
  onAudio: (pcm: Int16Array) => void,
): () => void {
  return bridge.onEvenHubEvent((evt: EvenHubEvent) => {
    const src = (evt.textEvent ?? evt.listEvent ?? evt.sysEvent) as
      | { eventType?: unknown; eventSource?: unknown }
      | undefined;
    if (src && !(evt.sysEvent && (evt.sysEvent as { imuData?: unknown }).imuData)) {
      const raw = src.eventType;
      const code = raw === undefined || raw === null ? 0 : Number(raw);
      const g = CODES[code];
      const rawSide = src.eventSource ?? (evt.sysEvent as { eventSource?: unknown } | undefined)?.eventSource;
      const side = toSide(rawSide);
      if (g) onGesture(g, side);
    }
    const pcm = (evt.audioEvent as { audioPcm?: unknown } | undefined)?.audioPcm;
    if (pcm) {
      const bytes = toBytes(pcm);
      if (bytes && bytes.byteLength >= 2) {
        // Int16Array needs 2-byte alignment; copy when the view is misaligned.
        const aligned = bytes.byteOffset % 2 === 0 ? bytes : bytes.slice();
        onAudio(new Int16Array(aligned.buffer, aligned.byteOffset, aligned.byteLength >> 1));
      }
    }
  });
}
