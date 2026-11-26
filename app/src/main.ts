import type { EvenAppBridge } from "@evenrealities/even_hub_sdk";
import { HermesG2App, type Mic } from "./app";
import { BridgeClient } from "./bridge-client";
import { DEFAULT_SETTINGS, type Settings } from "./config";
import { DomDisplay, GlassDisplay, MultiDisplay } from "./display";
import { wireInput, type Gesture, type Side } from "./input";

const $ = <T extends HTMLElement>(id: string) => document.getElementById(id) as T;

const logEl = $("log");
function log(line: string) {
  const ts = new Date().toTimeString().slice(0, 8);
  logEl.textContent = `[${ts}] ${line}\n${logEl.textContent ?? ""}`.slice(0, 6000);
  console.log(line);
}

/** The SDK waits forever outside the Even app, so race it against a timeout. */
async function loadGlasses(): Promise<{ bridge: EvenAppBridge; sdk: typeof import("@evenrealities/even_hub_sdk") } | null> {
  try {
    const sdk = await import("@evenrealities/even_hub_sdk");
    const bridge = await Promise.race([
      sdk.waitForEvenAppBridge(),
      new Promise<null>((r) => setTimeout(() => r(null), 2500)),
    ]);
    return bridge ? { bridge, sdk } : null;
  } catch (e) {
    log(`SDK unavailable: ${String(e)}`);
    return null;
  }
}

const SETTINGS_KEY = "hermes-g2-settings";

async function loadSettings(bridge: EvenAppBridge | null): Promise<Settings> {
  let raw = "";
  try {
    raw = bridge ? await bridge.getLocalStorage(SETTINGS_KEY) : localStorage.getItem(SETTINGS_KEY) ?? "";
  } catch {
    /* storage unavailable */
  }
  try {
    const s = JSON.parse(raw) as Partial<Settings>;
    return { bridgeUrl: s.bridgeUrl || DEFAULT_SETTINGS.bridgeUrl, bridgeToken: s.bridgeToken || DEFAULT_SETTINGS.bridgeToken };
  } catch {
    return { ...DEFAULT_SETTINGS };
  }
}

async function saveSettings(bridge: EvenAppBridge | null, s: Settings) {
  const raw = JSON.stringify(s);
  try {
    if (bridge) await bridge.setLocalStorage(SETTINGS_KEY, raw);
    else localStorage.setItem(SETTINGS_KEY, raw);
  } catch (e) {
    log(`could not save settings: ${String(e)}`);
  }
}

async function main() {
  let glasses = await loadGlasses();
  const display = new MultiDisplay([new DomDisplay($("lens-status"), $("lens-body"))]);
  let mic: Mic | null = null;

  if (glasses) {
    // Outside the Even app the SDK still returns a bridge object, but page
    // creation is rejected: treat that as preview mode rather than fatal.
    const glass = new GlassDisplay(glasses.bridge, glasses.sdk);
    try {
      await glass.init("Hermes", "Connecting...");
      display.add(glass);
      const g = glasses;
      mic = { open: () => g.bridge.audioControl(true), close: () => g.bridge.audioControl(false) };
    } catch (e) {
      log(`no glasses (${String(e)})`);
      glasses = null;
    }
  }
  const settings = await loadSettings(glasses?.bridge ?? null);
  log(glasses ? "glasses ready" : "preview mode (no glasses)");

  let app!: HermesG2App;
  const client = new BridgeClient(
    settings,
    (m) => app.onMessage(m),
    (s) => {
      log(`bridge ${s}`);
      app.onConn(s);
    },
  );
  app = new HermesG2App(display, client, mic, log);

  if (glasses) wireInput(glasses.bridge, (g, side) => void app.onGesture(g, side), (pcm) => app.pushAudio(pcm));

  // Phone / desktop controls
  document.querySelectorAll<HTMLButtonElement>("[data-gesture]").forEach((b) =>
    b.addEventListener("click", () => void app.onGesture(b.dataset.gesture as Gesture, b.dataset.side as Side | undefined)),
  );
  const keys: Record<string, [Gesture, Side?]> = {
    ArrowUp: ["up"], ArrowDown: ["down"], Enter: ["tap"], " ": ["double"],
    "[": ["double", "left"], "]": ["double", "right"],
  };
  document.addEventListener("keydown", (e) => {
    if ((e.target as HTMLElement).tagName === "INPUT") return;
    const k = keys[e.key];
    if (k) {
      e.preventDefault();
      void app.onGesture(k[0], k[1]);
    }
  });
  $<HTMLFormElement>("typed").addEventListener("submit", (e) => {
    e.preventDefault();
    const input = $<HTMLInputElement>("typed-text");
    app.submitTyped(input.value);
    input.value = "";
  });

  const urlEl = $<HTMLInputElement>("set-url");
  const tokEl = $<HTMLInputElement>("set-token");
  urlEl.value = settings.bridgeUrl;
  tokEl.value = settings.bridgeToken;
  $<HTMLFormElement>("settings").addEventListener("submit", async (e) => {
    e.preventDefault();
    const next = { bridgeUrl: urlEl.value.trim().replace(/\/+$/, ""), bridgeToken: tokEl.value.trim() };
    await saveSettings(glasses?.bridge ?? null, next);
    client.restart(next);
    log("settings saved, reconnecting");
  });

  app.render();
  client.start();
}

main().catch((e) => log(`fatal: ${String(e)}`));
