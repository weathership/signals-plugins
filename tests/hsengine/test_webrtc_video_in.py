"""Inbound camera frames and the instruction Synth reads back."""
from __future__ import annotations

import json
import time

from PIL import Image

from hsengine.engine import webrtc_video_in as video


class _Frame:
    def __init__(self, image: Image.Image) -> None:
        self.image = image

    def to_image(self) -> Image.Image:
        return self.image


def setup_function() -> None:
    video.clear("sess")


def test_samples_are_one_second_apart() -> None:
    image = Image.new("RGB", (80, 40), (10, 20, 30))
    assert video.record_frame("sess", _Frame(image), now=10.0) is True
    assert video.record_frame("sess", _Frame(image), now=10.4) is False
    assert video.record_frame("sess", _Frame(image), now=11.1) is True
    frames = video.frames_for_turn("sess", now=12.0)
    assert len(frames) == 2
    assert frames[0].startswith(b"\xff\xd8")


def test_stale_frames_drop_off_the_turn() -> None:
    image = Image.new("RGB", (8, 8), (1, 2, 3))
    video.record_frame("sess", _Frame(image), now=1.0)
    assert video.frames_for_turn("sess", now=1.0 + video.MAX_AGE_S + 1) == []


def test_local_body_is_a_vision_chat() -> None:
    body = video.local_chat_body([b"\xff\xd8\xff"], model="qwen-vl")
    content = body["messages"][0]["content"]
    assert body["model"] == "qwen-vl"
    assert content[1]["type"] == "image_url"
    assert content[1]["image_url"]["url"].startswith("data:image/jpeg;base64,")


def test_unset_local_url_adds_no_caption(monkeypatch) -> None:
    monkeypatch.delenv("HERMES_VIDEO_LOCAL_URL", raising=False)
    assert video.local_caption([b"\xff\xd8"]) == ""


def test_remote_frames_can_be_turned_off(monkeypatch) -> None:
    monkeypatch.setenv("HERMES_VIDEO_REMOTE", "0")
    assert video.remote_frames([b"a"]) == []
    monkeypatch.setenv("HERMES_VIDEO_REMOTE", "1")
    assert video.remote_frames([b"a"]) == [b"a"]


def test_instruction_is_one_json_object_and_sends_when_open() -> None:
    sent: list[str] = []

    class _Channel:
        readyState = "open"

        def send(self, payload: str) -> None:
            sent.append(payload)

    video.bind_instructions("sess", _Channel())
    payload = video.publish_instruction("sess", "  bring the hats down  ")
    assert sent == [payload]
    parsed = json.loads(payload)
    assert parsed["text"] == "bring the hats down"
    assert isinstance(parsed["at"], float)


def test_reflect_paints_the_latest_frame_onto_the_outbound_picture(monkeypatch) -> None:
    shown: list[bytes] = []
    monkeypatch.setattr(video, "_show_on_program", lambda blob: shown.append(blob))
    monkeypatch.setattr(video, "_hide_if_camera", lambda: shown.append(b"hide"))
    image = Image.new("RGB", (8, 8), (4, 5, 6))
    now = time.monotonic()
    video.record_frame("sess", _Frame(image), now=now)
    assert video.apply_reflect_message("sess", b'{"on": true}') is True
    assert shown and shown[0].startswith(b"\xff\xd8")
    video.record_frame("sess", _Frame(image), now=now + 0.3)
    assert len(shown) == 2
    assert video.apply_reflect_message("sess", '{"on": false}') is False
    assert shown[-1] == b"hide"
    assert video.reflecting("sess") is False


def test_closed_channel_still_returns_the_cue() -> None:
    class _Channel:
        readyState = "closed"

        def send(self, payload: str) -> None:
            raise AssertionError(payload)

    video.bind_instructions("sess", _Channel())
    parsed = json.loads(video.publish_instruction("sess", "hold"))
    assert parsed["text"] == "hold"
