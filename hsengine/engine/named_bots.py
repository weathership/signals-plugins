"""Named Bots for AgentRTC: Ripley (spoken), Bishop (invent), Vasquez (viz).

Agent-mediated: an agent sits between workspace products and the human.
Named agents and sub-agents are that pattern, not a sideline. Bishop
invents; Ripley speaks; Vasquez glances one compositor JPEG at end of
sequence and drives HoloViews. Humans spectate.

A Bot is a Hermes profile under ``~/.hermes/profiles/<name>/`` with Bot-Mode
``ui_meta['hermes-bots']``. Created on first interactive enter if missing.
All three use Cerebras while the AgentRTC Activity is in force (session overlay).
"""
from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator

log = logging.getLogger("hsengine.engine.named_bots")

RIPLEY = "ripley"
BISHOP = "bishop"
VASQUEZ = "vasquez"
HICKS = "hicks"
FROST = "frost"

# Silent invent + tools. Ceiling only; short STEER/MONOLOGUE still stops at EOS.
# Ripley's spoken path stays on webrtc_moshi._ripley_spoken_max_tokens (TTS).
_BISHOP_MAX_TOKENS = 32768
_BISHOP_MIN_TOKENS = 4096

_BOTS_ROOT = Path(__file__).resolve().parent.parent / "bots"

_RIPLEY_META = {
    "display_name": "Ripley",
    "description": (
        "Spoken AgentRTC voice — dialog and thoughts-based contemplation. "
        "Not a kanban assignee."
    ),
    "ui_meta": {
        "hermes-bots": {
            "title": "Ripley",
            "shape": "blobatar::organic",
            "color": "#c45c26",
        }
    },
}
_BISHOP_META = {
    "display_name": "Bishop",
    "description": (
        "Live invent voice on the AgentRTC call. Not a kanban assignee. "
        "Suggests when several lanes are in flight. Up to two delegate_task children."
    ),
    "ui_meta": {
        "hermes-bots": {
            "title": "Bishop",
            "shape": "blobatar::boxy",
            "color": "#c8d4e0",
        }
    },
}
_VASQUEZ_META = {
    "display_name": "Vasquez",
    "description": (
        "Live HoloViews on the AgentRTC video. Not a kanban assignee. "
        "A figure takes the video over the kanban view. Never heard."
    ),
    "ui_meta": {
        "hermes-bots": {
            "title": "Vasquez",
            "shape": "blobatar::sharp",
            "color": "#6b8f3c",
        }
    },
}
_FROST_META = {
    "display_name": "Frost",
    "description": (
        "Camera reader on the AgentRTC call. Not heard. Not a kanban assignee. "
        "Writes a short note from the picture. Bishop may consider it. "
        "Ripley does not speak it."
    ),
    "ui_meta": {
        "hermes-bots": {
            "title": "Frost",
            "shape": "blobatar::boxy",
            "color": "#8aa0b4",
        }
    },
}
_HICKS_META = {
    "display_name": "Hicks",
    "description": (
        "Kanban orchestrator. Reads triage from the live call, decomposes, "
        "and moves work across the board until it is done or blocked. Not a voice. "
        "Leaf execution defaults to grok. Do not assign ripley, bishop, vasquez, or frost."
    ),
    "ui_meta": {
        "hermes-bots": {
            "title": "Hicks",
            "shape": "blobatar::hexagon",
            "color": "#b08968",
        }
    },
}

_STEER_LINE = re.compile(r"(?im)^\s*STEER:\s*(.*)$")
_MONO_LINE = re.compile(r"(?im)^\s*MONOLOGUE:\s*(.*)$")
_NONE = frozenset({"", "none", "n/a", "-"})


@dataclass(frozen=True)
class BishopOutcome:
    steer: str = ""
    monologue: str = ""


def template_soul(name: str) -> str:
    path = _BOTS_ROOT / name / "SOUL.md"
    return path.read_text(encoding="utf-8").strip()


def _profile_dir(name: str) -> Path:
    from hermes_cli.profiles import get_profile_dir

    return get_profile_dir(name)


def _merge_profile_yaml(profile_dir: Path, *, display_name: str, description: str, ui_meta: dict) -> None:
    from hermes_cli.profiles import write_profile_meta
    from utils import atomic_yaml_write

    write_profile_meta(
        profile_dir, description=description, description_auto=False, display_name=display_name
    )
    path = profile_dir / "profile.yaml"
    existing: dict[str, Any] = {}
    if path.is_file():
        try:
            import yaml

            loaded = yaml.safe_load(path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                existing = loaded
        except Exception:
            log.warning("could not parse %s", path, exc_info=True)
    current = existing.get("ui_meta") if isinstance(existing.get("ui_meta"), dict) else {}
    bots = current.get("hermes-bots") if isinstance(current.get("hermes-bots"), dict) else {}
    incoming = ui_meta.get("hermes-bots") if isinstance(ui_meta.get("hermes-bots"), dict) else {}
    current["hermes-bots"] = {**bots, **incoming}
    existing["ui_meta"] = current
    atomic_yaml_write(path, existing, sort_keys=False)


def _seed_hicks_config(profile_dir: Path) -> None:
    """Hicks runs as grok-4.6 on xai-oauth, same wire as the grok worker.

    A profile that is already on an xai-oauth grok model is left alone.
    """
    path = profile_dir / "config.yaml"
    existing: dict[str, Any] = {}
    if path.is_file():
        try:
            import yaml

            loaded = yaml.safe_load(path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                existing = loaded
        except Exception:
            log.debug("hicks config unreadable", exc_info=True)
            return
    model = existing.get("model") if isinstance(existing.get("model"), dict) else {}
    provider = str(model.get("provider") or "")
    default = str(model.get("default") or "")
    if not (provider == "xai-oauth" and default.startswith("grok-")):
        existing["model"] = {"default": "grok-4.6", "provider": "xai-oauth"}
    toolsets = existing.get("toolsets")
    if not isinstance(toolsets, list) or "hermes-cli" not in toolsets:
        existing["toolsets"] = ["hermes-cli"]
    from utils import atomic_yaml_write

    atomic_yaml_write(path, existing, sort_keys=False)


def _pin_hicks_orchestrator() -> None:
    """The gateway reads this from the active Hermes home, not the Hicks profile."""
    try:
        from hermes_constants import get_hermes_home

        from hsengine.engine.hicks import pin_orchestrator_file

        pin_orchestrator_file(get_hermes_home() / "config.yaml")
    except Exception:
        log.debug("hicks orchestrator pin skipped", exc_info=True)


def _seed_bishop_config(profile_dir: Path) -> None:
    path = profile_dir / "config.yaml"
    existing: dict[str, Any] = {}
    if path.is_file():
        try:
            import yaml

            loaded = yaml.safe_load(path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                existing = loaded
        except Exception:
            return
    delegation = existing.get("delegation") if isinstance(existing.get("delegation"), dict) else {}
    if delegation.get("max_concurrent_children") is not None:
        return
    existing["delegation"] = {
        **delegation,
        "max_concurrent_children": 2,
        "max_spawn_depth": 1,
    }
    from utils import atomic_yaml_write

    atomic_yaml_write(path, existing, sort_keys=False)


def _ensure_one(name: str, meta: dict[str, Any]) -> Path:
    from hermes_cli.profiles import create_profile, profile_exists

    if not profile_exists(name):
        create_profile(
            name=name,
            no_skills=True,
            no_alias=True,
            description=str(meta["description"]),
        )
        log.info("created named bot profile %s", name)
    dest = _profile_dir(name)
    soul = dest / "SOUL.md"
    template = template_soul(name)
    current = soul.read_text(encoding="utf-8").strip() if soul.is_file() else ""
    replace = not current
    if current:
        try:
            from hermes_cli.default_soul import (
                DEFAULT_SOUL_MD,
                _normalize_soul,
                is_legacy_template_soul,
            )

            replace = is_legacy_template_soul(current) or (
                _normalize_soul(current) == _normalize_soul(DEFAULT_SOUL_MD)
            )
        except Exception:
            replace = False
        if (
            not replace
            and "grok_consult" not in current
            and (
                "You may only call viz_show, viz_select, viz_hover, viz_input, and viz_clear."
                in current
                or "You may call recent_thoughts, kb_search, web_search, or fmp."
                in current
            )
        ):
            replace = True
        managed = (
            "the spoken voice on this AgentRTC call" in current
            or "You are Bishop, the silent session" in current
            or "the silent visual gunner" in current
            or "the visual narrative agent" in current
        )
        if not replace and managed and "kanban_create" in current and "kanban_create" not in template:
            replace = True
        if not replace and managed and "kind=kanban" in template and "kind=kanban" not in current:
            replace = True
        if (
            not replace
            and managed
            and "primary Grok" in template
            and "primary Grok" not in current
        ):
            replace = True
        if not replace and managed and "skill_manage" in template and "skill_manage" not in current:
            replace = True
        if not replace and managed and "cronjob_manage" in template and "cronjob_manage" not in current:
            replace = True
        if (
            not replace
            and managed
            and "silent Grok partner" in template
            and "silent Grok partner" not in current
        ):
            replace = True
        if not replace and managed and "assignee=grok" in template and "assignee=grok" not in current:
            replace = True
        if (
            not replace
            and managed
            and "Hicks orchestrates" in template
            and "Hicks orchestrates" not in current
        ):
            replace = True
        if (
            not replace
            and "You are Vasquez" in current
            and "air above it" in template
            and "air above it" not in current
        ):
            replace = True
        if (
            not replace
            and "You are Vasquez" in current
            and "time axis" in template
            and "time axis" not in current
        ):
            replace = True
        if (
            not replace
            and managed
            and "indexed to 100" in template
            and "indexed to 100" not in current
        ):
            replace = True
        if (
            not replace
            and managed
            and "names × dates of daily returns" in template
            and "names × dates of daily returns" not in current
        ):
            replace = True
        if (
            not replace
            and managed
            and "options kinds are refused" in template
            and "options kinds are refused" not in current
        ):
            replace = True
        if (
            not replace
            and managed
            and "visual narrative agent" in template
            and "visual narrative agent" not in current
        ):
            replace = True
        if (
            not replace
            and managed
            and "Kanban assignee is grok" in template
            and "Kanban assignee is grok" not in current
        ):
            replace = True
        if (
            not replace
            and managed
            and "frost_consult" in template
            and "frost_consult" not in current
        ):
            replace = True
    if replace:
        soul.write_text(template + "\n", encoding="utf-8")
    _merge_profile_yaml(
        dest,
        display_name=str(meta["display_name"]),
        description=str(meta["description"]),
        ui_meta=dict(meta["ui_meta"]),
    )
    if name == BISHOP:
        _seed_bishop_config(dest)
    if name == HICKS:
        _seed_hicks_config(dest)
        _pin_hicks_orchestrator()
    return dest


def ensure_bots() -> dict[str, str]:
    """Create Ripley and Bishop profiles if missing. Best-effort; never raises."""
    out: dict[str, str] = {}
    try:
        _ensure_one(RIPLEY, _RIPLEY_META)
        out[RIPLEY] = str(_profile_dir(RIPLEY))
        _ensure_one(BISHOP, _BISHOP_META)
        out[BISHOP] = str(_profile_dir(BISHOP))
        _ensure_one(VASQUEZ, _VASQUEZ_META)
        out[VASQUEZ] = str(_profile_dir(VASQUEZ))
        _ensure_one(HICKS, _HICKS_META)
        out[HICKS] = str(_profile_dir(HICKS))
        _ensure_one(FROST, _FROST_META)
        out[FROST] = str(_profile_dir(FROST))
    except Exception:
        log.warning("ensure AgentRTC named bots failed", exc_info=True)
    return out


def load_soul(name: str) -> str:
    try:
        path = _profile_dir(name) / "SOUL.md"
        if path.is_file():
            text = path.read_text(encoding="utf-8").strip()
            if text:
                return text
    except Exception:
        log.debug("load_soul %s failed", name, exc_info=True)
    try:
        return template_soul(name)
    except OSError:
        return ""


def ripley_spoken_system() -> str:
    from hsengine.engine.webrtc_moshi import SPOKEN_SYSTEM

    soul = load_soul(RIPLEY)
    if not soul:
        return SPOKEN_SYSTEM
    return soul + "\n\n" + SPOKEN_SYSTEM


def parse_bishop_reply(text: str) -> BishopOutcome:
    raw = (text or "").strip()
    if not raw:
        return BishopOutcome()
    raw = re.sub(r"(?i)(?<!\n)\s*\bMONOLOGUE:\s*", "\nMONOLOGUE: ", raw)
    raw = re.sub(r"(?i)(?<!\n)\s*\bSTEER:\s*", "\nSTEER: ", raw)
    if raw.startswith("{"):
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            data = None
        if isinstance(data, dict):
            return BishopOutcome(
                steer=_clean_field(data.get("steer")),
                monologue=_clean_field(data.get("monologue")),
            )
    steer_m = _STEER_LINE.search(raw)
    mono_m = _MONO_LINE.search(raw)
    if steer_m or mono_m:
        return BishopOutcome(
            steer=_clean_field(steer_m.group(1) if steer_m else ""),
            monologue=_clean_field(mono_m.group(1) if mono_m else ""),
        )
    from hsengine.engine.webrtc_silence import strip_steer

    return BishopOutcome(steer=strip_steer(raw))


def _clean_field(value: Any) -> str:
    from hsengine.engine.webrtc_silence import strip_steer

    text = strip_steer(str(value or ""))
    if text.lower() in _NONE:
        return ""
    return text


@contextmanager
def bishop_delegation_cap(n: int = 2) -> Iterator[None]:
    """Cap concurrent delegate_task children for the Bishop turn."""
    import agent.subagents.config as dtc

    orig = dtc._get_max_concurrent_children
    dtc._get_max_concurrent_children = lambda: max(1, int(n))
    try:
        yield
    finally:
        dtc._get_max_concurrent_children = orig


def bishop_max_tokens() -> int:
    """Generation ceiling for a silent Bishop invent turn."""
    try:
        from hsengine.config import load_config

        raw = load_config().get("hermes.engine.webrtc.interactive.bishop_max_tokens")
        n = int(raw)
        if n >= _BISHOP_MIN_TOKENS:
            return n
    except Exception:
        pass
    return _BISHOP_MAX_TOKENS


def bishop_prompt(
    *,
    move: str = "deepen",
    glance: str = "",
    last_steer: str = "",
    handoff: str = "",
    frost: str = "",
    camera: bool = False,
) -> tuple[str, str, int]:
    """system, user prompt, max_tokens for a silent Bishop turn."""
    system = load_soul(BISHOP)
    lines = [f"Move this turn: {move}."]
    last = " ".join((last_steer or "").split())
    if last:
        lines.append("Previous steer (do not repeat): " + last)
    glance_txt = " ".join((glance or "").split())
    if glance_txt:
        lines.append("Cognition glance:\n" + glance_txt)
    handoff_txt = (handoff or "").strip()
    if handoff_txt:
        lines.append("Handoff (opening sequence):\n" + handoff_txt)
    frost_txt = " ".join((frost or "").split())
    if frost_txt:
        lines.append(
            "Frost (camera note, not for her to read aloud):\n" + frost_txt
        )
    if camera or frost_txt:
        lines.append(
            "A camera is on. Consider Frost's note when it changes the "
            "invent. Do not put the picture into MONOLOGUE for Ripley to "
            "narrate. You may call frost_consult once if the picture may "
            "have changed."
        )
    if move == "next":
        lines.append(
            "They asked what's next, the agenda, or how things are. Invent "
            "Ripley's spoken reply from the handoff sequence. Collaborator, "
            "not scheduler. Not a briefing. Not a peer list or operating-posture "
            "readout. Prefer MONOLOGUE. Mark sequence pauses as [pause]. "
            "You may call agenda, sitrep, or recent_thoughts to inform the "
            "invent pass — Ripley will not read those payloads aloud."
        )
    elif move == "open":
        lines.append(
            "This is Connect — invent the first thing they will hear, not a pause. "
            "A greeting is allowed. Prefer MONOLOGUE Ripley can speak now in first "
            "person. STEER is optional color for that line. Do not use a formula "
            "(no casual-hello-plus-two-ideas-then-ask). Do not mention Bishop, "
            "pipelines, or how the notes arrived. Banned rumination frames: "
            "'I've been sitting with', 'turning something over', 'thread I'm "
            "returning to', 'keeps surfacing', 'good to be back'. "
            "Do not grok_consult on Connect. "
            "If the glance has an OWNER SESSION PROMPT, invent from that "
            "prompt — the owning agent wrote it for this Connect. It is not "
            "speaker notes and not recent_thoughts. "
            "If the glance has a CALENDAR SESSION and no owner prompt, they "
            "joined that meeting. That is required opening entropy. Do not "
            "call recent_thoughts. Do not lead with Latest thoughts. One hook "
            "from the session, then the floor. "
            "If the handoff includes a USER-PROVIDED zettel, that is their "
            "paste — not interior monologue, not federated-workspace thoughts, "
            "not Gaius, not recent_thoughts. It is required opening entropy. "
            "Start from one hook in what they wrote, as something they just "
            "put down, then the floor. Do not claim it as ours or as something "
            "Ripley has been sitting with. Do not skip it for a generic "
            "greeting-plus-thought. Do not rundown the whole note. Do not call "
            "recent_thoughts unless the user-zettel block is missing. Older "
            "notes stay quiet. If the workspace glance is stale or empty and "
            "there is no user zettel, have her say the workspace has gone "
            "quiet — do not invent today's news. If the glance has PERSISTENT "
            "FAILURES (Theta miss / not caught up), those are failures: say "
            "so plainly. Do not treat them as briefing. Historical weeks are "
            "daily Airflow increments that refine the week consolidation."
        )
    elif move == "thought":
        lines.append("Call conversation, then recent_thoughts.")
    elif move == "kb":
        lines.append("Call conversation, then kb_search once on something from the thread.")
    elif move == "world":
        if glance_txt:
            lines.append(
                "Call conversation. Use the glance if it sits next to the live "
                "thread; otherwise deepen. Do not web-search unless the glance is empty."
            )
        else:
            lines.append(
                "Call conversation, then web_search or fmp once for one adjacent spark."
            )
    elif move == "figure":
        lines.append(
            "Ripley is already in the conversation. You are not heard. "
            "The handoff names a figure kind and tickers. Call viz_show "
            "with that kind and data JSON {\"tickers\": [...]} so Vasquez's "
            "page is the video. You may call fmp first if a close is missing. "
            "Do not draw a filing heatmap for a price question. "
            "Do not invent a cash bridge, ROIC path, consensus history, or "
            "reverse DCF from a ticker. If the handoff says workflow, do not "
            "viz_show; Hicks has the card for Airflow and Metaflow. "
            "Options kinds are refused. STEER one short sentence she can use "
            "later. Leave MONOLOGUE empty."
        )
    elif move == "board":
        lines.append(
            "Several lanes are already on the board and will keep moving "
            "without this turn. Invent one suggestion that helps the foreground "
            "conversation, or a design note about how one lane should end. "
            "Do not recap the board. Do not ask her to stop the topic. "
            "You may call recent_thoughts, web_search, or kb_search once if a "
            "fact is missing. Do not call hermes. Do not viz_show kind=kanban "
            "over a live figure. Hicks orchestrates; you suggest."
        )
    else:
        lines.append(
            "Call conversation. Deepen the last live thread. Do not web-search. "
            "If a figure would help (ontology chord, Aegir aperture, a plot), "
            "call viz_show. For multi-track work, skills, or cron automations, "
            "call hermes (Hicks orchestrates; kanban assignee=grok, never voice "
            "personas) then viz_show kind=kanban only if no HoloViews figure is "
            "on the video. A figure takes precedence; the dashboard board still "
            "shows the lanes. If the live thread is circling the same complex "
            "idea, grok_consult once then STEER/MONOLOGUE from that."
        )
    lines.append("Then output STEER and MONOLOGUE as specified in your persona.")
    return system, "\n".join(lines), bishop_max_tokens()


def bishop_run(
    *,
    session_id: str,
    idle_s: float = 0.0,
    last_steer: str = "",
    move: str = "deepen",
    glance: str = "",
    handoff: str = "",
    utterance: str = "",
) -> BishopOutcome:
    """Silent Cerebras turn as Bishop. Never speaks."""
    from hsengine.engine import interactive

    try:
        from hsengine.engine.webrtc_activity import pulse

        pulse("bishop")
    except Exception:
        pass
    del idle_s  # reserved: phase still chosen by the silence director
    frost_txt = ""
    camera = False
    try:
        from hsengine.engine.frost import note_for
        from hsengine.engine.webrtc_video_in import frames_for_turn

        camera = bool(frames_for_turn(session_id))
        if camera:
            frost_txt = note_for(session_id)
    except Exception:
        log.debug("frost note skipped", exc_info=True)
    system, prompt, max_tokens = bishop_prompt(
        move=move,
        glance=glance,
        last_steer=last_steer,
        handoff=handoff,
        frost=frost_txt,
        camera=camera,
    )
    with bishop_delegation_cap(2):
        result = interactive.complete_cerebras(
            prompt=prompt,
            system_prompt=system,
            max_tokens=max_tokens,
            temperature=0.7,
            reasoning_effort="none",
            tools=True,
            speak=False,
            session_id=session_id,
            recall_query=(utterance.strip() if utterance.strip() else ""),
        )
    outcome = parse_bishop_reply(getattr(result, "text", "") or "")
    if move != "open":
        return outcome
    from hsengine.engine.opening_tropes import opening_tropes, tropes_retry_line

    hits = opening_tropes(outcome.monologue)
    if not hits:
        return outcome
    retry_prompt = prompt + "\n\n" + tropes_retry_line(hits)
    with bishop_delegation_cap(2):
        retry = interactive.complete_cerebras(
            prompt=retry_prompt,
            system_prompt=system,
            max_tokens=max_tokens,
            temperature=0.7,
            reasoning_effort="none",
            tools=False,
            speak=False,
            session_id=session_id,
            recall_query="",
        )
    retried = parse_bishop_reply(getattr(retry, "text", "") or "")
    if retried.monologue and not opening_tropes(retried.monologue):
        return retried
    if retried.monologue:
        return retried
    return outcome


def speak_connect_greeting(*, session_id: str, facts: str) -> str:
    """Fast, tools-off greeting from facts already on hand. Not a canned line."""
    from hsengine.engine import interactive
    from hsengine.engine.opening import greeting_prompts

    system, user = greeting_prompts(facts)
    result = interactive.complete_cerebras(
        prompt=user,
        system_prompt=system,
        max_tokens=120,
        temperature=0.85,
        reasoning_effort="none",
        tools=False,
        speak=True,
        session_id=session_id,
    )
    return (getattr(result, "text", "") or "").strip()


def ripley_opening_prompts(outcome: BishopOutcome) -> tuple[str, str]:
    """Execute pass: Ripley speaks Bishop's invented opening. No canned stand-in."""
    from hsengine.engine.webrtc_silence import apply_steer_system

    system = apply_steer_system(ripley_spoken_system(), outcome.steer)
    if outcome.monologue:
        from hsengine.engine.opening_tropes import tropes_execute_rail

        user = (
            "The call just connected. Speak this as the first thing they hear, "
            "in your voice — not a briefing, not a formula. "
            + tropes_execute_rail()
            + " If the text contains [pause], that beat is handled for you; "
            "do not say the word pause:\n"
            + outcome.monologue
        )
    elif outcome.steer:
        user = (
            "The call just connected. Speak first. Natural, specific, unhurried. "
            "Do not use a two-ideas-then-ask formula. Do not name Bishop."
        )
    else:
        raise RuntimeError("bishop opening returned empty; no fallback")
    return system, user


async def ripley_speak_outcome(
    outcome: BishopOutcome,
    *,
    session_id: str,
    speech: Any | None = None,
) -> str:
    """Execute pass: Ripley speaks Bishop's invent, honoring [pause] beats."""
    import asyncio

    from hsengine.engine import interactive
    from hsengine.engine.opening import split_spoken_beats
    from hsengine.engine.webrtc_moshi import _ripley_spoken_max_tokens

    ceiling = _ripley_spoken_max_tokens()
    beats = split_spoken_beats(outcome.monologue) if outcome.monologue else [""]
    spoken: list[str] = []
    for i, beat in enumerate(beats):
        if i:
            await asyncio.sleep(0.55)
            for _ in range(36):
                speaking = getattr(speech, "speaking", None)
                if not callable(speaking) or not speaking():
                    break
                await asyncio.sleep(0.12)
            await asyncio.sleep(0.4)
        chunk = BishopOutcome(
            steer=outcome.steer if i == 0 else "",
            monologue=beat,
        )
        speak_s, speak_u = ripley_opening_prompts(chunk)
        result = await asyncio.to_thread(
            interactive.complete_cerebras,
            prompt=speak_u,
            system_prompt=speak_s,
            max_tokens=ceiling,
            temperature=0.55,
            reasoning_effort="none",
            tools=False,
            speak=True,
            session_id=session_id,
        )
        if getattr(result, "text", ""):
            spoken.append(result.text)
    return " ".join(spoken).strip()


_VASQUEZ_LOCK = threading.Lock()
_VASQUEZ_LAST = 0.0
_VASQUEZ_GAP_S = 2.0
_VASQUEZ_RUNNING = False


def viz_tool_defs() -> list[dict[str, Any]]:
    from hsengine.engine.ops import CEREBRAS_TOOLS

    names = {
        "fmp",
        "viz_show",
        "viz_select",
        "viz_input",
        "viz_clear",
        "viz_hover",
        "grok_consult",
    }
    return [t for t in CEREBRAS_TOOLS if t.get("function", {}).get("name") in names]


def reference_jpeg() -> bytes | None:
    """End-of-sequence compositor frame for instruct (not the spectator video)."""
    import io

    img = None
    try:
        from hsengine.engine.webrtc_viz import _cameras
        from hsengine.engine.webrtc_viz import _session_id as live_sid

        cam = _cameras.get(live_sid())
        if cam is not None:
            img = getattr(cam, "latest_image", None)
    except Exception:
        img = None
    if img is None:
        try:
            from hsengine.engine.webrtc_program import PROGRAM

            img = PROGRAM._image
            if not PROGRAM.active():
                return None
        except Exception:
            return None
    if img is None:
        return None
    try:
        buf = io.BytesIO()
        img.convert("RGB").save(buf, format="JPEG", quality=65)
        return buf.getvalue()
    except Exception:
        log.debug("vasquez jpeg encode failed", exc_info=True)
        return None


def vasquez_run(
    *,
    session_id: str,
    reason: str = "",
    narrative: str = "",
    spoken: str = "",
) -> str:
    """Silent visual narrative, in parallel with Ripley. Never speaks.

    A reference frame is optional. She opens the page when nothing is up
    and advances it when one is. She does not wait for Ripley to finish.
    """
    global _VASQUEZ_LAST, _VASQUEZ_RUNNING
    jpeg = reference_jpeg()
    now = time.monotonic()
    with _VASQUEZ_LOCK:
        if _VASQUEZ_RUNNING or now - _VASQUEZ_LAST < _VASQUEZ_GAP_S:
            return ""
        _VASQUEZ_RUNNING = True
        _VASQUEZ_LAST = now
    try:
        from hsengine.engine.webrtc_activity import pulse

        pulse("vasquez")
    except Exception:
        pass
    system = load_soul(VASQUEZ)
    lines = [
        f"Reason: {reason or 'parallel'}.",
        "You are running beside Ripley. She is speaking. You are not heard.",
        "If nothing is on the video, open the figure this beat needs: "
        "fmp when you need bars, then viz_show. Tickers in the data JSON "
        "are enough for a price figure.",
        "If a reference frame is attached and it already matches, ACTION: NONE.",
        "One picture for this beat. Then hover the name they just used.",
        "The frame is 1280×720. Leave air above the figure. A price path "
        "is a time axis — ticks spaced across the window, not one label "
        "per session. Names and buckets have to fit the width.",
        "Do not invent a cash bridge, ROIC path, consensus history, or "
        "reverse DCF from a ticker. Options kinds are refused.",
        "If the live thread is circling the same complex idea, grok_consult "
        "once then viz; otherwise do not consult.",
    ]
    nar = " ".join((narrative or "").split())
    sp = " ".join((spoken or "").split())
    if nar:
        lines.append("Narrative / user: " + nar[:800])
    if sp:
        lines.append("Ripley just said: " + sp[:800])
    from hsengine.engine import interactive

    kwargs: dict[str, Any] = {}
    if jpeg:
        kwargs["images"] = [jpeg]
        lines.insert(2, "A reference frame of the live page is attached.")
    try:
        result = interactive.complete_cerebras(
            prompt="\n".join(lines),
            system_prompt=system,
            max_tokens=500,
            temperature=0.3,
            reasoning_effort="none",
            tools=True,
            tool_defs=viz_tool_defs(),
            speak=False,
            session_id=session_id,
            recall_query="",
            **kwargs,
        )
    finally:
        with _VASQUEZ_LOCK:
            _VASQUEZ_RUNNING = False
    text = (getattr(result, "text", "") or "").strip()
    if text:
        log.info("vasquez glance session=%s reason=%s %r", session_id, reason, text[:160])
    return text


def schedule_vasquez_glance(
    *,
    session_id: str,
    reason: str = "",
    narrative: str = "",
    spoken: str = "",
) -> None:
    """Fire-and-forget beside the spoken turn. No poll loop.

    She starts even when the video is still the clip. A long valuation
    stays a Hicks card; she does not invent that figure.

    Not on Connect. Opening Chromium in the first minute has been
    followed by the ICE consent check expiring and the call dropping.
    """
    if reason == "opening":
        return

    def _run() -> None:
        if reason in ("user-turn", "bishop-execute"):
            try:
                from hsengine.engine.market_session import file_workflow_if_needed

                file_workflow_if_needed(session_id, narrative, spoken)
            except Exception:
                log.exception("market briefing card failed")
            try:
                from hsengine.engine.source_drop import file_source_drops

                file_source_drops(session_id, narrative)
            except Exception:
                log.exception("source drop failed")
        try:
            vasquez_run(
                session_id=session_id,
                reason=reason,
                narrative=narrative,
                spoken=spoken,
            )
        except Exception:
            log.exception("vasquez narrative failed")

    threading.Thread(target=_run, daemon=True, name="vasquez-glance").start()
