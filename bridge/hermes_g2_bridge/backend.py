"""Backend interface shared by the real Hermes client and the fake one.

Events delivered to subscribers are already normalized for the glasses:

    {"t": "start"|"delta"|"interim"|"complete"|"tool"|"approval"|
          "approval_cleared"|"clarify"|"status"|"error"|"turn_end",
     "session_id": <stored session id>, ...type-specific fields}
"""

from __future__ import annotations

import abc
from typing import Any, Awaitable, Callable

Event = dict[str, Any]
Listener = Callable[[Event], Awaitable[None] | None]


class Backend(abc.ABC):
    def __init__(self) -> None:
        self._listeners: list[Listener] = []

    def subscribe(self, fn: Listener) -> Callable[[], None]:
        self._listeners.append(fn)
        return lambda: self._listeners.remove(fn) if fn in self._listeners else None

    async def _emit(self, ev: Event) -> None:
        for fn in list(self._listeners):
            try:
                r = fn(ev)
                if r is not None:
                    await r
            except Exception:  # one broken client must not stop the others
                import logging

                logging.getLogger(__name__).exception("listener failed")

    async def start(self) -> None: ...

    async def stop(self) -> None: ...

    @abc.abstractmethod
    async def list_sessions(self, limit: int = 30) -> list[dict[str, Any]]: ...

    @abc.abstractmethod
    async def open(self, session_id: str) -> dict[str, Any]:
        """Attach to a session. Returns {id, title, running, messages, approvals}."""

    @abc.abstractmethod
    async def submit(self, session_id: str, text: str) -> None: ...

    @abc.abstractmethod
    async def respond_approval(self, session_id: str, request_id: str, choice: str) -> None: ...

    @abc.abstractmethod
    async def interrupt(self, session_id: str) -> None: ...

    @abc.abstractmethod
    async def create(self, title: str | None = None) -> str: ...

    def health(self) -> dict[str, Any]:
        return {}
