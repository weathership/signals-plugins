"""Frost's note is text. Bishop can see it. Ripley's tools cannot."""
from __future__ import annotations

from hsengine.engine import frost
from hsengine.engine.named_bots import bishop_prompt
from hsengine.engine.ops import spoken_tool_defs
from hsengine.engine.webrtc_video_in import record_frame


class _Jpeg:
    def to_image(self):
        from PIL import Image

        return Image.new("RGB", (8, 8), (9, 9, 9))


def setup_function() -> None:
    frost.clear()
    from hsengine.engine.webrtc_video_in import clear

    clear("sess")


def test_no_camera_is_not_a_note() -> None:
    out = frost.consult("sess")
    assert out["ok"] is False
    assert out["text"] == ""


def test_consult_stores_the_completion(monkeypatch) -> None:
    record_frame("sess", _Jpeg(), now=__import__("time").monotonic())
    monkeypatch.setattr(frost, "_complete", lambda frames, question: "A synth on the bench.")
    out = frost.consult("sess", question="the instrument")
    assert out["ok"] is True
    assert out["text"] == "A synth on the bench."
    assert frost.latest("sess") == "A synth on the bench."
    assert frost.note_for("sess") == "A synth on the bench."


def test_complete_sends_the_frames_as_vision_messages(monkeypatch) -> None:
    import json

    from hsengine.engine.federation import CompleteResult

    record_frame("sess", _Jpeg(), now=__import__("time").monotonic())
    seen: dict = {}

    def _fake_complete(**kwargs):
        seen.update(kwargs)
        return CompleteResult(
            text="A red square.",
            model="thinkingmachines/Inkling-2-Mini",
            prompt_tokens=1,
            completion_tokens=3,
            latency_ms=1.0,
            reasoning_content="",
            finish_reason="stop",
            peer="127.0.0.1:50051",
            capability="vision",
        )

    monkeypatch.setattr("hsengine.engine.complete.complete", _fake_complete)
    out = frost.consult("sess")
    assert out["text"] == "A red square."
    assert seen["capability"] == "vision"
    messages = json.loads(seen["messages_json"])
    parts = messages[0]["content"]
    assert parts[1]["type"] == "image_url"
    assert parts[1]["image_url"]["url"].startswith("data:image/jpeg;base64,")


def test_bishop_sees_the_note_and_ripley_has_no_frost_tool() -> None:
    _system, prompt, _max = bishop_prompt(frost="Hands on the keys.", camera=True)
    assert "Hands on the keys." in prompt
    assert "not for her to read aloud" in prompt
    names = [tool["function"]["name"] for tool in spoken_tool_defs()]
    assert "frost_consult" not in names
    assert "grok_consult" in names
