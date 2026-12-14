"""Frost reads the camera and leaves a text note.

The frames go out as OpenAI image parts on Engine/Complete capability
``vision``. This engine routes that to Gaius, and Gaius talks to the vLLM
it owns. The reply is one text completion. Ripley does not speak it.
Bishop may consider the latest note, and may call frost_consult the way
he calls grok_consult.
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
    import json

    from hsengine.engine.complete import complete
    from hsengine.engine.named_bots import load_soul
    from hsengine.engine.webrtc_video_in import local_chat_body

    soul = load_soul("frost") or "You are Frost. One short paragraph about the picture."
    ask = " ".join((question or "").split())
    body = local_chat_body(frames, model="local-vision")
    lead = soul
    if ask:
        lead = soul + "\n\n" + ask
    body["messages"][0]["content"][0]["text"] = lead
    try:
        result = complete(
            capability="vision",
            prompt="",
            system_prompt="",
            max_tokens=512,
            temperature=0.2,
            messages_json=json.dumps(body["messages"]),
        )
    except Exception:
        log.info("frost vision unavailable", exc_info=True)
        return ""
    return " ".join((result.text or "").split())[:800]
