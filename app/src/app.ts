/**
 * Glasses UI state machine.
 *
 * Chat view (default)
 *   swipe up/down  page through older / newer lines
 *   double-tap     start talking (double-tap or tap again to stop)
 *   hold           push-to-talk (release to stop), if the firmware sends it
 *   tap            open the chat picker
 * Approval pending
 *   left double-tap = allow once, right double-tap = deny
 *   (until the firmware has reported a temple side: tap = allow, double = deny;
 *   a double-tap from an unknown side or the ring always denies)
 * Confirm transcript
 *   tap = send, double-tap = discard
 * Picker
 *   swipe = move, tap = open, double-tap = back
 */
import { Recorder, cleanTranscript } from "./audio";
import type { Approval, BridgeClient, BridgeMsg, ConnState, SessionSummary } from "./bridge-client";
import { BEHAVIOUR, LENS } from "./config";
import type { Display } from "./display";
import type { Gesture, Side } from "./input";
import { clean, truncate, wrap } from "./text";

type Item = { kind: "user" | "assistant" | "tool" | "note"; text: string };
type Mode = "chat" | "picker" | "confirm";

export interface Mic {
  open(): Promise<boolean>;
  close(): Promise<boolean>;
}

export class HermesG2App {
  private mode: Mode = "chat";
  private conn: ConnState = "connecting";
  private session: { id: string; title: string; source?: string } | null = null;
  private items: Item[] = [];
  private streaming: Item | null = null;
  private busy = false;
  private awaitingOwnReply = false;
  private page = 0;
  private approvals: Approval[] = [];
  /** Set once an event reports which temple it came from; switches approvals to L/R. */
  private sidesKnown = false;
  private sessions: SessionSummary[] = [];
  private cursor = 0;
  private draft = "";
  private note = "";
  private noteTimer: ReturnType<typeof setTimeout> | undefined;
  private recorder = new Recorder();
  private recTimer: ReturnType<typeof setInterval> | undefined;
  private holdActive = false;
  private transcribing = false;

  constructor(
    private display: Display,
    private client: BridgeClient,
    private mic: Mic | null,
    private log: (s: string) => void,
  ) {}

  // ---------------------------------------------------------------- bridge

  onConn(s: ConnState) {
    this.conn = s;
    if (s === "unauthorized") this.flash("Bridge rejected token - check settings", 8000);
    this.render();
  }

  onMessage(m: BridgeMsg) {
    switch (m.t) {
      case "hello":
        this.client.send({ op: "open", session_id: this.session?.id ?? "latest" });
        break;
      case "sessions":
        this.note = "";
        this.sessions = m.items;
        this.cursor = Math.min(this.cursor, this.sessions.length);
        this.mode = "picker";
        break;
      case "session": {
        if (this.note.startsWith("Opening")) this.note = "";
        const inProgress = this.busy && this.streaming ? this.streaming : null;
        this.session = { id: m.id, title: m.title, source: m.source };
        this.items = m.messages.slice(-BEHAVIOUR.maxMessages).map((x) => ({ kind: x.role, text: x.text }));
        this.busy = m.running || this.busy;
        if (inProgress && this.busy) this.items.push(inProgress);
        else this.streaming = null;
        this.approvals = m.approvals.map(({ request_id, command, description, choices }) => ({ request_id, command, description, choices }));
        this.page = 0;
        if (this.mode === "picker") this.mode = "chat";
        this.log(`session ${m.id} (${m.messages.length} msgs, running=${m.running})`);
        break;
      }
      case "start":
        this.busy = true;
        this.streaming = null;
        if (!this.awaitingOwnReply && this.session) {
          // Someone typed in the browser: pull history so their prompt shows up too.
          this.client.send({ op: "open", session_id: this.session.id });
        }
        this.awaitingOwnReply = false;
        break;
      case "delta":
        this.busy = true;
        if (!this.streaming) {
          this.streaming = { kind: "assistant", text: "" };
          this.items.push(this.streaming);
        }
        this.streaming.text += m.text;
        break;
      case "interim":
        if (this.streaming) {
          if (m.text) this.streaming.text = m.text;
          this.streaming = null;
        } else if (m.text) this.items.push({ kind: "assistant", text: m.text });
        break;
      case "complete":
        if (this.streaming) {
          if (m.text) this.streaming.text = m.text;
        } else if (m.text) this.items.push({ kind: "assistant", text: m.text });
        this.streaming = null;
        this.busy = false;
        if (this.note === "thinking") this.note = "";
        break;
      case "turn_end":
        this.streaming = null;
        this.busy = false;
        if (this.note === "thinking") this.note = "";
        break;
      case "tool":
        if (m.phase === "start") {
          this.items.push({ kind: "tool", text: `[${m.name}]${m.summary ? " " + m.summary : ""}` });
          this.streaming = null; // text after a tool call is a new paragraph
        }
        break;
      case "approval":
        if (!this.approvals.some((a) => a.request_id === m.request_id)) this.approvals.push(m);
        break;
      case "approval_cleared":
        this.approvals = this.approvals.filter((a) => a.request_id !== m.request_id);
        break;
      case "clarify":
        this.items.push({ kind: "note", text: `Hermes asks: ${m.question} (answer in the browser)` });
        break;
      case "status":
        this.flash(m.text);
        break;
      case "error":
        this.flash(`! ${m.text}`, 6000);
        this.log(`error: ${m.text}`);
        break;
      default:
        return;
    }
    this.trim();
    this.render();
  }

  // -------------------------------------------------------------- gestures

  async onGesture(g: Gesture, side?: Side) {
    this.log(`gesture ${g}${side ? ` [${side}]` : ""} (mode=${this.mode})`);
    if (side === "left" || side === "right") this.sidesKnown = true;
    if (g === "foreground") {
      if (this.session) this.client.send({ op: "open", session_id: this.session.id });
      return;
    }
    if (g === "background") {
      if (this.recorder.recording) await this.stopRecording(true);
      return;
    }

    if (this.recorder.recording) {
      if (g === "tap" || g === "double" || (g === "release" && this.holdActive)) await this.stopRecording(false);
      return;
    }

    switch (this.mode) {
      case "picker":
        if (g === "up") this.cursor = Math.max(0, this.cursor - 1);
        else if (g === "down") this.cursor = Math.min(this.sessions.length, this.cursor + 1);
        else if (g === "tap") {
          this.mode = "chat";
          if (this.cursor === 0) this.client.send({ op: "new" });
          else this.client.send({ op: "open", session_id: this.sessions[this.cursor - 1].id });
          this.flash("Opening...");
        } else if (g === "double") this.mode = "chat";
        break;

      case "confirm":
        if (g === "tap") this.sendText(this.draft);
        else if (g === "double") this.flash("Discarded");
        if (g === "tap" || g === "double") {
          this.draft = "";
          this.mode = "chat";
        }
        break;

      case "chat":
        if (this.approvals.length && (g === "tap" || g === "double")) {
          // With temple sides known, a single tap does nothing here, so a stray
          // tap can't approve. Only a left double-tap allows; anything else denies.
          const allow = this.sidesKnown ? g === "double" && side === "left" : g === "tap";
          if (this.sidesKnown && g === "tap") break;
          const a = this.approvals.shift()!;
          const choice = allow ? (a.choices.includes("once") ? "once" : a.choices[0]) : "deny";
          this.client.send({ op: "approve", request_id: a.request_id, choice });
          this.flash(choice === "deny" ? "Denied" : "Approved");
        } else if (g === "up") this.page = Math.min(this.page + 1, this.pageCount() - 1);
        else if (g === "down") this.page = Math.max(0, this.page - 1);
        else if (g === "double") await this.startRecording(false);
        else if (g === "hold") await this.startRecording(true);
        else if (g === "tap") {
          this.client.send({ op: "list" });
          this.flash("Loading chats...");
        }
        break;
    }
    this.render();
  }

  pushAudio(pcm: Int16Array) {
    this.recorder.push(pcm);
  }

  /** Text typed on the phone / desktop preview: send directly. */
  submitTyped(text: string) {
    const t = text.trim();
    if (t) this.sendText(t);
    this.render();
  }

  private sendText(text: string) {
    if (!this.session) return this.flash("No chat open");
    if (!this.client.send({ op: "send", text })) return this.flash("Offline - not sent", 5000);
    this.items.push({ kind: "user", text });
    this.busy = true;
    this.awaitingOwnReply = true;
    this.streaming = null;
    this.page = 0;
    this.trim();
  }

  // ----------------------------------------------------------------- voice

  private async startRecording(hold: boolean) {
    if (!this.mic) return this.flash("No mic in preview - type below");
    if (this.transcribing) return;
    this.recorder.start();
    this.holdActive = hold;
    const ok = await this.mic.open().catch(() => false);
    if (!ok) {
      this.recorder.recording = false;
      return this.flash("Mic unavailable", 4000);
    }
    this.recTimer = setInterval(() => {
      if (this.recorder.seconds >= BEHAVIOUR.maxRecordSeconds) void this.stopRecording(false);
      else this.render();
    }, 1000);
  }

  private async stopRecording(cancel: boolean) {
    clearInterval(this.recTimer);
    await this.mic?.close().catch(() => false);
    const wav = this.recorder.stop();
    this.holdActive = false;
    if (cancel) return;
    if (!wav) return this.flash("Didn't catch that");
    this.transcribing = true;
    this.render();
    try {
      const text = cleanTranscript(await this.client.transcribe(wav));
      this.log(`asr: ${text || "(empty)"}`);
      if (!text) this.flash("Didn't catch that");
      else if (BEHAVIOUR.confirmBeforeSend) {
        this.draft = text;
        this.mode = "confirm";
      } else this.sendText(text);
    } catch (e) {
      this.flash("Transcription failed", 5000);
      this.log(String(e));
    } finally {
      this.transcribing = false;
      this.render();
    }
  }

  // ---------------------------------------------------------------- render

  private flash(text: string, ms = 2500) {
    this.note = text;
    clearTimeout(this.noteTimer);
    this.noteTimer = setTimeout(() => {
      this.note = "";
      this.render();
    }, ms);
  }

  private trim() {
    const extra = this.items.length - BEHAVIOUR.maxMessages * 2;
    if (extra > 0) this.items.splice(0, extra);
  }

  private chatLines(): string[] {
    const lines: string[] = [];
    this.items.forEach((it, i) => {
      if (it.kind === "user" && i > 0) lines.push("");
      const body = clean(it.text) + (it === this.streaming ? " _" : "");
      if (it.kind === "user") lines.push(...wrap("> " + body, LENS.cols));
      else if (it.kind === "assistant") lines.push(...wrap(body, LENS.cols));
      else if (it.kind === "tool") lines.push(...wrap("  " + body, LENS.cols));
      else lines.push(...wrap("-- " + body + " --", LENS.cols));
    });
    if (this.busy && !this.streaming) lines.push("...");
    if (!lines.length) lines.push("No messages yet.", "", "Double-tap to talk.");
    return lines;
  }

  private pageCount() {
    return Math.max(1, Math.ceil(this.chatLines().length / LENS.rows));
  }

  private statusText(): string {
    const flags: string[] = [];
    if (this.conn !== "open") flags.push(this.conn === "connecting" ? "connecting" : "offline");
    if (this.recorder.recording) flags.push(`REC ${this.recorder.seconds}s`);
    else if (this.transcribing) flags.push("transcribing");
    else if (this.approvals.length) flags.push("APPROVE?");
    else if (this.busy) flags.push("working");
    if (this.mode === "chat" && this.page > 0) flags.push(`p${this.page + 1}/${this.pageCount()}`);
    const title = this.note || (this.mode === "picker" ? `Chats ${this.cursor}/${this.sessions.length}` : this.session?.title ?? "Hermes");
    return truncate(clean(flags.length ? `[${flags.join(" ")}] ${title}` : title), 60);
  }

  private bodyText(): string {
    if (this.mode === "picker") {
      const rows = ["+ New chat", ...this.sessions.map((s) => `${s.running ? "* " : ""}${clean(s.title)}`)];
      const start = Math.max(0, Math.min(this.cursor - 2, rows.length - LENS.pickerRows));
      return rows
        .slice(start, start + LENS.pickerRows)
        .map((r, i) => `${start + i === this.cursor ? ">" : " "} ${truncate(r, LENS.cols - 2)}`)
        .join("\n");
    }
    if (this.mode === "confirm") {
      const draft = wrap(`"${clean(this.draft)}"`, LENS.cols).slice(0, LENS.rows - 3);
      return ["Send this?", ...draft, "", "tap = send   double = discard"].join("\n");
    }
    if (this.approvals.length) {
      const a = this.approvals[0];
      const parts = [
        `APPROVAL${this.approvals.length > 1 ? ` (1/${this.approvals.length})` : ""}: ${clean(a.description)}`,
        ...wrap("$ " + clean(a.command), LENS.cols),
      ];
      const hint = this.sidesKnown ? "L double = allow once   R double = deny" : "tap = allow once   double = deny";
      return [...parts.slice(0, LENS.rows - 2), "", hint].join("\n");
    }
    const lines = this.chatLines();
    const pages = Math.ceil(lines.length / LENS.rows);
    this.page = Math.min(this.page, Math.max(0, pages - 1));
    const end = lines.length - this.page * LENS.rows;
    return lines.slice(Math.max(0, end - LENS.rows), end).join("\n");
  }

  render() {
    this.display.setStatus(this.statusText());
    this.display.setBody(this.bodyText());
  }
}
