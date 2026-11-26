/**
 * Two text containers on the lens: a one-line status bar and the body.
 * The body captures input events; its content is always ≤ one screen so the
 * firmware never scrolls on its own and every swipe arrives as a
 * SCROLL_TOP / SCROLL_BOTTOM boundary event (= page flip).
 */
import type { EvenAppBridge } from "@evenrealities/even_hub_sdk";
import { BEHAVIOUR, LENS } from "./config";

export interface Display {
  setStatus(text: string): void;
  setBody(text: string): void;
}

type Sdk = typeof import("@evenrealities/even_hub_sdk");

const STATUS = { id: 1, name: "status" };
const BODY = { id: 2, name: "body" };

/** Latest-value-wins sender: never more than one upgrade in flight per container. */
class Channel {
  private inflight = false;
  private next: string | null = null;
  private last = "";
  private lastAt = 0;

  constructor(private push: (s: string) => Promise<boolean>) {}

  set(s: string) {
    if (s === this.last && this.next === null) return;
    this.next = s;
    void this.pump();
  }

  private async pump() {
    if (this.inflight) return;
    this.inflight = true;
    try {
      while (this.next !== null) {
        const wait = BEHAVIOUR.renderIntervalMs - (Date.now() - this.lastAt);
        if (wait > 0) await new Promise((r) => setTimeout(r, wait));
        const s = this.next;
        this.next = null;
        if (s === this.last) continue;
        const ok = await this.push(s).catch(() => false);
        this.lastAt = Date.now();
        if (ok) this.last = s;
        else console.warn("[glass] textContainerUpgrade rejected");
      }
    } finally {
      this.inflight = false;
    }
  }
}

export class GlassDisplay implements Display {
  private status!: Channel;
  private body!: Channel;

  constructor(private bridge: EvenAppBridge, private sdk: Sdk) {}

  async init(status: string, body: string) {
    const { TextContainerProperty, CreateStartUpPageContainer, RebuildPageContainer, TextContainerUpgrade } = this.sdk;
    const statusBox = new TextContainerProperty({
      xPosition: 0, yPosition: 0, width: LENS.width, height: LENS.statusHeight,
      borderWidth: 0, borderColor: 5, paddingLength: 4,
      containerID: STATUS.id, containerName: STATUS.name,
      content: status, isEventCapture: 0, textColor: 3,
    });
    const bodyBox = new TextContainerProperty({
      xPosition: 0, yPosition: LENS.statusHeight, width: LENS.width, height: LENS.height - LENS.statusHeight,
      borderWidth: 0, borderColor: 5, paddingLength: 6,
      containerID: BODY.id, containerName: BODY.name,
      content: body, isEventCapture: 1,
    });
    const page = { containerTotalNum: 2, textObject: [statusBox, bodyBox] };
    const res = await this.bridge.createStartUpPageContainer(new CreateStartUpPageContainer(page));
    if (res !== 0) {
      // The startup page can only be created once per launch; after a WebView
      // reload it already exists, so rebuild it instead.
      const rebuilt = await this.bridge.rebuildPageContainer(new RebuildPageContainer(page)).catch(() => false);
      if (!rebuilt) throw new Error(`createStartUpPageContainer -> ${res}, rebuild failed`);
    }

    const upgrade = (c: typeof STATUS) => (content: string) =>
      this.bridge.textContainerUpgrade(
        new TextContainerUpgrade({
          containerID: c.id, containerName: c.name,
          contentOffset: 0, contentLength: content.length, content,
        }),
      );
    this.status = new Channel(upgrade(STATUS));
    this.body = new Channel(upgrade(BODY));
  }

  setStatus(text: string) {
    this.status?.set(text.slice(0, 120));
  }

  setBody(text: string) {
    this.body?.set(text.slice(0, 1900)); // upgrade hard limit is 2000 chars
  }
}

/** Mirror of the lens on the phone screen / desktop browser. */
export class DomDisplay implements Display {
  constructor(private statusEl: HTMLElement, private bodyEl: HTMLElement) {}
  setStatus(text: string) {
    this.statusEl.textContent = text;
  }
  setBody(text: string) {
    this.bodyEl.textContent = text;
  }
}

export class MultiDisplay implements Display {
  constructor(private targets: Display[]) {}
  add(d: Display) {
    this.targets.push(d);
  }
  setStatus(text: string) {
    for (const d of this.targets) d.setStatus(text);
  }
  setBody(text: string) {
    for (const d of this.targets) d.setBody(text);
  }
}
