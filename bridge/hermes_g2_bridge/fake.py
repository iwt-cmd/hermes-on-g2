"""In-memory stand-in for Hermes so the glasses UI can be developed offline.

Enable with FAKE_HERMES=1. Replies stream word by word; a prompt containing
"approve" triggers a fake tool-approval request first.
"""

from __future__ import annotations

import asyncio
import time
import uuid
from typing import Any

from .backend import Backend

LOREM = (
    "Sure. Here is a longer answer so you can check paging on the lens. "
    "The bridge streams each delta to the glasses as it arrives, the app wraps "
    "the text to the display width, and swiping up pages back through older "
    "lines. **Markdown** like `code`, [links](https://example.com) and bullet "
    "lists should be flattened:\n\n- first point\n- second point\n\nThat's it."
)


class FakeBackend(Backend):
    def __init__(self) -> None:
        super().__init__()
        now = time.time()
        self.sessions: dict[str, dict[str, Any]] = {
            "fake-1": {
                "title": "Homelab DNS cleanup",
                "source": "api_server",
                "t": now - 60,
                "messages": [
                    {"role": "user", "text": "Which of my DNS records still point at the old NAS?"},
                    {"role": "assistant", "text": "Three do: nas.lan, backup.lan and media.lan all resolve to 10.10.13.40, which was retired last month."},
                    {"role": "user", "text": "Draft the changes but don't apply them yet."},
                    {"role": "assistant", "text": LOREM},
                ],
            },
            "fake-2": {
                "title": "Friendly greeting",
                "source": "matrix",
                "t": now - 3600,
                "messages": [{"role": "user", "text": "hello"}, {"role": "assistant", "text": "Hi! What can I do for you?"}],
            },
        }
        self._approvals: dict[str, asyncio.Future] = {}

    async def list_sessions(self, limit: int = 30) -> list[dict[str, Any]]:
        items = sorted(self.sessions.items(), key=lambda kv: -kv[1]["t"])
        return [
            {"id": k, "title": v["title"], "source": v["source"], "last_active": v["t"], "running": False}
            for k, v in items[:limit]
        ]

    async def open(self, session_id: str) -> dict[str, Any]:
        s = self.sessions[session_id]
        return {"id": session_id, "title": s["title"], "source": s["source"], "running": False,
                "messages": list(s["messages"]), "approvals": []}

    async def submit(self, session_id: str, text: str) -> None:
        s = self.sessions[session_id]
        s["messages"].append({"role": "user", "text": text})
        s["t"] = time.time()
        asyncio.create_task(self._reply(session_id, text))

    async def _reply(self, sid: str, prompt: str) -> None:
        await asyncio.sleep(0.4)
        await self._emit({"t": "start", "session_id": sid})
        if "approve" in prompt.lower():
            rid = uuid.uuid4().hex[:8]
            await self._emit({"t": "tool", "session_id": sid, "phase": "start", "name": "terminal", "summary": "rm -rf /tmp/scratch"})
            fut: asyncio.Future = asyncio.get_running_loop().create_future()
            self._approvals[rid] = fut
            await self._emit({"t": "approval", "session_id": sid, "request_id": rid, "command": "rm -rf /tmp/scratch",
                              "description": "Delete scratch directory", "choices": ["once", "session", "always", "deny"]})
            choice = await fut
            await self._emit({"t": "approval_cleared", "session_id": sid, "request_id": rid})
            await self._emit({"t": "tool", "session_id": sid, "phase": "complete", "name": "terminal",
                              "summary": "ran" if choice != "deny" else "denied"})
        body = f"You said: \"{prompt}\". " + LOREM
        out = ""
        for word in body.split(" "):
            chunk = word + " "
            out += chunk
            await self._emit({"t": "delta", "session_id": sid, "text": chunk})
            await asyncio.sleep(0.05)
        self.sessions[sid]["messages"].append({"role": "assistant", "text": out.strip()})
        await self._emit({"t": "complete", "session_id": sid, "text": out.strip()})

    async def respond_approval(self, session_id: str, request_id: str, choice: str) -> None:
        fut = self._approvals.pop(request_id, None)
        if fut and not fut.done():
            fut.set_result(choice)

    async def interrupt(self, session_id: str) -> None:
        await self._emit({"t": "status", "session_id": session_id, "text": "interrupted"})

    async def create(self, title: str | None = None) -> str:
        sid = f"fake-{uuid.uuid4().hex[:6]}"
        self.sessions[sid] = {"title": title or "New chat", "source": "api_server", "t": time.time(), "messages": []}
        return sid
