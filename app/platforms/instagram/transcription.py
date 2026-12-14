"""Instagram video transcription through ElevenLabs speech-to-text.

Each reel / video file is downloaded from Instagram's CDN (only approved
hosts, size-capped) and uploaded to ``POST /v1/speech-to-text``. Uploading
the file, instead of handing ElevenLabs the CDN URL, avoids depending on
Instagram serving its signed URLs to ElevenLabs' servers.
"""

from __future__ import annotations

import asyncio
import tempfile
from pathlib import Path
from urllib.parse import urlparse

import httpx

from app.core.config import settings
from app.core.logging import get_logger

_log = get_logger("instagram.transcription")

PROVIDER = "elevenlabs"
_ALLOWED_HOST_SUFFIXES = (".cdninstagram.com", ".fbcdn.net")


class TranscriptionError(RuntimeError):
    pass


class TranscriptionUnavailable(TranscriptionError):
    """ElevenLabs refused the account itself (bad key, quota used up): every
    further call in this run would fail the same way."""


def _allowed(url: str) -> bool:
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    return parsed.scheme == "https" and any(host.endswith(s) for s in _ALLOWED_HOST_SUFFIXES)


async def _download(client: httpx.AsyncClient, url: str, dest: Path, max_bytes: int) -> None:
    if not _allowed(url):
        raise TranscriptionError("video URL is not on an Instagram media host")
    async with client.stream("GET", url) as resp:
        resp.raise_for_status()
        if any(not _allowed(str(r.url)) for r in [*resp.history, resp]):
            raise TranscriptionError("video redirected outside Instagram media hosts")
        length = resp.headers.get("content-length")
        if length and int(length) > max_bytes:
            raise TranscriptionError(f"video exceeds the {max_bytes // (1024 * 1024)} MB limit")
        size = 0
        with dest.open("wb") as fh:
            async for chunk in resp.aiter_bytes(64 * 1024):
                size += len(chunk)
                if size > max_bytes:
                    raise TranscriptionError(f"video exceeds the {max_bytes // (1024 * 1024)} MB limit")
                fh.write(chunk)
    if size == 0:
        raise TranscriptionError("Instagram returned an empty video file")


def _error_detail(resp: httpx.Response) -> str:
    try:
        detail = resp.json().get("detail")
    except Exception:
        return resp.text[:200]
    if isinstance(detail, dict):
        return str(detail.get("message") or detail.get("status") or detail)[:200]
    return str(detail)[:200]


async def _speech_to_text(client: httpx.AsyncClient, path: Path, language: str | None) -> dict:
    data = {"model_id": settings.elevenlabs_stt_model, "tag_audio_events": "false"}
    if language:
        data["language_code"] = language
    with path.open("rb") as fh:
        resp = await client.post(
            f"{settings.elevenlabs_base_url.rstrip('/')}/v1/speech-to-text",
            headers={"xi-api-key": settings.elevenlabs_api_key or ""},
            data=data,
            files={"file": ("video.mp4", fh, "video/mp4")},
            timeout=settings.elevenlabs_timeout_seconds,
        )
    if resp.status_code in (401, 403):
        raise TranscriptionUnavailable(f"ElevenLabs rejected the request ({resp.status_code}): "
                                       f"{_error_detail(resp)}")
    if resp.status_code == 429:
        raise TranscriptionError(f"ElevenLabs rate limit (429): {_error_detail(resp)}")
    if resp.status_code >= 400:
        raise TranscriptionError(f"ElevenLabs error {resp.status_code}: {_error_detail(resp)}")
    return resp.json()


async def transcribe_video(client: httpx.AsyncClient, url: str, language: str | None = None) -> dict:
    """Transcript of one Instagram video:
    ``{status, text, language_code, language_probability, duration_seconds}``.
    status is "completed" or "no_speech_detected"; errors raise."""
    max_bytes = settings.elevenlabs_max_video_mb * 1024 * 1024
    path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(suffix=".mp4", delete=False) as tmp:
            path = Path(tmp.name)
        await _download(client, url, path, max_bytes)
        result = await _speech_to_text(client, path, language)
    except httpx.HTTPError as exc:
        raise TranscriptionError(f"{exc.__class__.__name__}: {str(exc)[:160]}") from exc
    finally:
        if path is not None:
            path.unlink(missing_ok=True)
    text = (result.get("text") or "").strip()
    return {
        "status": "completed" if text else "no_speech_detected",
        "text": text or None,
        "language_code": result.get("language_code"),
        "language_probability": result.get("language_probability"),
        "duration_seconds": result.get("audio_duration_secs"),
    }


async def transcribe_posts(posts: list[dict], language: str | None = None) -> dict:
    """Set ``post["transcripts"]`` (one entry per video, in the post's video
    order) on every post that has videos. Returns run stats. Failures are
    recorded per video and never raise; a rejected API key / exhausted quota
    stops further calls."""
    stats = {"provider": PROVIDER, "model": settings.elevenlabs_stt_model, "videos": 0,
             "completed": 0, "no_speech_detected": 0, "failed": 0, "skipped": 0, "stopped_reason": None}
    jobs = [(post, i, url) for post in posts for i, url in enumerate(post.get("videos") or []) if url]
    if not jobs:
        return stats
    stats["videos"] = len(jobs)
    if not settings.elevenlabs_api_key:
        stats["skipped"] = len(jobs)
        stats["stopped_reason"] = "elevenlabs_api_key is not set"
        return stats

    sem = asyncio.Semaphore(max(1, settings.elevenlabs_concurrency))
    results: dict[tuple[int, int], dict] = {}

    async def one(client: httpx.AsyncClient, post: dict, index: int, url: str) -> None:
        key = (id(post), index)
        async with sem:
            if stats["stopped_reason"]:
                results[key] = {"video_index": index, "status": "skipped", "error": stats["stopped_reason"]}
                stats["skipped"] += 1
                return
            try:
                out = await transcribe_video(client, url, language)
            except TranscriptionUnavailable as exc:
                stats["stopped_reason"] = str(exc)
                results[key] = {"video_index": index, "status": "failed", "error": str(exc)}
                stats["failed"] += 1
                _log.error("event=transcription_stopped error=%s", exc)
                return
            except Exception as exc:  # one bad video must not stop the rest
                results[key] = {"video_index": index, "status": "failed", "error": str(exc)[:200]}
                stats["failed"] += 1
                _log.warning("event=transcription_failed shortcode=%s video=%d error=%s",
                             post.get("shortcode"), index, exc)
                return
            results[key] = {"video_index": index, **out}
            stats[out["status"]] += 1
            _log.info("event=transcribed shortcode=%s video=%d status=%s chars=%d",
                      post.get("shortcode"), index, out["status"], len(out["text"] or ""))

    async with httpx.AsyncClient(timeout=httpx.Timeout(60.0, connect=15.0),
                                 follow_redirects=True) as client:
        await asyncio.gather(*(one(client, p, i, u) for p, i, u in jobs))

    for post in posts:
        videos = post.get("videos") or []
        if videos:
            post["transcripts"] = [results[(id(post), i)] for i in range(len(videos))
                                   if (id(post), i) in results]
    return stats
