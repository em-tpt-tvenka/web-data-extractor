from __future__ import annotations

import asyncio
import tempfile
import threading
from pathlib import Path
from urllib.parse import urlparse

import httpx

_MAX_VIDEO_BYTES = 100 * 1024 * 1024
_MODEL_NAME = "tiny"
_MODEL_LOCK = threading.Lock()
_MODEL = None


class VideoTranscriptionError(RuntimeError):
    pass


def _transcribe_file(path: str, language: str | None) -> dict:
    global _MODEL
    try:
        from faster_whisper import WhisperModel
    except ImportError as exc:
        raise VideoTranscriptionError(
            "Local transcription is unavailable; install project requirements "
            "including faster-whisper."
        ) from exc

    with _MODEL_LOCK:
        if _MODEL is None:
            _MODEL = WhisperModel(_MODEL_NAME, device="cpu", compute_type="int8")
        model = _MODEL

    segments, info = model.transcribe(
        path,
        language=language,
        vad_filter=True,
    )
    text = " ".join(segment.text.strip() for segment in segments if segment.text.strip())
    return {
        "transcript": text,
        "language": getattr(info, "language", None),
        "status": "completed" if text else "no_speech_detected",
        "model": _MODEL_NAME,
    }


async def transcribe_video(url: str, *, language: str | None = None) -> dict:
    parsed = urlparse(url)
    if parsed.scheme != "https" or not (parsed.hostname or "").endswith(".twimg.com"):
        raise VideoTranscriptionError("Video URL is not on an approved X media host.")

    path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(suffix=".mp4", delete=False) as temp:
            path = Path(temp.name)
            async with httpx.AsyncClient(
                timeout=httpx.Timeout(60.0, connect=15.0),
                follow_redirects=True,
            ) as client:
                async with client.stream("GET", url) as response:
                    response.raise_for_status()
                    response_hosts = [
                        *(str(previous.url) for previous in response.history),
                        str(response.url),
                    ]
                    if any(
                        urlparse(response_url).scheme != "https"
                        or not (urlparse(response_url).hostname or "").endswith(".twimg.com")
                        for response_url in response_hosts
                    ):
                        raise VideoTranscriptionError(
                            "Video redirected outside the approved X media hosts."
                        )
                    content_length = response.headers.get("content-length")
                    if content_length and int(content_length) > _MAX_VIDEO_BYTES:
                        raise VideoTranscriptionError(
                            "Video exceeds the 100 MB transcription limit."
                        )
                    size = 0
                    async for chunk in response.aiter_bytes(64 * 1024):
                        size += len(chunk)
                        if size > _MAX_VIDEO_BYTES:
                            raise VideoTranscriptionError(
                                "Video exceeds the 100 MB transcription limit."
                            )
                        temp.write(chunk)
        if path.stat().st_size == 0:
            raise VideoTranscriptionError("X returned an empty video file.")
        return await asyncio.to_thread(_transcribe_file, str(path), language)
    except httpx.HTTPError as exc:
        raise VideoTranscriptionError(
            f"Could not download video from X media: {type(exc).__name__}."
        ) from exc
    except Exception as exc:
        if isinstance(exc, VideoTranscriptionError):
            raise
        raise VideoTranscriptionError(
            f"Local video transcription failed: {type(exc).__name__}."
        ) from exc
    finally:
        if path is not None:
            path.unlink(missing_ok=True)
