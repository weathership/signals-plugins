"""Engine-local WebRTC: loop a forward-sim clip as the outbound media.

Not zndx.engine.v1. Signaling is HermesEngine.WebRtcOffer (SDP). Media is
UDP from this process (host net; bwrap shares net). Inbound tracks (laptop
mic) are accepted so the PC is duplex-ready; this slice does not STT them.

aiortc MediaPlayer(loop=True) seeks back to PTS 0; browsers freeze after
one pass. LoopingFileTrack reopens the file and keeps PTS increasing.
"""
from __future__ import annotations

import asyncio
import logging
import time
import uuid
from pathlib import Path

from hsengine.config import get_str

log = logging.getLogger("hsengine.engine.webrtc")

ICE_SERVERS = ["stun:stun.l.google.com:19302"]
ICE_TIMEOUT_S = 5.0

_FIXTURE = Path(__file__).resolve().parents[1] / "media" / "fixtures" / "demo.mp4"


class WebRtcUnavailable(RuntimeError):
    """aiortc extra is not installed."""


def video_path() -> Path | None:
    try:
        configured = get_str("hermes.engine.webrtc.video")
    except Exception:
        configured = ""
    for raw in (configured, str(_FIXTURE)):
        if not raw:
            continue
        path = Path(raw)
        if path.is_file():
            return path
    return None


def looping_tracks(src: Path) -> tuple[object | None, object | None, object]:
    """Looping video from *src*. Clip soundtrack is not used (agent speech only).

    Returns (video, None, soundtrack_gate). Gate is unused while the file
    bed is omitted; kept so we can restore clip audio later.
    """
    from aiortc import MediaStreamTrack
    from aiortc.contrib.media import MediaPlayer
    from aiortc.mediastreams import MediaStreamError

    from hsengine.engine.webrtc_mix import SoundtrackGate

    class LoopingFileTrack(MediaStreamTrack):
        def __init__(self, path: Path, kind: str, gate: SoundtrackGate) -> None:
            super().__init__()
            self.kind = kind
            self._path = path
            self._gate = gate
            self._player: object | None = None
            self._inner: object | None = None
            self._offset = 0
            self._last_pts: int | None = None

        def _ensure(self) -> None:
            if self._inner is not None:
                return
            player = MediaPlayer(str(self._path))
            inner = player.video if self.kind == "video" else player.audio
            if inner is None:
                raise FileNotFoundError(f"no {self.kind} track in {self._path}")
            self._player = player
            self._inner = inner

        def _close_inner(self) -> None:
            inner, self._inner = self._inner, None
            self._player = None
            if inner is None:
                return
            try:
                inner.stop()
            except Exception:
                log.debug("webrtc stop inner %s", self.kind, exc_info=True)

        async def recv(self):
            if self.readyState != "live":
                raise MediaStreamError
            while True:
                self._ensure()
                try:
                    frame = await self._inner.recv()  # type: ignore[union-attr]
                except MediaStreamError:
                    self._gate.on_track_eof(self.kind)
                    self._close_inner()
                    if self._last_pts is not None:
                        self._offset = self._last_pts + 1
                    continue
                pts = getattr(frame, "pts", None)
                if pts is not None:
                    frame.pts = int(pts) + self._offset
                    self._last_pts = frame.pts
                return frame

        def stop(self) -> None:
            self._close_inner()
            super().stop()

    probe = MediaPlayer(str(src))
    has_video = probe.video is not None
    for media in (probe.video, probe.audio):
        if media is None:
            continue
        try:
            media.stop()
        except Exception:
            log.debug("webrtc stop probe", exc_info=True)
    gate = SoundtrackGate(has_video=has_video)
    video = LoopingFileTrack(src, "video", gate) if has_video else None
    return video, None, gate


def _spoken_caption_label() -> str:
    """Name on the caption. Comes from the configured spoken bot, not a pronoun."""
    try:
        from hsengine.engine.named_bots import _RIPLEY_META

        name = str(_RIPLEY_META.get("display_name") or "").strip()
        if name:
            return name
    except Exception:
        pass
    return "Agent"


class WebRtcHub:
    def __init__(self) -> None:
        self._pcs: dict[str, object] = {}
        self._tracks: dict[str, list[object]] = {}
        self._tasks: dict[str, list[asyncio.Task]] = {}
        self._speech: dict[str, object] = {}
        self._captions: dict[str, object] = {}
        self._turns: dict[str, object] = {}
        self._agenda: dict[str, str] = {}
        self._started: dict[str, float] = {}
        self._material: dict[str, dict] = {}
        self._tz: dict[str, str] = {}
        self._loop: asyncio.AbstractEventLoop | None = None

    async def offer(
        self, sdp: str, typ: str = "offer", agenda_id: str = "", timezone: str = ""
    ) -> dict[str, str]:
        try:
            from aiortc import (
                RTCConfiguration,
                RTCIceServer,
                RTCPeerConnection,
                RTCSessionDescription,
            )
        except ImportError as e:
            raise WebRtcUnavailable("aiortc is not installed (hermes-agent[engine])") from e

        src = video_path()
        if src is None:
            raise FileNotFoundError(
                "no WebRTC source clip; set HERMES_WEBRTC_VIDEO or place demo.mp4"
            )

        from hsengine.engine.webrtc_consent import install as install_consent

        install_consent()
        config = RTCConfiguration(
            iceServers=[RTCIceServer(urls=list(ICE_SERVERS))] if ICE_SERVERS else []
        )
        pc = RTCPeerConnection(configuration=config)
        session_id = uuid.uuid4().hex[:12]
        self._pcs[session_id] = pc
        self._started[session_id] = time.monotonic()
        self._loop = asyncio.get_running_loop()
        from hsengine.engine import webrtc_viz

        webrtc_viz.bind_loop(self._loop)

        from hsengine.engine import interactive
        from hsengine.engine.webrtc_activity import ActivityBoard, bind as bind_activity
        from hsengine.engine.webrtc_captions import CaptionBoard, caption_track
        from hsengine.engine.webrtc_mix import SpeechBoard, mix_audio_track
        from hsengine.engine.webrtc_stt import follow_audio, stt_available

        await interactive.enter_async(owner=f"webrtc:{session_id}")
        from hsengine.engine import session_history

        session_history.open_session(session_id)
        from hsengine.engine.sdg_session import begin

        begin(session_id, session_history.hermes_session_id(session_id))
        aid = (agenda_id or "").strip()
        if aid:
            self._agenda[session_id] = aid
        tz = (timezone or "").strip()
        if tz:
            self._tz[session_id] = tz
        log.info(
            "webrtc offer session=%s agenda_id=%s tz=%s",
            session_id,
            aid or "-",
            tz or "-",
        )
        try:
            board = CaptionBoard()
            activity = ActivityBoard()
            bind_activity(activity)
            loop = asyncio.get_running_loop()
            captions = stt_available()
            if not captions:
                raise RuntimeError("agent-rtc STT unavailable after interactive enter")
        except Exception:
            await self._drop(session_id)
            raise
        video, _clip_audio, _gate = looping_tracks(src)
        speech = SpeechBoard()
        self._speech[session_id] = speech
        self._captions[session_id] = board
        tracks: list[object] = []
        if video is not None:
            painted = caption_track(video, board, activity) if captions else video
            pc.addTrack(painted)  # type: ignore[arg-type]
            tracks.append(painted)
        mixed = mix_audio_track(None, speech)
        pc.addTrack(mixed)  # type: ignore[arg-type]
        tracks.append(mixed)
        if video is None:
            await self._drop(session_id)
            raise FileNotFoundError(f"no video track in {src}")
        self._tracks[session_id] = tracks
        stt_started: set[str] = set()
        video_started: set[str] = set()

        def _start_stt(track) -> None:
            if track is None or getattr(track, "kind", "") != "audio" or not captions:
                return
            tid = str(getattr(track, "id", "") or id(track))
            if tid in stt_started:
                return
            stt_started.add(tid)
            log.info(
                "webrtc %s inbound audio id=%s ready=%s",
                session_id,
                tid,
                getattr(track, "readyState", ""),
            )
            task = loop.create_task(
                follow_audio(
                    track, board, session_id=session_id, speech=speech, hub=self
                )
            )
            self._tasks.setdefault(session_id, []).append(task)

        def _start_video(track) -> None:
            if track is None or getattr(track, "kind", "") != "video":
                return
            tid = str(getattr(track, "id", "") or id(track))
            if tid in video_started:
                return
            video_started.add(tid)
            log.info("webrtc %s inbound video id=%s", session_id, tid)
            from hsengine.engine.webrtc_video_in import follow_video

            task = loop.create_task(follow_video(track, session_id))
            self._tasks.setdefault(session_id, []).append(task)

        @pc.on("connectionstatechange")
        async def _on_state() -> None:
            log.info("webrtc %s state=%s", session_id, pc.connectionState)
            if pc.connectionState in ("failed", "closed"):
                await self._drop(session_id)

        @pc.on("datachannel")
        def _on_datachannel(channel) -> None:
            label = getattr(channel, "label", "")
            log.info("webrtc %s datachannel %s", session_id, label)
            if label != "reflect":
                return

            @channel.on("message")
            def _on_reflect(message) -> None:
                from hsengine.engine.webrtc_video_in import apply_reflect_message

                apply_reflect_message(session_id, message)

        @pc.on("track")
        def _on_track(track) -> None:
            log.info("webrtc %s inbound %s", session_id, track.kind)
            _start_stt(track)
            _start_video(track)

        audio_dir = [
            line
            for line in (sdp or "").splitlines()
            if line.startswith("m=audio") or line.startswith("a=send") or line.startswith("a=recv")
        ]
        log.info("webrtc %s offer audio %s", session_id, audio_dir[:8] or "none")

        await pc.setRemoteDescription(RTCSessionDescription(sdp=sdp, type=typ or "offer"))
        for tr in pc.getTransceivers():
            recv = getattr(tr, "receiver", None)
            inbound = getattr(recv, "track", None) if recv is not None else None
            _start_stt(inbound)
            _start_video(inbound)
        from hsengine.engine.webrtc_video_in import bind_instructions

        try:
            bind_instructions(session_id, pc.createDataChannel("instructions"))
        except Exception:
            log.debug("webrtc %s instructions channel skipped", session_id, exc_info=True)
        if captions and not stt_started:
            log.warning(
                "webrtc %s no inbound mic — captions and replies will stay silent",
                session_id,
            )
        answer = await pc.createAnswer()
        await pc.setLocalDescription(answer)
        await _ice_complete(pc)

        async def _opening() -> None:
            try:
                from hsengine.engine.agenda_deck import load_agenda_session
                from hsengine.engine.context_pack import (
                    conversational_context,
                    pipeline_block,
                )
                from hsengine.engine.named_bots import (
                    bishop_run,
                    ensure_bots,
                    ripley_speak_outcome,
                )

                aid = self._agenda.get(session_id, "")
                session = {}
                if aid:
                    session = await asyncio.to_thread(load_agenda_session, aid)
                    if session:
                        self._material[session_id] = session
                    log.info(
                        "webrtc opening agenda_id=%s title=%s deck=%s public=%s",
                        aid,
                        session.get("title") or "-",
                        "yes" if session.get("deck") else "no",
                        "yes" if session.get("public") else "no",
                    )
                pack = await asyncio.to_thread(conversational_context, agenda_id=aid)
                if aid:
                    pack["agenda_id"] = aid
                if session:
                    if session.get("title"):
                        pack["agenda_title"] = session["title"]
                    public = (session.get("public") or "").strip()
                    if public:
                        pack["agenda_item"] = public[:1200]
                    if session.get("origin_project"):
                        pack["origin_project"] = str(session["origin_project"])
                    if session.get("session_prompt"):
                        pack["session_prompt"] = str(session["session_prompt"])
                    if session.get("materials"):
                        pack["materials"] = str(session["materials"])
                    log.info(
                        "webrtc opening origin=%s prompt=%s materials=%s",
                        pack.get("origin_project") or "-",
                        "yes" if pack.get("session_prompt") else "no",
                        "yes" if pack.get("materials") else "no",
                    )
                from hsengine.engine.opening import compose_opening

                plan = await asyncio.to_thread(
                    compose_opening,
                    pack=pack,
                    timezone=self._tz.get(session_id, ""),
                    session_id=session_id,
                )
                log.info(
                    "webrtc opening pack=%s seq=%s tz=%s",
                    ",".join(sorted(pack)) or "empty",
                    "→".join(plan.sequence),
                    plan.listener.timezone,
                )
                from hsengine.engine.opening import greeting_facts
                from hsengine.engine.named_bots import speak_connect_greeting

                greeted = ""
                try:
                    greeted = await asyncio.to_thread(
                        speak_connect_greeting,
                        session_id=session_id,
                        facts=greeting_facts(pack, plan.listener),
                    )
                except Exception:
                    log.exception("connect greeting failed")
                if greeted:
                    turns = self._turns.get(session_id)
                    if turns is not None and hasattr(turns, "last_agent_at"):
                        turns.last_agent_at = time.monotonic()
                    plan.handoff = (
                        (plan.handoff + "\n") if plan.handoff else ""
                    ) + (
                        "A greeting was already spoken aloud from the facts. "
                        "Do not greet again. Invent only the next beat."
                    )
                await asyncio.to_thread(ensure_bots)
                outcome = await asyncio.to_thread(
                    bishop_run,
                    session_id=session_id,
                    move="open",
                    glance=pipeline_block(pack),
                    handoff=plan.handoff,
                )
                log.info(
                    "webrtc opening bishop steer=%s monologue=%s",
                    "yes" if outcome.steer else "no",
                    "yes" if outcome.monologue else "no",
                )
                parts = [greeted] if greeted else []
                if outcome.monologue:
                    later = await ripley_speak_outcome(
                        outcome,
                        session_id=session_id,
                        speech=self._speech.get(session_id),
                    )
                    if later:
                        parts.append(later)
                elif not greeted:
                    log.warning(
                        "webrtc opening bishop empty and greeting empty session=%s",
                        session_id,
                    )
                spoken = " ".join(parts).strip()
                from hsengine.engine import session_history

                if spoken:
                    session_history.record_turn(
                        session_id, assistant=spoken, model="ripley"
                    )
                from hsengine.engine.named_bots import schedule_vasquez_glance

                schedule_vasquez_glance(
                    session_id=session_id,
                    reason="opening",
                    spoken=spoken or "",
                )
            except Exception:
                log.exception("cerebras opening line failed")

        loop.create_task(_opening())
        return {
            "sdp": pc.localDescription.sdp,
            "type": pc.localDescription.type,
            "session_id": session_id,
            "source": str(src),
        }

    def show_agent_line(self, text: str, *, label: str = "") -> None:
        """Register a spoken line. The picture reveals it as audio plays."""
        cleaned = " ".join((text or "").split())
        if not cleaned:
            return
        shown = (label or _spoken_caption_label()).strip() or "Agent"
        for sid, board in self._captions.items():
            set_agent = getattr(board, "set_agent", None)
            if not callable(set_agent):
                continue
            set_agent(cleaned, label=shown)
            speech = self._speech.get(sid)
            begin = getattr(speech, "begin_line", None)
            progress = getattr(speech, "line_progress", None)
            if callable(begin):
                begin()
            bind = getattr(board, "bind_progress", None)
            if callable(bind) and callable(progress):
                bind(progress)

    def speech(self, session_id: str) -> object | None:
        """The session's agent-speech board (None after hangup)."""
        return self._speech.get(session_id)

    def bind_turns(self, session_id: str, turns: object) -> None:
        self._turns[session_id] = turns

    def interrupt(self, session_id: str) -> dict:
        """Silence queued TTS without hanging up. Physical Stop."""
        if session_id not in self._pcs and session_id not in self._speech:
            raise KeyError(session_id)
        board = self._speech.get(session_id)
        speaking = bool(getattr(board, "speaking", lambda: False)()) if board is not None else False
        dropped = 0
        interrupt = getattr(board, "interrupt", None) if board is not None else None
        if callable(interrupt):
            dropped = int(interrupt() or 0)
        taker = self._turns.get(session_id)
        cancel = getattr(taker, "cancel_pending", None)
        if callable(cancel):
            cancel()
        log.info(
            "webrtc interrupt session=%s speaking=%s dropped=%s",
            session_id,
            speaking,
            dropped,
        )
        return {
            "ok": True,
            "speaking": speaking,
            "dropped_samples": dropped,
        }

    async def user_text(self, session_id: str, text: str) -> dict:
        """Typed Listen-tab line: barge-in, then the same turn path as STT."""
        if session_id not in self._pcs and session_id not in self._speech:
            raise KeyError(session_id)
        cleaned = (text or "").strip()
        if not cleaned:
            raise ValueError("empty text")
        self.interrupt(session_id)
        taker = self._turns.get(session_id)
        steer = ""
        if taker is not None:
            steer = str(getattr(taker, "pending_steer", "") or "")
            if hasattr(taker, "pending_steer"):
                taker.pending_steer = ""
        from hsengine.engine.webrtc_moshi import run_user_utterance

        speech = self._speech.get(session_id)
        loop = asyncio.get_running_loop()
        loop.create_task(
            run_user_utterance(
                cleaned,
                session_id=session_id,
                speech=speech,
                pending_steer=steer,
            )
        )
        log.info("webrtc user_text session=%s chars=%s", session_id, len(cleaned))
        return {"accepted": True}

    def narrative_checkin(self, *, at_minute: float | None = None) -> dict:
        """Where the running story is, given elapsed time since Connect."""
        from hsengine.engine.agenda_deck import narrative_at

        if not self._pcs:
            return {"ok": False, "error": "no live AgentRTC session"}
        sid = next(iter(self._pcs))
        started = self._started.get(sid) or time.monotonic()
        elapsed = (
            float(at_minute) * 60.0
            if at_minute is not None
            else time.monotonic() - started
        )
        material = self._material.get(sid) or {}
        if not material:
            aid = self._agenda.get(sid) or ""
            if aid:
                from hsengine.engine.agenda_deck import load_agenda_session

                material = load_agenda_session(aid) or {}
                if material:
                    self._material[sid] = material
        if not material:
            return {
                "ok": True,
                "elapsed_min": round(max(0.0, elapsed) / 60.0, 2),
                "note": "no agenda deck on this call — lead from the live conversation",
            }
        place = narrative_at(material, elapsed_s=elapsed)
        place["ok"] = True
        place["session_id"] = sid
        return place

    async def hangup(self, session_id: str) -> bool:
        if session_id not in self._pcs and session_id not in self._tracks:
            return False
        await self._drop(session_id)
        return True

    async def _drop(self, session_id: str) -> None:
        from hsengine.engine.sdg_session import end

        end(session_id)
        for task in self._tasks.pop(session_id, []):
            task.cancel()
        from hsengine.engine import webrtc_viz

        await webrtc_viz.close_session(session_id)
        self._speech.pop(session_id, None)
        self._captions.pop(session_id, None)
        self._turns.pop(session_id, None)
        from hsengine.engine.webrtc_activity import unbind as unbind_activity

        unbind_activity()
        self._agenda.pop(session_id, None)
        self._tz.pop(session_id, None)
        self._started.pop(session_id, None)
        self._material.pop(session_id, None)
        from hsengine.engine.webrtc_video_in import clear as clear_video

        clear_video(session_id)
        for track in self._tracks.pop(session_id, []):
            try:
                track.stop()  # type: ignore[union-attr]
            except Exception:
                log.debug("webrtc stop track %s", session_id, exc_info=True)
        pc = self._pcs.pop(session_id, None)
        if pc is None:
            return
        try:
            await pc.close()  # type: ignore[union-attr]
        except Exception:
            log.debug("webrtc close %s", session_id, exc_info=True)
        from hsengine.engine import session_history

        session_history.close_session(session_id)
        if not self._pcs:
            from hsengine.engine import interactive

            await interactive.leave_async()


async def _ice_complete(pc: object, timeout: float | None = None) -> None:
    limit = ICE_TIMEOUT_S if timeout is None else timeout
    if getattr(pc, "iceGatheringState", "") == "complete":
        return
    done = asyncio.Event()

    @pc.on("icegatheringstatechange")  # type: ignore[attr-defined]
    def _() -> None:
        if getattr(pc, "iceGatheringState", "") == "complete":
            done.set()

    try:
        await asyncio.wait_for(done.wait(), timeout=limit)
    except asyncio.TimeoutError:
        log.warning("webrtc ICE gathering timed out; sending partial SDP")


HUB = WebRtcHub()
