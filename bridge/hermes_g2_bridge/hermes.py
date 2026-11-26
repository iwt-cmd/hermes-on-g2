"""Client for the Hermes Agent dashboard (verified against v0.23.0).

REST (cookie auth):
  POST /auth/password-login            {provider:"basic", username, password, next}
  GET  /api/sessions?limit&order=recent
  GET  /api/sessions/{id}/messages?limit&order=latest
  POST /api/auth/ws-ticket             -> {ticket, ttl_seconds: 30}

WebSocket /api/ws?ticket=... speaks JSON-RPC 2.0:
  client -> server: session.resume {session_id, omit_messages}
                    prompt.submit  {session_id, text, submission_id}
                    approval.respond {session_id, execution_generation, prompt_id, choice}
                    session.interrupt {session_id, execution_generation}
                    session.create {title?}
  server -> client: {"method":"event","params":{type, session_id, payload}}
                    and JSON-RPC requests (id + method) for prompts.

Method names and event types come from the dashboard's own JS bundle; the
payload field names for streaming events are handled defensively until they
are confirmed against a live turn (set EVENT_LOG to capture raw frames).
"""

from __future__ import annotations

import asyncio
import itertools
import json
import uuid
import logging
import time
from typing import Any
from urllib.parse import quote

import httpx
import websockets
from websockets.asyncio.client import ClientConnection

from .backend import Backend, Event
from .config import Config

log = logging.getLogger(__name__)


class HermesError(Exception):
    def __init__(self, message: str, code: int | None = None, data: Any = None):
        super().__init__(message)
        self.code = code
        self.data = data


def _first_str(d: Any, *keys: str) -> str:
    if not isinstance(d, dict):
        return ""
    for k in keys:
        v = d.get(k)
        if isinstance(v, str) and v:
            return v
    return ""


class HermesBackend(Backend):
    def __init__(self, cfg: Config) -> None:
        super().__init__()
        self.cfg = cfg
        self.http = httpx.AsyncClient(
            base_url=cfg.hermes_url,
            headers={"Origin": cfg.hermes_url},  # dashboard enforces same-origin
            timeout=httpx.Timeout(20.0, connect=5.0),
        )
        self._login_lock = asyncio.Lock()
        self._logged_in_at = 0.0

        self._ws: ClientConnection | None = None
        self._ws_ready = asyncio.Event()
        self._ws_task: asyncio.Task | None = None
        self._ids = itertools.count(1)
        self._pending: dict[int, asyncio.Future] = {}
        self._stopping = False

        # runtime session id <-> stored session id
        self._runtime_to_stored: dict[str, str] = {}
        self._stored_to_runtime: dict[str, str] = {}
        # sessions any glasses client has opened; re-resumed after reconnect
        self._attached: set[str] = set()
        # approval request_id -> JSON-RPC id, when Hermes asked via a server request
        self._rpc_prompts: dict[str, Any] = {}
        # runtime session id -> latest execution_generation (turn identity Hermes
        # requires on approval.respond / session.interrupt)
        self._generations: dict[str, int] = {}
        # approval/clarify prompt_id -> (runtime session id, execution_generation)
        self._prompts: dict[str, tuple[str, int | None]] = {}
        self._event_log = open(cfg.event_log, "a", encoding="utf-8") if cfg.event_log else None
        self._last_frame_at = 0.0

    # ------------------------------------------------------------------ REST

    async def _login(self) -> None:
        async with self._login_lock:
            if time.monotonic() - self._logged_in_at < 5:
                return  # another task just did it
            body = {
                "provider": "basic",
                "username": self.cfg.hermes_user,
                "password": self.cfg.hermes_password,
                "next": "",
            }
            r = await self.http.post("/auth/password-login", json=body)
            if r.status_code == 429:
                raise HermesError("Hermes login rate-limited; retry in a minute", 429)
            if r.status_code != 200:
                raise HermesError(f"Hermes login failed ({r.status_code})", r.status_code)
            self._logged_in_at = time.monotonic()
            log.info("logged in to %s as %s", self.cfg.hermes_url, self.cfg.hermes_user)

    async def _req(self, method: str, path: str, **kw: Any) -> Any:
        for attempt in (0, 1):
            r = await self.http.request(method, path, **kw)
            if r.status_code == 401 and attempt == 0:
                await self._login()
                continue
            if r.status_code >= 400:
                raise HermesError(f"{method} {path} -> {r.status_code}: {r.text[:200]}", r.status_code)
            return r.json()
        raise HermesError(f"{method} {path}: unauthorized after re-login", 401)

    async def list_sessions(self, limit: int = 30) -> list[dict[str, Any]]:
        params: dict[str, Any] = {"limit": min(100, limit + 20), "order": "recent"}
        if self.cfg.hermes_profile:
            params["profile"] = self.cfg.hermes_profile
        data = await self._req("GET", "/api/sessions", params=params)
        out = []
        for s in data.get("sessions", []):
            if s.get("source") in self.cfg.hide_sources or s.get("archived") or s.get("hidden"):
                continue
            out.append(
                {
                    "id": s["id"],
                    "title": s.get("title") or (s.get("preview") or "")[:60] or s["id"],
                    "source": s.get("source"),
                    "last_active": s.get("last_active") or s.get("last_activity_at") or s.get("started_at"),
                    "running": bool(s.get("is_active")),
                    "message_count": s.get("message_count"),
                }
            )
        return out[:limit]

    async def _session_meta(self, session_id: str) -> dict[str, Any]:
        try:
            return await self._req("GET", f"/api/sessions/{quote(session_id, safe='')}")
        except HermesError:
            return {}

    async def _history(self, session_id: str) -> list[dict[str, str]]:
        data = await self._req(
            "GET",
            f"/api/sessions/{quote(session_id, safe='')}/messages",
            params={"limit": self.cfg.history_limit, "order": "latest"},
        )
        msgs = data.get("messages", [])
        # order=latest returns the newest page; make sure it is oldest -> newest
        try:
            msgs.sort(key=lambda m: float(m.get("timestamp") or 0))
        except (TypeError, ValueError):
            pass
        out = []
        for m in msgs:
            role = m.get("role")
            if role not in ("user", "assistant") or not m.get("active", 1):
                continue
            text = m.get("content")
            if not isinstance(text, str) or not text.strip():
                continue
            out.append({"role": role, "text": text})
        return out

    # ------------------------------------------------------------- WebSocket

    async def start(self) -> None:
        self._ws_task = asyncio.create_task(self._ws_loop(), name="hermes-ws")

    async def stop(self) -> None:
        self._stopping = True
        if self._ws_task:
            self._ws_task.cancel()
        if self._ws:
            await self._ws.close()
        await self.http.aclose()
        if self._event_log:
            self._event_log.close()

    def health(self) -> dict[str, Any]:
        return {
            "hermes_ws": self._ws_ready.is_set(),
            "last_frame_age_s": round(time.monotonic() - self._last_frame_at, 1) if self._last_frame_at else None,
            "attached_sessions": len(self._attached),
        }

    async def _ticket(self) -> str:
        data = await self._req("POST", "/api/auth/ws-ticket", json={})
        return data["ticket"]

    def _ws_url(self, ticket: str) -> str:
        base = self.cfg.hermes_url.replace("https://", "wss://", 1).replace("http://", "ws://", 1)
        return f"{base}/api/ws?ticket={quote(ticket, safe='')}"

    async def _ws_loop(self) -> None:
        backoff = 1.0
        while not self._stopping:
            try:
                ticket = await self._ticket()
                async with websockets.connect(
                    self._ws_url(ticket),
                    origin=self.cfg.hermes_url,  # type: ignore[arg-type]
                    max_size=16 * 1024 * 1024,
                    ping_interval=20,
                    ping_timeout=20,
                ) as ws:
                    self._ws = ws
                    self._ws_ready.set()
                    backoff = 1.0
                    log.info("hermes websocket connected")
                    asyncio.create_task(self._reattach())
                    async for raw in ws:
                        await self._on_frame(raw)
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001
                log.warning("hermes websocket error: %s", e)
            finally:
                self._ws_ready.clear()
                self._ws = None
                for fut in self._pending.values():
                    if not fut.done():
                        fut.set_exception(HermesError("hermes websocket closed"))
                self._pending.clear()
            if not self._stopping:
                await self._emit({"t": "status", "session_id": None, "text": "Reconnecting to Hermes…"})
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 30.0)

    async def _reattach(self) -> None:
        for sid in list(self._attached):
            try:
                await self._resume(sid)
            except Exception as e:  # noqa: BLE001
                log.warning("re-resume %s failed: %s", sid, e)

    async def _call(self, method: str, params: dict[str, Any], timeout: float = 60.0) -> Any:
        try:
            await asyncio.wait_for(self._ws_ready.wait(), timeout=10)
        except asyncio.TimeoutError as e:
            raise HermesError("not connected to Hermes") from e
        assert self._ws is not None
        if self.cfg.hermes_profile and "profile" not in params:
            params = {**params, "profile": self.cfg.hermes_profile}
        rid = next(self._ids)
        fut: asyncio.Future = asyncio.get_running_loop().create_future()
        self._pending[rid] = fut
        frame = {"jsonrpc": "2.0", "id": rid, "method": method, "params": params}
        self._log_frame("out", frame)
        await self._ws.send(json.dumps(frame))
        try:
            return await asyncio.wait_for(fut, timeout=timeout)
        finally:
            self._pending.pop(rid, None)

    def _log_frame(self, direction: str, frame: Any) -> None:
        if self._event_log:
            self._event_log.write(json.dumps({"ts": time.time(), "dir": direction, "frame": frame}) + "\n")
            self._event_log.flush()

    async def _on_frame(self, raw: str | bytes) -> None:
        self._last_frame_at = time.monotonic()
        try:
            msg = json.loads(raw)
        except ValueError:
            return
        self._log_frame("in", msg)

        # Response to one of our calls
        if "id" in msg and ("result" in msg or "error" in msg) and "method" not in msg:
            fut = self._pending.get(msg["id"])
            if fut and not fut.done():
                if msg.get("error"):
                    err = msg["error"]
                    fut.set_exception(HermesError(str(err.get("message")), err.get("code"), err.get("data")))
                else:
                    fut.set_result(msg.get("result"))
            return

        method = msg.get("method")
        params = msg.get("params") or {}
        if method == "event":
            etype = params.get("type") or ""
            runtime_sid = params.get("session_id")
            payload = params.get("payload") or {}
            gen = payload.get("execution_generation", params.get("execution_generation"))
            if runtime_sid and isinstance(gen, int):
                self._generations[runtime_sid] = max(gen, self._generations.get(runtime_sid, 0))
            pid = payload.get("prompt_id") if isinstance(payload, dict) else None
            if pid and etype in ("approval.request", "clarify.request", "sudo.request"):
                self._prompts[str(pid)] = (runtime_sid, gen if isinstance(gen, int) else None)
            elif pid and etype.endswith(".settled"):
                self._prompts.pop(str(pid), None)
            await self._on_event(etype, runtime_sid, payload)
        elif method and "id" in msg:
            # Server -> client request (approval / clarify / sudo / secret prompts)
            payload = params.get("payload") if isinstance(params.get("payload"), dict) else params
            rid = _first_str(payload, "request_id", "prompt_id") or str(msg["id"])
            self._rpc_prompts[rid] = msg["id"]
            await self._on_event(params.get("type") or method, params.get("session_id"), {**payload, "request_id": rid})

    def _stored(self, sid: str | None) -> str | None:
        if not sid:
            return None
        return self._runtime_to_stored.get(sid, sid)

    async def _on_event(self, etype: str, runtime_sid: str | None, p: dict[str, Any]) -> None:
        sid = self._stored(runtime_sid)
        ev = normalize_event(etype, p)
        if ev is None:
            log.debug("unmapped event %s", etype)
            return
        ev["session_id"] = sid
        await self._emit(ev)

    # -------------------------------------------------------------- actions

    async def _resume(self, session_id: str) -> dict[str, Any]:
        res = await self._call("session.resume", {"session_id": session_id, "omit_messages": True}, timeout=180)
        runtime = res.get("session_id") or session_id
        stored = res.get("stored_session_id") or session_id
        self._runtime_to_stored[runtime] = stored
        self._stored_to_runtime[stored] = runtime
        if isinstance(res.get("execution_generation"), int):
            self._generations[runtime] = res["execution_generation"]
        for req in (res.get("open_requests") or []) + (res.get("prompts") or []):
            if not isinstance(req, dict):
                continue
            pl = req.get("payload") if isinstance(req.get("payload"), dict) else req
            pid = pl.get("prompt_id") or pl.get("request_id")
            if pid:
                gen = pl.get("execution_generation", req.get("execution_generation", res.get("execution_generation")))
                self._prompts[str(pid)] = (runtime, gen if isinstance(gen, int) else None)
        return res

    async def open(self, session_id: str) -> dict[str, Any]:
        res = await self._resume(session_id)
        stored = res.get("stored_session_id") or session_id
        self._attached.add(stored)
        meta, messages = await asyncio.gather(self._session_meta(stored), self._history(stored))
        approvals = []
        for req in (res.get("open_requests") or []) + (res.get("prompts") or []):
            if isinstance(req, dict):
                ev = normalize_event(req.get("type") or "approval.request", req.get("payload") or req)
                if ev and ev.get("t") == "approval":
                    approvals.append(ev)
        return {
            "id": stored,
            "title": meta.get("title") or meta.get("preview") or stored,
            "source": meta.get("source"),
            "running": bool(res.get("running")),
            "messages": messages,
            "approvals": approvals,
        }

    def _runtime(self, session_id: str) -> str:
        return self._stored_to_runtime.get(session_id, session_id)

    async def submit(self, session_id: str, text: str) -> None:
        # submission_id is required (invalid_params without it) and makes the
        # retry below idempotent, as in the dashboard.
        sub_id = str(uuid.uuid4())
        try:
            await self._call("prompt.submit", {"session_id": self._runtime(session_id), "text": text, "submission_id": sub_id})
        except HermesError as e:
            # 4001 = runtime session not loaded; resume and retry once (same as the dashboard)
            if e.code != 4001:
                raise
            await self._resume(session_id)
            await self._call("prompt.submit", {"session_id": self._runtime(session_id), "text": text, "submission_id": sub_id})

    async def respond_approval(self, session_id: str, request_id: str, choice: str) -> None:
        rpc_id = self._rpc_prompts.pop(request_id, None)
        if rpc_id is not None and self._ws is not None:
            frame = {"jsonrpc": "2.0", "id": rpc_id, "result": {"choice": choice, "all": False}}
            self._log_frame("out", frame)
            await self._ws.send(json.dumps(frame))
            return
        # Wire format taken from the dashboard (preparePromptResponse): the
        # prompt is addressed by prompt_id plus the turn's execution_generation.
        runtime, gen = self._prompts.get(request_id, (None, None))
        runtime = runtime or self._runtime(session_id)
        if gen is None:
            gen = self._generations.get(runtime)
        params: dict[str, Any] = {"session_id": runtime, "prompt_id": request_id, "choice": choice}
        if gen is not None:
            params["execution_generation"] = gen
        await self._call("approval.respond", params)
        self._prompts.pop(request_id, None)

    async def interrupt(self, session_id: str) -> None:
        runtime = self._runtime(session_id)
        params: dict[str, Any] = {"session_id": runtime}
        if runtime in self._generations:
            params["execution_generation"] = self._generations[runtime]
        await self._call("session.interrupt", params)

    async def create(self, title: str | None = None) -> str:
        params: dict[str, Any] = {}
        if title:
            params["title"] = title
        res = await self._call("session.create", params, timeout=120)
        runtime = res.get("session_id")
        stored = res.get("stored_session_id") or runtime
        if not stored:
            raise HermesError("session.create returned no id")
        if runtime:
            self._runtime_to_stored[runtime] = stored
            self._stored_to_runtime[stored] = runtime
        return stored


def normalize_event(etype: str, p: dict[str, Any]) -> Event | None:
    """Map a Hermes event onto the small vocabulary the glasses understand."""
    text = _first_str(p, "text", "delta", "content", "message")
    if etype == "message.start":
        return {"t": "start"}
    if etype == "message.delta":
        return {"t": "delta", "text": text} if text else None
    if etype == "message.interim":
        return {"t": "interim", "text": text}
    if etype == "message.complete":
        return {"t": "complete", "text": text}
    if etype in ("tool.start", "tool.progress", "tool.complete", "tool.generating"):
        name = _first_str(p, "name", "tool_name", "tool") or "tool"
        summary = _first_str(p, "summary", "context", "description", "title", "preview")
        return {"t": "tool", "phase": etype.split(".", 1)[1], "name": name, "summary": summary[:120]}
    if etype in ("approval.request", "sudo.request"):
        choices = p.get("choices")
        return {
            "t": "approval",
            "request_id": _first_str(p, "request_id", "prompt_id", "id"),
            "command": _first_str(p, "command", "redacted_command", "cmd")[:400],
            "description": _first_str(p, "description", "reason", "title")[:200],
            "choices": choices if isinstance(choices, list) else ["once", "deny"],
        }
    if etype.endswith(".settled") or etype in ("request.cancel", "approval.cancel", "approval.expire"):
        return {"t": "approval_cleared", "request_id": _first_str(p, "request_id", "prompt_id", "id")}
    if etype == "clarify.request":
        qs = p.get("questions") if isinstance(p.get("questions"), list) else []
        first = qs[0].get("question") if qs and isinstance(qs[0], dict) else text
        return {"t": "clarify", "request_id": _first_str(p, "request_id", "prompt_id"), "question": str(first)[:300]}
    if etype == "status.update":
        return {"t": "status", "text": text or _first_str(p, "status", "label")}
    if etype == "error":
        return {"t": "error", "text": text or _first_str(p, "error") or "error"}
    if etype == "agent.step":
        return {"t": "status", "text": "thinking"}
    # Hermes has no explicit turn-end event; session.info reports running=false
    # with nothing pending when the turn is over (also after an interrupt or
    # error). running=false with a queued prompt is the *start* of a turn.
    if etype == "session.info" and p.get("running") is False and not p.get("pending"):
        return {"t": "turn_end"}
    if etype in ("turn.complete", "turn.end", "session.idle", "prompt.complete"):
        return {"t": "turn_end"}
    return None
