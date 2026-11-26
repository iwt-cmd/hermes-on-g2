"""HTTP + WebSocket surface for the glasses app.

  GET  /healthz                      liveness (no auth)
  WS   /g2?token=BRIDGE_TOKEN        session list / open / send / approvals
  POST /asr  (Bearer BRIDGE_TOKEN)   multipart "audio" WAV -> {text, provider}

Glasses -> bridge ops (JSON):
  {"op":"list"}
  {"op":"open", "session_id": "<id>" | "latest"}
  {"op":"new"}
  {"op":"send", "text": "..."}
  {"op":"approve", "request_id": "...", "choice": "once"|"session"|"always"|"deny"}
  {"op":"interrupt"}

Bridge -> glasses messages all carry "t": sessions | session | start | delta |
interim | complete | tool | approval | approval_cleared | clarify | status |
error | turn_end | ack.
"""

from __future__ import annotations

import asyncio
import hmac
import json
import logging
import os
from contextlib import asynccontextmanager
from typing import Any

import uvicorn
from fastapi import FastAPI, File, Header, HTTPException, Query, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware

from .backend import Backend, Event
from .config import Config
from .stt import Stt, SttError

log = logging.getLogger("hermes_g2_bridge")

MAX_AUDIO_BYTES = 10 * 1024 * 1024  # ~5 minutes of 16 kHz mono PCM


def _token_ok(cfg: Config, token: str | None) -> bool:
    return bool(token) and hmac.compare_digest(token.encode(), cfg.bridge_token.encode())


class GlassesClient:
    """One connected glasses app. Tracks which session it is looking at."""

    def __init__(self, ws: WebSocket, backend: Backend) -> None:
        self.ws = ws
        self.backend = backend
        self.session_id: str | None = None
        self._send_lock = asyncio.Lock()

    async def send(self, msg: dict[str, Any]) -> None:
        async with self._send_lock:
            await self.ws.send_text(json.dumps(msg))

    async def on_event(self, ev: Event) -> None:
        sid = ev.get("session_id")
        if sid is None or sid == self.session_id:
            await self.send(ev)

    async def handle(self, msg: dict[str, Any]) -> None:
        op = msg.get("op")
        try:
            if op == "list":
                await self.send({"t": "sessions", "items": await self.backend.list_sessions(30)})
            elif op == "open":
                sid = msg.get("session_id") or "latest"
                if sid == "latest":
                    items = await self.backend.list_sessions(1)
                    if not items:
                        await self.send({"t": "error", "text": "No sessions yet"})
                        return
                    sid = items[0]["id"]
                await self.send({"t": "status", "text": "Opening…"})
                info = await self.backend.open(sid)
                self.session_id = info["id"]
                await self.send({"t": "session", **info})
            elif op == "new":
                sid = await self.backend.create(msg.get("title") or None)
                info = await self.backend.open(sid)
                self.session_id = info["id"]
                await self.send({"t": "session", **info})
            elif op == "send":
                text = str(msg.get("text") or "").strip()
                if not text or not self.session_id:
                    await self.send({"t": "error", "text": "Nothing to send" if not text else "No session open"})
                    return
                await self.backend.submit(self.session_id, text)
                await self.send({"t": "ack", "op": "send"})
            elif op == "approve":
                if not self.session_id:
                    return
                await self.backend.respond_approval(self.session_id, str(msg.get("request_id")), str(msg.get("choice") or "deny"))
                await self.send({"t": "ack", "op": "approve"})
            elif op == "interrupt":
                if self.session_id:
                    await self.backend.interrupt(self.session_id)
            elif op == "ping":
                await self.send({"t": "pong"})
            else:
                await self.send({"t": "error", "text": f"unknown op {op!r}"})
        except Exception as e:  # noqa: BLE001 - report to the lens instead of dropping the socket
            log.exception("op %s failed", op)
            await self.send({"t": "error", "text": str(e)[:200]})


def build_app(cfg: Config) -> FastAPI:
    if cfg.fake:
        from .fake import FakeBackend

        backend: Backend = FakeBackend()
    else:
        from .hermes import HermesBackend

        backend = HermesBackend(cfg)
    stt = Stt(cfg, hermes=None if cfg.fake else backend)

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        await backend.start()
        log.info("bridge ready on %s:%s (backend=%s)", cfg.host, cfg.port, "fake" if cfg.fake else cfg.hermes_url)
        yield
        await backend.stop()

    app = FastAPI(title="hermes-g2-bridge", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    # The Even Hub WebView's origin is not predictable; the bearer token is the gate.
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_methods=["GET", "POST", "OPTIONS"],
        allow_headers=["authorization", "content-type"],
    )

    @app.get("/healthz")
    async def healthz() -> dict[str, Any]:
        return {"ok": True, "fake": cfg.fake, **backend.health()}

    @app.post("/asr")
    async def asr(
        audio: UploadFile = File(...),
        authorization: str | None = Header(default=None),
        token: str | None = Query(default=None),
    ) -> dict[str, Any]:
        bearer = authorization[7:] if authorization and authorization.lower().startswith("bearer ") else None
        if not _token_ok(cfg, bearer or token):
            raise HTTPException(401, "bad token")
        wav = await audio.read(MAX_AUDIO_BYTES + 1)
        if len(wav) > MAX_AUDIO_BYTES:
            raise HTTPException(413, "audio too long")
        try:
            text, provider = await stt.transcribe(wav)
        except SttError as e:
            raise HTTPException(502, f"transcription failed: {e}") from e
        log.info("asr via %s: %d bytes -> %d chars", provider, len(wav), len(text))
        return {"text": text, "provider": provider}

    @app.websocket("/g2")
    async def g2(ws: WebSocket, token: str | None = Query(default=None)) -> None:
        if not _token_ok(cfg, token):
            await ws.close(code=4401)
            return
        await ws.accept()
        log.info("glasses client connected from %s", ws.client.host if ws.client else "?")
        client = GlassesClient(ws, backend)
        unsubscribe = backend.subscribe(client.on_event)
        await client.send({"t": "hello", "fake": cfg.fake})
        try:
            while True:
                raw = await ws.receive_text()
                try:
                    msg = json.loads(raw)
                except ValueError:
                    continue
                # handle concurrently so a slow "open" doesn't block "approve"
                asyncio.create_task(client.handle(msg))
        except WebSocketDisconnect:
            pass
        finally:
            unsubscribe()

    return app


def main() -> None:
    logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"), format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    cfg = Config()
    cfg.validate()
    uvicorn.run(build_app(cfg), host=cfg.host, port=cfg.port, log_level="info", ws_ping_interval=20,
                # access logs would print the ?token= query string
                access_log=False)


if __name__ == "__main__":
    main()
