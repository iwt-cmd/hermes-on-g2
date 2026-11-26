/** WebSocket + HTTP client for hermes-g2-bridge. Reconnects forever. */
import type { Settings } from "./config";

export type SessionSummary = {
  id: string;
  title: string;
  source?: string;
  last_active?: number | string;
  running?: boolean;
};

export type ChatMessage = { role: "user" | "assistant"; text: string };

export type Approval = {
  request_id: string;
  command: string;
  description: string;
  choices: string[];
};

export type BridgeMsg =
  | { t: "hello"; fake?: boolean }
  | { t: "sessions"; items: SessionSummary[] }
  | { t: "session"; id: string; title: string; source?: string; running: boolean; messages: ChatMessage[]; approvals: (Approval & { t: "approval" })[] }
  | { t: "start" }
  | { t: "delta"; text: string }
  | { t: "interim"; text: string }
  | { t: "complete"; text: string }
  | { t: "tool"; phase: string; name: string; summary: string }
  | ({ t: "approval" } & Approval)
  | { t: "approval_cleared"; request_id: string }
  | { t: "clarify"; request_id: string; question: string }
  | { t: "status"; text: string }
  | { t: "error"; text: string }
  | { t: "turn_end" }
  | { t: "ack"; op: string }
  | { t: "pong" };

export type ConnState = "connecting" | "open" | "closed" | "unauthorized";

export class BridgeClient {
  private ws: WebSocket | null = null;
  private backoff = 1000;
  private stopped = false;
  private settings: Settings;

  constructor(
    settings: Settings,
    private onMessage: (m: BridgeMsg) => void,
    private onState: (s: ConnState) => void,
  ) {
    this.settings = settings;
  }

  get httpBase() {
    return this.settings.bridgeUrl.replace(/^ws/, "http");
  }

  private get wsUrl() {
    const base = this.settings.bridgeUrl.replace(/^http/, "ws");
    return `${base}/g2?token=${encodeURIComponent(this.settings.bridgeToken)}`;
  }

  start() {
    this.stopped = false;
    this.connect();
  }

  restart(settings: Settings) {
    this.settings = settings;
    this.ws?.close();
    this.backoff = 1000;
    if (this.stopped) this.start();
  }

  stop() {
    this.stopped = true;
    this.ws?.close();
  }

  private connect() {
    if (this.stopped) return;
    if (!this.settings.bridgeUrl || !this.settings.bridgeToken) {
      this.onState("unauthorized");
      return;
    }
    this.onState("connecting");
    let ws: WebSocket;
    try {
      ws = new WebSocket(this.wsUrl);
    } catch {
      this.scheduleReconnect();
      return;
    }
    this.ws = ws;
    ws.onopen = () => {
      this.backoff = 1000;
      this.onState("open");
    };
    ws.onmessage = (ev) => {
      try {
        this.onMessage(JSON.parse(String(ev.data)) as BridgeMsg);
      } catch (e) {
        console.warn("bad bridge frame", e);
      }
    };
    ws.onclose = (ev) => {
      if (this.ws !== ws) return;
      this.ws = null;
      this.onState(ev.code === 4401 ? "unauthorized" : "closed");
      if (ev.code !== 4401) this.scheduleReconnect();
    };
  }

  private scheduleReconnect() {
    if (this.stopped) return;
    setTimeout(() => this.connect(), this.backoff);
    this.backoff = Math.min(this.backoff * 2, 15000);
  }

  send(op: Record<string, unknown>): boolean {
    if (this.ws?.readyState !== WebSocket.OPEN) return false;
    this.ws.send(JSON.stringify(op));
    return true;
  }

  async transcribe(wav: ArrayBuffer): Promise<string> {
    const form = new FormData();
    form.append("audio", new Blob([wav], { type: "audio/wav" }), "clip.wav");
    const res = await fetch(`${this.httpBase}/asr`, {
      method: "POST",
      headers: { authorization: `Bearer ${this.settings.bridgeToken}` },
      body: form,
    });
    if (!res.ok) throw new Error(`asr ${res.status}: ${(await res.text()).slice(0, 120)}`);
    const json = (await res.json()) as { text?: string };
    return json.text ?? "";
  }
}
