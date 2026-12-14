"""Frost reads the camera and leaves a text note.

Inkling (the local vision server) takes the recent JPEGs and returns one
chat completion. That string is the whole model output: no masks, no
boxes, no audio. Ripley does not speak it. Bishop may consider the latest
note, and may call frost_consult the way he calls grok_consult.
"""
from __future__ import annotations

import logging
import time
from contextvars import ContextVar

log = logging.getLogger("hsengine.engine.frost")

_GAP_S = 15.0
# session_id -> (monotonic, text)
_notes: dict[str, tuple[float, str]] = {}
_active: ContextVar[str] = ContextVar("frost_session", default="")


def bind_session(session_id: str):
    return _active.set(session_id or "")


def reset_session(token) -> None:
    _active.reset(token)


def current_session() -> str:
    return _active.get()


def clear(session_id: str = "") -> None:
    if session_id:
        _notes.pop(session_id, None)
        return
    _notes.clear()


def latest(session_id: str) -> str:
    row = _notes.get(session_id)
    return row[1] if row else ""


def consult(session_id: str, question: str = "") -> dict[str, str | bool]:
    """One Frost note from the frames already on this call."""
    from hsengine.engine.webrtc_video_in import frames_for_turn, live_sessions

    session_id = session_id or current_session()
    if not session_id:
        live = live_sessions()
        session_id = live[0] if len(live) == 1 else ""
    frames = frames_for_turn(session_id)
    if not frames:
        return {"ok": False, "text": "", "error": "no camera frames"}
    text = _complete(frames, question)
    if text:
        _notes[session_id] = (time.monotonic(), text)
        log.info("frost session=%s chars=%s", session_id, len(text))
    return {"ok": bool(text), "text": text, "error": "" if text else "vision unavailable"}


def note_for(session_id: str) -> str:
    """Latest note, refreshed when the camera is live and the note is stale."""
    from hsengine.engine.webrtc_video_in import frames_for_turn

    if not frames_for_turn(session_id):
        return ""
    row = _notes.get(session_id)
    if row and time.monotonic() - row[0] < _GAP_S:
        return row[1]
    return str(consult(session_id).get("text") or "")


def _complete(frames: list[bytes], question: str) -> str:
    from hsengine.engine.named_bots import load_soul
    from hsengine.engine.webrtc_video_in import local_chat_body

    soul = load_soul("frost") or "You are Frost. One short paragraph about the picture."
    ask = " ".join((question or "").split())
    body = local_chat_body(frames, model="local-vision")
    lead = soul
    if ask:
        lead = soul + "\n\n" + ask
    body["messages"][0]["content"][0]["text"] = lead
    return _post(body)


def _post(body: dict) -> str:
    import json
    import os
    import urllib.error
    import urllib.request

    url = (os.environ.get("HERMES_VIDEO_LOCAL_URL") or "").strip().rstrip("/")
    if not url:
        from hsengine.engine.vision_deploy import local_url

        url = local_url().strip().rstrip("/")
    if not url:
        return ""
    if not url.endswith("/chat/completions"):
        url = url + "/chat/completions"
    request = urllib.request.Request(
        url,
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=8) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except (OSError, urllib.error.URLError, json.JSONDecodeError, TimeoutError):
        log.info("frost vision unavailable")
        return ""
    try:
        text = payload["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError):
        return ""
    return " ".join(str(text).split())[:800]
