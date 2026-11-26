/** Layout + behaviour knobs. Lens metrics are estimates: tune in the simulator. */
export const LENS = {
  width: 576,
  height: 288,
  statusHeight: 36,
  /** Characters per wrapped line in the body container (firmware font is proportional). */
  cols: 54,
  /** Lines per body page; keep pages ≤ one screen so swipes map to page flips. */
  rows: 8,
  /** Picker shows this many sessions at once. */
  pickerRows: 7,
};

export const BEHAVIOUR = {
  /** Show the transcript and ask for a tap before sending it to Hermes. */
  confirmBeforeSend: true,
  /** Auto-stop recording after this many seconds. */
  maxRecordSeconds: 60,
  /** Minimum gap between lens updates per container while streaming. */
  renderIntervalMs: 250,
  /** Only the most recent N messages are laid out (older ones are reachable in the browser). */
  maxMessages: 16,
};

export type Settings = { bridgeUrl: string; bridgeToken: string };

/**
 * Bridge URL + token. Defaults come from app/.env.local at build time; the
 * phone-side settings form can override them (stored via the Even app's
 * local storage) so a packed build doesn't have to carry the token.
 */
export const DEFAULT_SETTINGS: Settings = {
  bridgeUrl: (import.meta.env.VITE_BRIDGE_URL ?? "").replace(/\/+$/, ""),
  bridgeToken: import.meta.env.VITE_BRIDGE_TOKEN ?? "",
};
