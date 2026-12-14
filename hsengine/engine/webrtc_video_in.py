"""Inbound video on an AgentRTC peer.

The outbound track is still the compositor. This module keeps a few recent
JPEGs from a camera the peer sends (a laptop, or Synth performing) and the
words Ripley speaks back. Synth reads those words on the ``instructions``
data channel. Signaling stays HermesEngine.WebRtcOffer. Media stays on the
peer. A local vision model is optional (``HERMES_VIDEO_LOCAL_URL``); the
spoken model still receives the JPEGs unless ``HERMES_VIDEO_REMOTE=0``.
"""
from __future__ import annotations

import base64
import io
import json
import logging
import os
import time
import urllib.error
import urllib.request
from collections import deque

log = logging.getLogger("hsengine.engine.webrtc.video_in")

SAMPLE_INTERVAL_S = 1.0
MAX_FRAMES = 3
MAX_AGE_S = 8.0
MAX_EDGE = 640
JPEG_QUALITY = 60
_INSTRUCTIONS = "instructions"

# session_id -> deque[(monotonic, jpeg)]
_frames: dict[str, deque[tuple[float, bytes]]] = {}
_last_sample: dict[str, float] = {}
_channels: dict[str, object] = {}
_reflect: set[str] = set()
REFLECT_INTERVAL_S = 0.2


def clear(session_id: str) -> None:
    was = session_id in _reflect
    _frames.pop(session_id, None)
    _last_sample.pop(session_id, None)
    _channels.pop(session_id, None)
    _reflect.discard(session_id)
    if was:
        _hide_if_camera()


def bind_instructions(session_id: str, channel: object) -> None:
    """The answerer's ``instructions`` data channel. Synth reads it."""
    _channels[session_id] = channel


def record_frame(session_id: str, frame: object, *, now: float | None = None) -> bool:
    """Keep one JPEG if the sample interval has elapsed. False when skipped."""
    stamp = time.monotonic() if now is None else now
    previous = _last_sample.get(session_id, 0.0)
    interval = REFLECT_INTERVAL_S if session_id in _reflect else SAMPLE_INTERVAL_S
    if previous and stamp - previous < interval:
        return False
    blob = jpeg_of(frame)
    if not blob:
        return False
    ring = _frames.setdefault(session_id, deque(maxlen=MAX_FRAMES))
    ring.append((stamp, blob))
    _last_sample[session_id] = stamp
    log.info("webrtc %s camera frame bytes=%s reflect=%s", session_id, len(blob), session_id in _reflect)
    try:
        from hsengine.engine.webrtc_consent import note_inbound_media

        note_inbound_media()
    except Exception:
        log.debug("video consent note skipped", exc_info=True)
    if session_id in _reflect:
        try:
            _show_on_program(blob)
        except Exception:
            log.info("webrtc %s reflect paint failed", session_id)
    return True


def live_sessions() -> list[str]:
    """Sessions that still hold a camera frame."""
    return [sid for sid, ring in _frames.items() if ring]


def frames_for_turn(session_id: str, *, now: float | None = None) -> list[bytes]:
    """Chronological JPEGs still young enough for this turn. Oldest first."""
    stamp = time.monotonic() if now is None else now
    ring = _frames.get(session_id)
    if not ring:
        return []
    fresh = [(at, blob) for at, blob in ring if stamp - at <= MAX_AGE_S]
    _frames[session_id] = deque(fresh, maxlen=MAX_FRAMES)
    return [blob for _at, blob in fresh]


def jpeg_of(frame: object) -> bytes | None:
    """A VideoFrame, a PIL image, or JPEG bytes. None when it will not encode."""
    if isinstance(frame, (bytes, bytearray)) and bytes(frame).startswith(b"\xff\xd8"):
        return bytes(frame)
    image = frame
    to_image = getattr(frame, "to_image", None)
    if callable(to_image):
        try:
            image = to_image()
        except Exception:
            log.debug("video frame to_image failed", exc_info=True)
            return None
    if not hasattr(image, "save"):
        return None
    try:
        rgb = image.convert("RGB")
        rgb.thumbnail((MAX_EDGE, MAX_EDGE))
        buf = io.BytesIO()
        rgb.save(buf, format="JPEG", quality=JPEG_QUALITY)
    except Exception:
        log.debug("video jpeg encode failed", exc_info=True)
        return None
    blob = buf.getvalue()
    return blob or None


def local_chat_body(frames: list[bytes], *, model: str) -> dict:
    """OpenAI-style chat body. One sentence about the performance."""
    parts: list[dict] = [
        {
            "type": "text",
            "text": (
                "Describe what the camera shows in one sentence. "
                "If it is a synthesizer performance, name the display and the gesture."
            ),
        }
    ]
    for blob in frames[-MAX_FRAMES:]:
        b64 = base64.b64encode(blob).decode("ascii")
        parts.append(
            {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}}
        )
    return {
        "model": model,
        "messages": [{"role": "user", "content": parts}],
        "max_tokens": 120,
        "temperature": 0.2,
    }


def local_caption(frames: list[bytes]) -> str:
    """One sentence from ``HERMES_VIDEO_LOCAL_URL``, or empty when unset."""
    url = (os.environ.get("HERMES_VIDEO_LOCAL_URL") or "").strip().rstrip("/")
    if not url:
        from hsengine.engine.vision_deploy import local_url

        url = local_url().strip().rstrip("/")
    if not url or not frames:
        return ""
    if not url.endswith("/chat/completions"):
        url = url + "/chat/completions"
    model = (os.environ.get("HERMES_VIDEO_LOCAL_MODEL") or "local-vision").strip()
    body = json.dumps(local_chat_body(frames, model=model)).encode("utf-8")
    request = urllib.request.Request(
        url,
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=8) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except (OSError, urllib.error.URLError, json.JSONDecodeError, TimeoutError):
        log.info("local video caption unavailable")
        return ""
    try:
        text = payload["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError):
        return ""
    return " ".join(str(text).split())[:400]


def remote_frames(frames: list[bytes]) -> list[bytes]:
    """Frames for the spoken model. ``HERMES_VIDEO_REMOTE=0`` sends none."""
    flag = (os.environ.get("HERMES_VIDEO_REMOTE") or "1").strip().lower()
    if flag in {"0", "off", "false", "no"}:
        return []
    return list(frames)


def turn_view(session_id: str) -> tuple[str, list[bytes]]:
    """``(local caption, remote jpegs)`` for the spoken turn. Empty when no camera."""
    frames = frames_for_turn(session_id)
    if not frames:
        return "", []
    return local_caption(frames), remote_frames(frames)


def reflecting(session_id: str) -> bool:
    return session_id in _reflect


def set_reflect(session_id: str, on: bool) -> None:
    """Paint inbound frames onto the outbound video while *on*."""
    if on:
        _reflect.add(session_id)
        latest = frames_for_turn(session_id)
        if latest:
            _show_on_program(latest[-1])
        log.info("webrtc %s reflect on", session_id)
        return
    _reflect.discard(session_id)
    _hide_if_camera()
    log.info("webrtc %s reflect off", session_id)


def apply_reflect_message(session_id: str, message: object) -> bool:
    """``{"on": true}`` from the Listen Reflect button. Returns the new state."""
    raw = message.decode("utf-8", "replace") if isinstance(message, (bytes, bytearray)) else str(message or "")
    on = False
    text = raw.strip()
    if text.startswith("{"):
        try:
            body = json.loads(text)
        except json.JSONDecodeError:
            body = {}
        on = bool(body.get("on")) if isinstance(body, dict) else False
    else:
        on = text.lower() in {"1", "on", "true"}
    set_reflect(session_id, on)
    return on


def _show_on_program(blob: bytes) -> None:
    """The outbound track composites PROGRAM, so this is the camera coming back."""
    from PIL import Image

    from hsengine.engine.webrtc_program import PROGRAM

    image = Image.open(io.BytesIO(blob)).convert("RGB")
    status = PROGRAM.status()
    if status.get("kind") == "camera" and status.get("live"):
        PROGRAM.replace_image(image)
        return
    PROGRAM.set(image, title="", kind="camera", fade_s=0.1)


def _hide_if_camera() -> None:
    try:
        from hsengine.engine.webrtc_program import PROGRAM

        if PROGRAM.status().get("kind") == "camera":
            PROGRAM.clear(fade_s=0.2)
    except Exception:
        log.debug("reflect clear skipped", exc_info=True)


def instruction_message(text: str, *, at: float | None = None) -> str:
    """One JSON object on the instructions channel. Synth treats ``text`` as the cue."""
    payload = {"text": " ".join((text or "").split()), "at": time.time() if at is None else at}
    return json.dumps(payload, separators=(",", ":"))


def publish_instruction(session_id: str, text: str) -> str:
    """Send Ripley's line when the channel is open. Always return the payload."""
    payload = instruction_message(text)
    channel = _channels.get(session_id)
    send = getattr(channel, "send", None)
    state = getattr(channel, "readyState", "open")
    if callable(send) and state == "open" and payload:
        try:
            send(payload)
            log.info("webrtc instruction session=%s chars=%s", session_id, len(text or ""))
        except Exception:
            log.debug("instruction send failed", exc_info=True)
    return payload


async def follow_video(track: object, session_id: str) -> None:
    """Sample an inbound video track until it ends or this task is cancelled."""
    recv = getattr(track, "recv", None)
    if not callable(recv):
        log.info("webrtc %s inbound video has no recv", session_id)
        return
    log.info("webrtc %s inbound video reader started", session_id)
    seen = 0
    try:
        while getattr(track, "readyState", "live") != "ended":
            frame = await recv()
            if record_frame(session_id, frame):
                seen += 1
    except Exception:
        log.info("webrtc %s inbound video ended frames=%s", session_id, seen)
