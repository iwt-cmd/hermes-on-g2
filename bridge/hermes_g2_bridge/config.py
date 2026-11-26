"""Environment-driven configuration.

Every value comes from the environment so the same image runs anywhere.
The password variable name matches the project's existing `.env`
(`HERMES_DASH_PASSWORD`).
"""

from __future__ import annotations

import os
import secrets
from dataclasses import dataclass, field


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def _list(name: str, default: str) -> list[str]:
    return [p.strip() for p in _env(name, default).split(",") if p.strip()]


@dataclass(frozen=True)
class Config:
    # Hermes dashboard
    hermes_url: str = field(default_factory=lambda: _env("HERMES_URL", "http://10.10.13.12:9120").rstrip("/"))
    hermes_user: str = field(default_factory=lambda: _env("HERMES_USER", "admin"))
    hermes_password: str = field(default_factory=lambda: _env("HERMES_DASH_PASSWORD") or _env("HERMES_PASSWORD"))
    hermes_profile: str = field(default_factory=lambda: _env("HERMES_PROFILE"))  # empty = server default

    # Session list: sources hidden from the glasses picker (cron jobs etc.)
    hide_sources: list[str] = field(default_factory=lambda: _list("HIDE_SOURCES", "cron"))
    history_limit: int = field(default_factory=lambda: int(_env("HISTORY_LIMIT", "40")))

    # Bridge listener + auth for the glasses app
    host: str = field(default_factory=lambda: _env("BRIDGE_HOST", "0.0.0.0"))
    port: int = field(default_factory=lambda: int(_env("BRIDGE_PORT", "9135")))
    bridge_token: str = field(default_factory=lambda: _env("BRIDGE_TOKEN"))

    # Speech-to-text chain, tried in order: speaches,local,hermes
    stt_providers: list[str] = field(default_factory=lambda: _list("STT_PROVIDERS", "speaches,local"))
    speaches_url: str = field(default_factory=lambda: _env("SPEACHES_URL", "http://10.10.13.100:8001").rstrip("/"))
    speaches_model: str = field(default_factory=lambda: _env("SPEACHES_MODEL", "Systran/faster-distil-whisper-small.en"))
    local_whisper_model: str = field(default_factory=lambda: _env("LOCAL_WHISPER_MODEL", "small"))
    stt_language: str = field(default_factory=lambda: _env("STT_LANGUAGE", "en"))

    # Debugging: append every raw Hermes WebSocket frame to this JSONL file.
    event_log: str = field(default_factory=lambda: _env("EVENT_LOG"))
    # Serve canned sessions + a fake streaming agent (no Hermes needed).
    fake: bool = field(default_factory=lambda: _env("FAKE_HERMES") in ("1", "true", "yes"))

    def validate(self) -> None:
        if not self.fake and not self.hermes_password:
            raise SystemExit("HERMES_DASH_PASSWORD is not set (or set FAKE_HERMES=1)")
        if not self.bridge_token:
            raise SystemExit(
                "BRIDGE_TOKEN is not set. Generate one with:\n"
                f"  python3 -c 'import secrets;print(secrets.token_urlsafe(32))'\n"
                f"  e.g. {secrets.token_urlsafe(32)}"
            )
