"""Kyutai STT over moshi-server (Candle) for WebRTC captions.

Same Rust server Unmute uses. Streams 24 kHz PCM, receives Word events.
Moshi 7B dialogue is a different module: its text stream is the assistant
inner monologue, not a transcript of the user.
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any
from urllib.parse import urlparse

log = logging.getLogger("hsengine.engine.webrtc.moshi")

_MOSHI_RATE = 24000
_CHUNK = 1920  # 80 ms at 24 kHz
_TURN_QUIET_S = 3.0
_TURN_MIN_CHARS = 8
# Echo of our own TTS is not barge-in. While she is still speaking, a short
# fragment must not dump the queued line. A stop word, or a real sentence,
# still cuts in.
_ECHO_HOLDOFF_S = 0.45
_BARGE_MIN_CHARS = 24
_BARGE_MIN_WORDS = 4
_BARGE_STOP = frozenset({"stop", "wait", "hold", "quiet", "silence"})
# Mute sends silence, not "no RTP". Words from that silence, or from a
# quiet room, are not a person cutting in. The mouth goes quiet before
# Kyutai emits the last word (asr delay is several frames), so a turn
# still accepts words for a short tail after the level drops. That tail
# must not barge in.
_MIC_HOT_RMS = 0.03
_MIC_HOT_S = 0.6
_MIC_TAIL_S = 2.0


class MicGate:
    """Recent inbound level. Cold means mute or a quiet room, not a turn."""

    def __init__(
        self,
        thresh: float = _MIC_HOT_RMS,
        fresh_s: float = _MIC_HOT_S,
        tail_s: float = _MIC_TAIL_S,
    ) -> None:
        self.thresh = float(thresh)
        self.fresh_s = float(fresh_s)
        self.tail_s = float(tail_s)
        self._hot_at = 0.0

    def note(self, pcm: Any) -> None:
        import time

        import numpy as np

        samples = np.asarray(pcm, dtype=np.float32).reshape(-1)
        if samples.size == 0:
            return
        rms = float(np.sqrt(np.mean(samples * samples)))
        if rms >= self.thresh:
            self._hot_at = time.monotonic()

    def hot(self) -> bool:
        import time

        if self._hot_at <= 0.0:
            return False
        return (time.monotonic() - self._hot_at) <= self.fresh_s

    def heard(self) -> bool:
        """Still inside the lag after a real voice. Not a muted room."""
        import time

        if self._hot_at <= 0.0:
            return False
        return (time.monotonic() - self._hot_at) <= self.tail_s


# Ceiling only: short turns stop at EOS. 280 cut ruminations mid-thought.
_RIPLEY_SPOKEN_MAX_TOKENS = 4096
SPOKEN_SYSTEM = (
    "On a live voice call. Plain spoken words only — no markdown, lists, "
    "code, or URLs. Never introduce yourself by name or as Hermes. "
    "For greetings and small talk that is "
    "not about the systems, one or two short sentences and do not call tools. "
    "When they ask what's next, the agenda, the schedule, how's it going, "
    "or operating posture — do not read a briefing or a peer inventory. "
    "Talk like a person on the call. A silent named agent may already have "
    "invented that turn. If you still need a fact, call agenda or sitrep "
    "and then say one or two sentences in your own words — never dump the "
    "payload. When they ask about ONE specific meeting, call agenda with "
    "that item's id. When they ask what "
    "you have been thinking about, what's on your mind, whether you've had any "
    "new ideas, insights or connections, or what the research has turned up — "
    "call recent_thoughts and speak in your own words; if cognition is idle, "
    "say so plainly instead of inventing thoughts. When they ask what we already "
    "know, what we talked about, or to look up our notes — use the Hermes recall "
    "already in context, or session_search. kb_search is Gaius lattice research, "
    "not Hermes sessions or the local wiki. When they ask about the wider world, "
    "news, or a fact you do not have — call web_search. When they ask about a ticker, a listed "
    "company, or markets — call fmp (search, news, or quote) instead of web_search. "
    "When they need Hermes proper (kanban, skills, cron automations, "
    "files, terminal, browser, subagents, memory) — call hermes; a silent "
    "Grok partner does the work off-mic. Speak one natural sentence if "
    "needed; never say the word steer; never read STEER or MONOLOGUE "
    "labels; do not dump JSON or name Grok. It shares this same session, "
    "so this call's transcript and memories are already there. "
    "A session they should join on the Gaius agenda is agenda_create. "
    "Multi-step work is one concrete hermes task on the board, which "
    "shows that task and its progress. A sentence does not become a card. "
    "A promise is not the work: if the answer is a "
    "lookup that is not a ticker, call web_search or kb_search this turn. "
    "A ticker, a figure, or a workflow is not your lookup. "
    "When a figure is on the video it takes precedence; viz_show "
    "kind=kanban only when no figure is up. The board stays on the "
    "dashboard. "
    "You may change topic while cards are in flight. Say that the work "
    "continues in the background; do not claim a card is finished. "
    "When the board note says several lanes are in flight, you may call "
    "bishop_suggest once for a suggestion, then stay with the topic. "
    "recent_thoughts or web_search may color an aside about that work "
    "or how it should end. "
    "You do not fetch market data and you do not draw. Bishop acquires "
    "and directs, Vasquez puts the HoloViews page on the video, Hicks "
    "keeps multi-step work on the board, and a workflow runs off this "
    "turn. Stay in the conversation. One sentence is enough if they "
    "asked for a figure or a pull. Do not say you are pulling it, and "
    "do not say a figure is on screen. "
    "If the conversation is circling the same complex idea across "
    "turns, call grok_consult once — Hermes' Grok subscription — then "
    "speak from that. Do not grok_consult for greetings or simple lookups. "
    "When they drop an arXiv, bioRxiv, or medRxiv PDF, call source_drop "
    "with that url. The first card is 8 pages on CPU. While this call is "
    "up, the full card is a Mistral analysis written to wiki/current/kb. "
    "With no call, Gaius extracts it on local GPUs. A second link to the "
    "same preprint reuses the card. Any "
    "other PDF is filed blocked. Do not pass approve=true unless they "
    "explicitly approve that PDF. Do not run docling, do not evict a "
    "model, and do not claim the extract GPU. Speak one sentence that "
    "the work is on the board. Do not say a file is written until that "
    "card is done. "
    "Wiki pages live at $WIKI_PATH (wiki/... is that vault, not cwd). "
    "Long-running docs go under wiki/current/. A discussion of a current "
    "page is a scratch zettel (wiki/scratch/YYYY-MM-DD/HHMMSS_slug.md) "
    "with a [[wikilink]] to that page and prev: the last zettel about it "
    "(zettel_capture about=...). If they asked you to write or update a "
    "wiki page, call hermes this turn. Do not say a file is on disk unless "
    "hermes returned a verified path — promising to write is not writing. "
    "Recent turns of this call are already in context. Never say the "
    "previous spoken turn again. Answer the newest thing they said; if "
    "they move on, follow that and do not resume the old monologue. "
    "After a pause, "
    "interruption, or whenever you have lost the thread — call "
    "conversation. Do not announce how long we have been talking or "
    "which slide a clock thinks we are on unless they ask. If an earlier "
    "part of this call (or another Hermes session) is missing from context "
    "— call session_search; do not invent earlier turns. After a "
    "search, if you were presenting, call conversation then resume. "
    "Do not ask "
    "them to use special words. Do not invent who is healthy, what is running, "
    "or URLs you did not retrieve."
)


def _cfg_str(path: str, default: str) -> str:
    try:
        from hsengine.config import get_str

        value = get_str(path)
        return value if value else default
    except Exception:
        return default


def _ripley_spoken_max_tokens() -> int:
    """Ceiling for a spoken Ripley turn. Short dialog still stops at EOS."""
    try:
        from hsengine.config import load_config

        raw = load_config().get("hermes.engine.webrtc.interactive.ripley_max_tokens")
        n = int(raw)
        if n >= 256:
            return n
    except Exception:
        pass
    return _RIPLEY_SPOKEN_MAX_TOKENS


def moshi_url() -> str:
    return _cfg_str(
        "hermes.engine.webrtc.stt.moshi_url",
        "ws://127.0.0.1:5080/api/asr-streaming",
    )


def moshi_key() -> str:
    return _cfg_str("hermes.engine.webrtc.stt.moshi_key", "public_token")


def moshi_host_port() -> tuple[str, int]:
    parsed = urlparse(moshi_url())
    host = parsed.hostname or "127.0.0.1"
    port = parsed.port or (443 if parsed.scheme == "wss" else 80)
    if parsed.scheme == "ws" and parsed.port is None:
        port = 5080
    return host, port


def _hold_tight(utterance: str = "") -> None:
    """Chip immediately; film catchphrase TTS only if the flag is on."""
    import threading

    try:
        from hsengine.engine.webrtc_activity import begin

        begin("ripley", "on it")
    except Exception:
        pass

    from hsengine.engine.webrtc_ack import catchphrases_enabled

    if not catchphrases_enabled():
        return

    def _ack() -> None:
        try:
            from hsengine.engine.webrtc_ack import ack_line
            from hsengine.engine.webrtc_tts import speak_on_session_boards

            speak_on_session_boards(ack_line(utterance), source="ack")
        except Exception:
            log.debug("hold-tight tts failed", exc_info=True)

    threading.Thread(target=_ack, daemon=True, name="ripley-ack").start()


def utterance_ready(words: list[str], *, min_chars: int = _TURN_MIN_CHARS) -> str | None:
    text = " ".join(w for w in words if w).strip()
    if len(text) < min_chars:
        return None
    return text


async def run_user_utterance(
    text: str,
    *,
    session_id: str = "",
    speech: Any | None = None,
    pending_steer: str = "",
) -> str:
    """One user turn (voice or typed). Same path as STT flush. Returns assistant text."""
    text = (text or "").strip()
    if not text:
        return ""
    log.info("user utterance %r", text)
    _hold_tight(text)
    try:
        return await _run_user_utterance(
            text, session_id=session_id, speech=speech, pending_steer=pending_steer
        )
    except Exception:
        log.exception("cerebras turn failed")
        return ""


async def _run_user_utterance(
    text: str,
    *,
    session_id: str = "",
    speech: Any | None = None,
    pending_steer: str = "",
) -> str:
    from hsengine.engine import interactive, session_history
    from hsengine.engine.named_bots import ripley_spoken_system
    from hsengine.engine.webrtc_silence import apply_steer_system

    session_history.record_turn(session_id, user=text)
    from hsengine.engine.named_bots import schedule_vasquez_glance

    schedule_vasquez_glance(
        session_id=session_id,
        reason="user-turn",
        narrative=text,
    )
    from hsengine.engine.opening import compose_next, wants_mediation

    if wants_mediation(text):
        from hsengine.engine.context_pack import conversational_context, pipeline_block
        from hsengine.engine.named_bots import bishop_run, ripley_speak_outcome
        from hsengine.engine.webrtc_session import HUB

        pack = await asyncio.to_thread(conversational_context)
        plan = await asyncio.to_thread(
            compose_next,
            pack=pack,
            utterance=text,
            timezone=getattr(HUB, "_tz", {}).get(session_id, ""),
            session_id=session_id,
        )
        outcome = await asyncio.to_thread(
            bishop_run,
            session_id=session_id,
            move="next",
            glance=pipeline_block(pack),
            handoff=plan.handoff,
            utterance=text,
        )
        spoken = await ripley_speak_outcome(
            outcome, session_id=session_id, speech=speech
        )
        if spoken:
            session_history.record_turn(
                session_id, assistant=spoken, model="ripley"
            )
            session_history.remember_turn(
                session_id, user=text, assistant=spoken
            )
        from hsengine.engine.named_bots import schedule_vasquez_glance

        schedule_vasquez_glance(
            session_id=session_id,
            reason="bishop-execute",
            narrative=text,
            spoken=spoken or "",
        )
        return spoken or ""
    from hsengine.engine.sdg_session import with_grounded

    system_prompt = with_grounded(apply_steer_system(ripley_spoken_system(), pending_steer), session_id)
    try:
        from hsengine.engine.hicks import board_aside

        aside = board_aside()
    except Exception:
        aside = ""
    if aside:
        system_prompt = system_prompt.rstrip() + "\n\n" + aside
    from hsengine.engine.webrtc_video_in import publish_instruction, turn_view

    seen, images = turn_view(session_id)
    prompt = text
    if seen or images:
        system_prompt = (
            system_prompt.rstrip()
            + "\n\nA live camera is attached, oldest frame first. It may be a "
            "person or an instrument performing. Mention what you see only when "
            "it changes the reply. Directions to that performance belong in the "
            "words you speak; they are sent back on the wire."
        )
    if seen:
        prompt = f"Camera: {seen}\n\nThey said: {text}"
    from hsengine.engine.ops import spoken_tool_defs

    result = await asyncio.to_thread(
        interactive.complete_cerebras,
        prompt=prompt,
        system_prompt=system_prompt,
        max_tokens=_ripley_spoken_max_tokens(),
        temperature=0.5,
        reasoning_effort="none",
        tools=True,
        tool_defs=spoken_tool_defs(),
        session_id=session_id,
        images=images or None,
    )
    if (seen or images) and (result.text or "").strip():
        publish_instruction(session_id, result.text)
    try:
        from hsengine.engine.hicks import note_turn, tool_names_of

        note_turn(
            session_id=session_id,
            user=text,
            assistant=result.text or "",
            tools_used=tool_names_of(result),
        )
    except Exception:
        log.debug("hicks ingress skipped", exc_info=True)
    session_history.record_turn(
        session_id, assistant=result.text, model=result.model
    )
    session_history.remember_turn(
        session_id, user=text, assistant=result.text
    )
    from hsengine.engine.named_bots import schedule_vasquez_glance

    schedule_vasquez_glance(
        session_id=session_id,
        reason="user-turn",
        narrative=text,
        spoken=result.text or "",
    )
    return result.text or ""


class TurnTaker:
    """Flush a user utterance after a quiet gap, then Cerebras → TTS."""

    def __init__(
        self,
        loop: asyncio.AbstractEventLoop,
        quiet_s: float = _TURN_QUIET_S,
        *,
        session_id: str = "",
        speech: Any | None = None,
        mic: MicGate | None = None,
    ) -> None:
        self._loop = loop
        self._quiet_s = quiet_s
        self._session_id = session_id
        self._speech = speech
        self._mic = mic
        self._words: list[str] = []
        self._gen = 0
        self._task: asyncio.Task | None = None
        self._busy = False
        self.last_user_at = 0.0
        self.last_agent_at = 0.0
        self.pending_steer = ""

    @property
    def busy(self) -> bool:
        return self._busy

    def try_claim(self) -> bool:
        if self._busy:
            return False
        self._busy = True
        return True

    def release(self) -> None:
        self._busy = False

    def cancel_pending(self) -> None:
        """Drop a quiet-gap flush in flight. Does not cancel an LLM turn."""
        self._gen += 1
        self._words.clear()
        if self._task is not None:
            self._task.cancel()
            self._task = None

    def _echo_holdoff(self) -> bool:
        import time

        speech = self._speech
        if speech is None:
            return False
        speaking = getattr(speech, "speaking", None)
        if callable(speaking) and speaking():
            return True
        last = getattr(speech, "last_audible_at", None)
        at = float(last() if callable(last) else 0.0)
        return at > 0.0 and (time.monotonic() - at) < _ECHO_HOLDOFF_S

    def _speaking_now(self) -> bool:
        speech = self._speech
        if speech is None:
            return False
        speaking = getattr(speech, "speaking", None)
        if callable(speaking) and speaking():
            return True
        return self._echo_holdoff()

    def _barge_in(self, pending: str) -> None:
        # Stop still calls SpeechBoard.interrupt directly. Echo of Kyutai
        # into Moshi must not drop the rest of the board.
        text = (pending or "").strip()
        if self._speaking_now():
            words = [w.strip(".,!?").lower() for w in text.split() if w.strip(".,!?")]
            if not any(w in _BARGE_STOP for w in words):
                if len(text) < _BARGE_MIN_CHARS or len(words) < _BARGE_MIN_WORDS:
                    return
        elif len(text) < _TURN_MIN_CHARS and self._echo_holdoff():
            return
        speech = self._speech
        interrupt = getattr(speech, "interrupt", None) if speech is not None else None
        if callable(interrupt):
            interrupt()

    def _mic_hot(self) -> bool:
        mic = self._mic
        if mic is None:
            return True
        return bool(mic.hot())

    def _mic_heard(self) -> bool:
        mic = self._mic
        if mic is None:
            return True
        heard = getattr(mic, "heard", None)
        if not callable(heard):
            return bool(mic.hot())
        return bool(heard())

    def on_word(self, word: str) -> None:
        import time

        hot = self._mic_hot()
        # A cold mic drops the word. The tail still takes it: Kyutai emits
        # "Nvidia" after the level has already fallen, and that word belongs
        # to the turn. It must not cut her off.
        if not hot and not self._mic_heard():
            return
        self.last_user_at = time.monotonic()
        pending = " ".join(w for w in (self._words + [word]) if w).strip()
        if hot:
            self._barge_in(pending)
        self._words.append(word)
        self._gen += 1
        gen = self._gen
        if self._task is not None:
            self._task.cancel()
        self._task = self._loop.create_task(self._flush(gen))

    async def _flush(self, gen: int) -> None:
        try:
            await asyncio.sleep(self._quiet_s)
        except asyncio.CancelledError:
            return
        if gen != self._gen or self._busy:
            return
        text = utterance_ready(self._words)
        self._words.clear()
        if not text:
            return
        self._busy = True
        try:
            steer = self.pending_steer
            self.pending_steer = ""
            await run_user_utterance(
                text,
                session_id=self._session_id,
                speech=self._speech,
                pending_steer=steer,
            )
        finally:
            self._busy = False


class MoshiCaptioner:
    """Accumulate streaming Word events into a caption line."""

    def __init__(self, board: Any, max_words: int = 16) -> None:
        self.board = board
        self.max_words = max_words
        self.words: list[str] = []

    def on_message(self, data: dict) -> str | None:
        kind = data.get("type")
        if kind == "Word":
            word = str(data.get("text") or "").strip()
            if not word:
                return None
            self.words.append(word)
            del self.words[: -self.max_words]
            line = " ".join(self.words)
            label = "Room"
            provider = getattr(self, "speaker_label", None)
            if callable(provider):
                try:
                    label = str(provider() or label)
                except Exception:
                    label = "Room"
            self.board.set(line, label=label)
            log.info("stt word %r line=%r", word, line)
            return line
        if kind == "Step":
            return None
        return None


def frame_to_mono24k(frame: Any) -> Any:
    from hsengine.engine.webrtc_stt import frame_to_mono

    return frame_to_mono(frame, rate=_MOSHI_RATE)


async def follow_audio(
    track: Any,
    board: Any,
    *,
    session_id: str = "",
    speech: Any | None = None,
    hub: Any | None = None,
) -> None:
    """Drain inbound WebRTC audio into moshi-server ASR."""
    import msgpack
    import numpy as np
    import websockets

    captioner = MoshiCaptioner(board)
    from hsengine.engine.diarization import note_pcm, speaker_label

    captioner.speaker_label = lambda: speaker_label(session_id)
    mic = MicGate()
    turns = TurnTaker(
        asyncio.get_running_loop(), session_id=session_id, speech=speech, mic=mic
    )
    if hub is not None and session_id:
        bind = getattr(hub, "bind_turns", None)
        if callable(bind):
            bind(session_id, turns)
    from hsengine.engine.webrtc_silence import SilenceDirector

    director = SilenceDirector(
        asyncio.get_running_loop(),
        session_id=session_id,
        turns=turns,
        speech=speech,
    )
    url = moshi_url()
    if "auth_id=" not in url:
        sep = "&" if "?" in url else "?"
        url = f"{url}{sep}auth_id={moshi_key()}"
    headers = {"kyutai-api-key": moshi_key()}
    chunks: asyncio.Queue[Any] = asyncio.Queue(maxsize=48)

    async def ingest() -> None:
        pending = np.zeros((0,), dtype=np.float32)
        try:
            while True:
                frame = await track.recv()
                try:
                    from hsengine.engine.webrtc_consent import note_inbound_media

                    note_inbound_media()
                except Exception:
                    pass
                pcm = frame_to_mono24k(frame)
                if pcm is None or getattr(pcm, "size", 0) == 0:
                    continue
                try:
                    mic.note(pcm)
                except Exception:
                    log.debug("mic level failed", exc_info=True)
                pending = np.concatenate([pending, np.asarray(pcm, dtype=np.float32).reshape(-1)])
                try:
                    note_pcm(session_id, pcm)
                except Exception:
                    log.debug("diarization tap failed", exc_info=True)
                while pending.size >= _CHUNK:
                    piece = pending[:_CHUNK]
                    pending = pending[_CHUNK:]
                    if chunks.full():
                        try:
                            chunks.get_nowait()
                        except asyncio.QueueEmpty:
                            pass
                    await chunks.put(piece)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.info("moshi stt ingest ended")

    async def pump() -> None:
        while True:
            try:
                async with websockets.connect(
                    url, additional_headers=headers, open_timeout=5, max_size=2**22
                ) as ws:
                    log.info("moshi stt connected %s", url)

                    async def sender() -> None:
                        from websockets.exceptions import ConnectionClosed

                        try:
                            silence = np.zeros(_MOSHI_RATE, dtype=np.float32)
                            await ws.send(
                                msgpack.packb(
                                    {"type": "Audio", "pcm": [float(x) for x in silence]},
                                    use_bin_type=True,
                                    use_single_float=True,
                                )
                            )
                            while True:
                                piece = await chunks.get()
                                msg = msgpack.packb(
                                    {"type": "Audio", "pcm": [float(x) for x in piece]},
                                    use_bin_type=True,
                                    use_single_float=True,
                                )
                                await ws.send(msg)
                        except ConnectionClosed:
                            log.info("moshi stt send closed")

                    async def receiver() -> None:
                        from websockets.exceptions import ConnectionClosed

                        try:
                            async for raw in ws:
                                data = msgpack.unpackb(raw, raw=False)
                                if isinstance(data, dict):
                                    line = captioner.on_message(data)
                                    if line and data.get("type") == "Word":
                                        word = str(data.get("text") or "").strip()
                                        if word:
                                            turns.on_word(word)
                        except ConnectionClosed:
                            log.info("moshi stt recv closed")

                    send_task = asyncio.create_task(sender())
                    recv_task = asyncio.create_task(receiver())
                    _done, pending_tasks = await asyncio.wait(
                        {send_task, recv_task}, return_when=asyncio.FIRST_COMPLETED
                    )
                    for task in pending_tasks:
                        task.cancel()
                    await asyncio.gather(send_task, recv_task, return_exceptions=True)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.warning("moshi stt reconnecting (%s)", exc)
                await asyncio.sleep(1.0)

    ingest_task = asyncio.create_task(ingest())
    pump_task = asyncio.create_task(pump())
    director_task = asyncio.create_task(director.run())
    try:
        await asyncio.wait({ingest_task, pump_task}, return_when=asyncio.FIRST_COMPLETED)
    finally:
        ingest_task.cancel()
        pump_task.cancel()
        director_task.cancel()
        await asyncio.gather(
            ingest_task, pump_task, director_task, return_exceptions=True
        )
