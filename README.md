# hermes-on-g2

Continue your Hermes Agent chats on Even Realities G2 glasses. Start a chat in the
browser, walk away, and keep reading, talking and approving tool calls from the lenses.

```
G2 glasses ⇄ BT ⇄ phone: Even Realities app → WebView (app/, sideloaded)
  ├─ lens: status line + body text          ◀── rendered by the app
  ├─ taps/swipes + temple side (L/R/ring)   ──▶ gestures (approvals: L allow, R deny)
  └─ mic PCM 16 kHz                         ──▶ WAV ──▶ bridge /asr
                              │  WireGuard → LAN: https/wss://hg2.hsm-hosting.com (bridge token)
                              ▼
               Caddy (TLS, *.hsm-hosting.com wildcard) → 10.10.13.12:9135
                              ▼
               hermes-g2-bridge (bridge/, container on 10.10.13.12:9135)
                 ├─ logs into Hermes server-side (cookie, auto re-login)
                 ├─ REST: session list + history
                 ├─ WS /api/ws JSON-RPC: resume, prompt.submit, approvals, streaming
                 └─ /asr: speaches (10.10.13.100:8001) → local faster-whisper fallback
                              ▼
               Hermes dashboard 10.10.13.12:9120 (unchanged)
```

Nothing leaves your network. The glasses app's `app.json` whitelists only the bridge.

## Using it on the glasses

| Where | Gesture | Action |
|---|---|---|
| Chat | swipe up / down | older / newer page |
| Chat | double-tap | start talking; tap or double-tap again to stop |
| Chat | hold | push-to-talk (release to stop), if your firmware sends long-press |
| Chat | tap | open the chat picker |
| Transcript shown | tap / double-tap | send / discard |
| Approval shown | left / right double-tap | allow once / deny (single tap ignored) |
| Picker | swipe, tap, double-tap | move, open, back (`+ New chat` is first) |

Approvals use the temple side the firmware reports (`eventSource`). Until an event has
reported a side (older firmware, the simulator), approvals fall back to tap = allow,
double-tap = deny. A double-tap from the ring or an unknown side always denies.

On open, the app resumes the most recently active chat. If a reply is still being
generated (for example you just sent something from the browser), it keeps streaming on the lens.
Messages typed in the browser while the glasses are watching appear when the reply starts.

The phone screen mirrors the lens and has gesture buttons (including Double L / Double R),
a text box for typing, and bridge settings.

## Setup

### 1. Bridge (on 10.10.13.12)

Runs under Podman (rootless is fine; 9135 is an unprivileged port) with podman-compose.

```bash
cp .env.example .env      # already done here: HERMES_DASH_PASSWORD + BRIDGE_TOKEN
cd bridge
podman-compose --env-file ../.env up -d --build
curl -s http://10.10.13.12:9135/healthz     # {"ok":true,"hermes_ws":true,...}
podman healthcheck run hermes-g2-bridge && echo healthy
podman-compose logs -f
```

The image is built from `bridge/Containerfile`. The healthcheck is defined in
`compose.yaml`, because Podman's default OCI image format drops `HEALTHCHECK`.

`restart: unless-stopped` only covers crashes. To bring the container back after a
reboot under rootless Podman:

```bash
loginctl enable-linger "$USER"                       # keep user services running without a login
systemctl --user enable --now podman-restart.service # restarts containers with a restart policy
```

To update after code changes, rebuild **and** recreate. podman-compose 1.5 keeps the old
container if only the image changed:

```bash
podman-compose --env-file ../.env up -d --build --force-recreate
```

Rootless Podman may print `Error: removing container … network` while recreating. It is
cleanup noise, and the new container starts normally.

Then put Caddy in front of it with TLS (see `bridge/Caddyfile.example`):
`hg2.hsm-hosting.com` → `10.10.13.12:9135`. The Even app's WebView wants a trusted
certificate, and the glasses app only allows that host (`app.json` whitelist).
The name must resolve to Caddy's LAN address on the phone (DNS over WireGuard).

```bash
curl -s https://hg2.hsm-hosting.com/healthz
```

The image is about 580 MB with the CPU whisper fallback. To skip it, set
`WITH_LOCAL_WHISPER=0` in `.env` (passed through as a build arg) and rebuild. The first local
transcription downloads the `small` model (~480 MB) into the `bridge-data` volume.

Speech-to-text tries speaches (`SPEACHES_URL`, default `http://10.10.13.100:8001`, model
`Systran/faster-distil-whisper-small.en`) first, with a 20 s timeout, then local whisper.

If voice is sometimes slow, check speaches. By default it unloads the model after 5 idle
minutes, and on reload it contacts huggingface.co. On 2026-11-24 that check hung and a
reload took 540 s. While speaches is stuck, the bridge falls back to local whisper after 20 s.
Suggested speaches environment settings:
`HF_HUB_OFFLINE=1` (load from local cache only), `WHISPER__TTL=-1` (keep the model loaded),
and, for privacy, `HF_HUB_DISABLE_TELEMETRY=1` and `GRADIO_ANALYTICS_ENABLED=False`.

Without a container:

```bash
cd bridge && uv venv && uv pip install -e '.[local-whisper]'
set -a; . ../.env; set +a; .venv/bin/hermes-g2-bridge
```

### 2. Glasses app

```bash
cd app
npm install
# app/.env.local holds VITE_BRIDGE_URL (https://hg2.hsm-hosting.com) + VITE_BRIDGE_TOKEN
npm run dev            # http://localhost:5173 - works in a desktop browser too
npm run sim            # Even Hub simulator
npm run qr             # QR code to load the dev server in the Even app (phone must reach this machine)
npm run pack           # build hermes-on-g2.ehpk for private sideload via the Even Hub portal
```

Needs Even Realities app **2.2.10 or newer** (SDK 0.0.16).

The token is compiled in from `.env.local` as a default. To keep it out of a packed build,
leave `VITE_BRIDGE_TOKEN` empty and enter it under **Bridge settings** on the phone instead
(it's stored via the Even app's local storage).

## Development without Hermes

```bash
cd bridge && FAKE_HERMES=1 BRIDGE_TOKEN=test BRIDGE_PORT=9136 .venv/bin/hermes-g2-bridge
cd app && VITE_BRIDGE_URL=http://127.0.0.1:9136 VITE_BRIDGE_TOKEN=test npm run dev
```

The fake backend has two chats. A message containing "approve" triggers a fake tool approval.
In the browser: arrows = swipe, Enter = tap, Space = double-tap, `[` / `]` = left / right
double-tap (pressing either switches approvals to the left/right scheme, as real temple events do).

`npm run sim:auto` starts the simulator with its automation API on :9898, which takes
lens screenshots (`GET /api/screenshot/glasses`) and accepts gestures (`POST /api/input {"action":"click"}`).

`bridge/scripts/smoke.py` exercises a running bridge the same way the app does.

## Status

Verified end to end against Hermes v0.23.0 on :9120 (with inference): login and re-login,
session list and history, new chat, `prompt.submit`, streaming (`message.start/delta/complete`),
turn end, a prompt sent from another client (the browser) streaming on the glasses side,
tool approvals (deny and allow once, with Hermes in manual approval mode), and interrupt.
The app was run in a headless browser against the live bridge (typed prompt → reply on the lens).
Container: built and run with podman-compose 1.5 / Podman 5.7 (rootless). Healthcheck passes,
it connects to Hermes, and the volume is writable. Local whisper inside the container
transcribed a real speech sample through `/asr` ("Front Center"). Speaches on
10.10.13.100:8001 transcribed samples through `/asr` in 0.3-0.5 s. Earlier, while speaches
was stuck, the bridge fell back to local whisper as designed.
Verified in the simulator: lens layout (54 cols × 8 rows), all gestures, picker, paging,
approvals and streaming (fake backend), and mic capture → WAV → `/asr`.
Verified in a headless browser (fake backend): left/right double-tap approvals, the
single-tap guard, and the fallback before a side is known. The simulator has no temple sides.

Notes from the live run:
- `prompt.submit` requires a `submission_id` (the bridge sends a UUID; same id on retry).
- `approval.respond` takes `{session_id, execution_generation, prompt_id, choice}`, not
  `request_id`. Unanswered approvals time out after 60 s and Hermes blocks the command.
- `session.interrupt` takes the turn's `execution_generation` as well.
- There is no explicit turn-end event: `session.info` with `running: false` and nothing
  `pending` marks the end of a turn.
- Hermes approvals are in "smart" mode here: flagged commands are risk-assessed and
  low-risk ones are auto-approved (a test `rm -rf` on a nonexistent `/tmp` path, no sudo,
  was flagged and auto-approved). Only commands judged risky reach the glasses as prompts.

**Not yet verified:**
- That real G2 firmware sends `eventSource` (temple side) with double-taps. The phone log
  shows `gesture double [left]` when it does; without it approvals stay on tap / double-tap.
- The Caddy/TLS path and the phone's WebView over WireGuard.
- Deploying on 10.10.13.12 (the Podman build and run were tested on the dev box).
