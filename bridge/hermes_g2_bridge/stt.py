"""Speech-to-text with a fallback chain.

Providers (STT_PROVIDERS, tried in order):
  speaches - OpenAI-compatible /v1/audio/transcriptions on your AI box
  local    - faster-whisper in this process (CPU); needs the local-whisper extra
  hermes   - Hermes dashboard /api/audio/transcribe. Uses whatever STT provider
             Hermes is configured with, which may be a cloud service, so it is
             not in the default chain.
"""

from __future__ import annotations

import asyncio
import base64
import io
import logging
import wave
from typing import Any

import httpx

from .config import Config

log = logging.getLogger(__name__)


class SttError(Exception):
    pass


class Stt:
    def __init__(self, cfg: Config, hermes: Any = None) -> None:
        self.cfg = cfg
        self.hermes = hermes
        # Short clips transcribe in ~1-2 s; fail over to the next provider quickly
        # rather than leave the wearer waiting on a stuck server.
        self.http = httpx.AsyncClient(timeout=httpx.Timeout(20.0, connect=3.0))
        self._local_model = None
        self._local_lock = asyncio.Lock()

    async def transcribe(self, wav: bytes) -> tuple[str, str]:
        errors = []
        for name in self.cfg.stt_providers:
            fn = getattr(self, f"_{name}", None)
            if fn is None:
                errors.append(f"{name}: unknown provider")
                continue
            try:
                text = await fn(wav)
                return text.strip(), name
            except Exception as e:  # noqa: BLE001 - try the next provider
                detail = f"{type(e).__name__}: {e}".rstrip(": ")
                log.warning("stt provider %s failed: %s", name, detail)
                errors.append(f"{name}: {detail}")
        raise SttError("; ".join(errors) or "no STT providers configured")

    async def _speaches(self, wav: bytes) -> str:
        files = {"file": ("clip.wav", wav, "audio/wav")}
        data = {"model": self.cfg.speaches_model, "response_format": "json"}
        if self.cfg.stt_language:
            data["language"] = self.cfg.stt_language
        r = await self.http.post(f"{self.cfg.speaches_url}/v1/audio/transcriptions", files=files, data=data)
        r.raise_for_status()
        return r.json().get("text", "")

    async def _local(self, wav: bytes) -> str:
        async with self._local_lock:
            if self._local_model is None:
                try:
                    from faster_whisper import WhisperModel  # type: ignore
                except ImportError as e:
                    raise SttError("faster-whisper not installed") from e
                log.info("loading local whisper model %s", self.cfg.local_whisper_model)
                self._local_model = await asyncio.to_thread(
                    WhisperModel, self.cfg.local_whisper_model, device="cpu", compute_type="int8"
                )
            model = self._local_model

        def run() -> str:
            # Decode the app's 16 kHz mono s16le WAV ourselves: faster-whisper's
            # own decoder (PyAV) breaks with PyAV >= 17 (metadata_errors kwarg).
            audio: Any = io.BytesIO(wav)
            try:
                with wave.open(io.BytesIO(wav)) as w:
                    if w.getframerate() == 16000 and w.getnchannels() == 1 and w.getsampwidth() == 2:
                        import numpy as np

                        audio = np.frombuffer(w.readframes(w.getnframes()), dtype="<i2").astype(np.float32) / 32768.0
            except (wave.Error, EOFError):
                pass
            segments, _ = model.transcribe(
                audio, language=self.cfg.stt_language or None, vad_filter=True, beam_size=1
            )
            return " ".join(s.text.strip() for s in segments)

        return await asyncio.to_thread(run)

    async def _hermes(self, wav: bytes) -> str:
        if self.hermes is None or not hasattr(self.hermes, "_req"):
            raise SttError("hermes backend unavailable")
        data_url = "data:audio/wav;base64," + base64.b64encode(wav).decode()
        res = await self.hermes._req("POST", "/api/audio/transcribe", json={"data_url": data_url, "mime_type": "audio/wav"})
        if not res.get("ok"):
            raise SttError(str(res))
        return res.get("transcript", "")
