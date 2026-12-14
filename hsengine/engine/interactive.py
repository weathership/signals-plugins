"""WebRTC interactive posture: agent-rtc + Cerebras dialog.

Enter on the first RTC session, leave on the last hangup. No silent
fallback to local Qwen for the spoken turn.

The posture is DECLARED to the federation as a coordination Activity
(kind ``interactive_session``) through this engine → Signals → Airflow.
Claims on that Activity ARE the YuniKorn configuration; Signals applies
them. This process never talks to Kubernetes. Dialog is Cerebras
(token-metered); moshi takes the agent-rtc GPU; CPU search sits on
compute. While the call runs, the heavy queue yields thinking and
Gaius deploys Inkling there. A session that cannot be
declared is denied. Leaving releases the activity.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import threading
import httpx

from hsengine.engine import coordination
from hsengine.engine.federation import CompleteResult
from hsengine.engine.yk_sentinel import QUEUE as AGENT_RTC_QUEUE, moshi_serving

log = logging.getLogger("hsengine.engine.interactive")

_mu = threading.Lock()
_refcount = 0
_active = False
_lease: coordination.ActivityLease | None = None


def is_active() -> bool:
    with _mu:
        return _active


def current_activity() -> dict | None:
    with _mu:
        return dict(_lease.activity) if _lease is not None else None


def _cfg(path: str, default: str) -> str:
    try:
        from hsengine.config import get_str

        value = get_str(path)
        return value if value else default
    except Exception:
        return default


def _cerebras_key() -> str:
    """Cerebras key from HOCON (${?CEREBRAS_API_KEY}) then the process env.

    Secrets enter through secretspec dotenv (gitignored ``.env``), sourced by
    ``hermes-engine.sh`` the same way the dashboard wrapper loads auth.
    """
    key = _cfg("hermes.engine.webrtc.interactive.cerebras_key", "").strip()
    if not key:
        key = (os.environ.get("CEREBRAS_API_KEY") or "").strip()
    if not key:
        raise RuntimeError(
            "DENY: CEREBRAS_API_KEY required to enter agent-rtc interactive posture "
            "(secretspec set --provider dotenv CEREBRAS_API_KEY)"
        )
    return key


def _control_url() -> str:
    return _cfg("hermes.engine.webrtc.interactive.control", "http://127.0.0.1:5081")


_TOOL_ROUNDS = 4
_RECALL_CLIP = 1600


def _spoken_context(
    *,
    prompt: str,
    system_prompt: str,
    session_id: str,
    history: list[dict] | None,
    recall_query: str | None = None,
) -> tuple[str, list[dict]]:
    """System text plus prior user/assistant turns for a spoken Cerebras call.

    ``history`` wins when the caller already assembled turns. Otherwise the
    AgentRTC SessionDB window is loaded. Overflow is a recall note, not silence.
    """
    from hsengine.engine import session_history

    parts = [system_prompt.strip()] if system_prompt and system_prompt.strip() else []
    prior: list[dict] = []
    meta: dict = {}
    if history is not None:
        prior = [
            {"role": str(m.get("role") or ""), "content": str(m.get("content") or "")}
            for m in history
            if isinstance(m, dict) and m.get("role") in ("user", "assistant") and str(m.get("content") or "").strip()
        ]
    elif session_id:
        prior, meta = session_history.prompt_history(session_id, current_user=prompt)
    if prior and prior[-1]["role"] == "user":
        prior = prior[:-1]
    if session_id and int(meta.get("older_count") or 0) > 0:
        parts.append(
            "Earlier turns on this Hermes session are stored "
            f"(older_count={meta['older_count']}, session_id={meta.get('hermes_session_id') or session_history.hermes_session_id(session_id)}). "
            "Call session_search to recall them. Do not invent earlier turns."
        )
    if session_id:
        q = prompt.strip() if recall_query is None else recall_query.strip()
        recalled = session_history.recalled_memory(session_id, q)
        if recalled:
            parts.append(
                "Recalled Hermes memory (do not read aloud unless they ask):\n"
                + recalled[:_RECALL_CLIP]
            )
    return "\n\n".join(parts), prior


# Qwen sometimes writes the call into content instead of tool_calls.
# Kyutai would speak the tags. Run them, and never say them.
_TOOL_BLOCK = re.compile(r"<tool_call\b[^>]*>([\s\S]*?)</tool_call>", re.IGNORECASE)
_TOOL_UNCLOSED = re.compile(r"<tool_call\b[^>]*>([\s\S]*)\Z", re.IGNORECASE)
_TOOL_TAG = re.compile(
    r"</?(?:tool_call|function|parameter)\b[^>]*>|<\|/?tool_call\|?>",
    re.IGNORECASE,
)
_FN_BLOCK = re.compile(
    r"<function=([^>]+)>([\s\S]*?)</function>",
    re.IGNORECASE,
)
_PARAM_TAG = re.compile(
    r"<parameter=([^>]+)>([\s\S]*?)</parameter>",
    re.IGNORECASE,
)


def _tool_name(raw: str) -> str:
    return re.sub(r"\s+", "_", (raw or "").strip())


def _param_value(raw: str):
    text = (raw or "").strip()
    if not text:
        return ""
    if text[0] in "{[":
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            return text
    if re.fullmatch(r"-?\d+", text):
        return int(text)
    if re.fullmatch(r"-?\d+\.\d+", text):
        return float(text)
    if text.lower() in ("true", "false"):
        return text.lower() == "true"
    return text


def _calls_from_json(body: str) -> list[tuple[str, dict]]:
    try:
        data = json.loads(body)
    except json.JSONDecodeError:
        return []
    if isinstance(data, dict):
        data = [data]
    if not isinstance(data, list):
        return []
    out: list[tuple[str, dict]] = []
    for item in data:
        if not isinstance(item, dict):
            continue
        name = _tool_name(str(item.get("name") or ""))
        args = item.get("arguments", item.get("parameters", {}))
        if isinstance(args, str):
            try:
                args = json.loads(args) if args else {}
            except json.JSONDecodeError:
                args = {}
        if name and isinstance(args, dict):
            out.append((name, args))
    return out


def _calls_in_body(body: str) -> list[tuple[str, dict]]:
    text = (body or "").strip()
    if not text:
        return []
    if text[0] in "{[":
        parsed = _calls_from_json(text)
        if parsed:
            return parsed
    out: list[tuple[str, dict]] = []
    for name, inner in _FN_BLOCK.findall(text):
        args = {
            _tool_name(key): _param_value(val)
            for key, val in _PARAM_TAG.findall(inner)
        }
        name = _tool_name(name)
        if name:
            out.append((name, args))
    return out


def _tool_blocks(content: str) -> list[str]:
    found = _TOOL_BLOCK.findall(content or "")
    if found:
        return found
    match = _TOOL_UNCLOSED.search(content or "")
    if match is None:
        return []
    inner = match.group(1)
    if "<function=" in inner.lower() or inner.strip()[:1] in "{[":
        return [inner]
    return []


def _textual_tool_calls(content: str) -> list[dict]:
    calls: list[dict] = []
    for body in _tool_blocks(content):
        for name, args in _calls_in_body(body):
            calls.append(
                {
                    "id": f"call_text_{len(calls)}",
                    "type": "function",
                    "function": {"name": name, "arguments": json.dumps(args)},
                }
            )
    return calls


def strip_tool_markup(text: str) -> str:
    """Drop Qwen tool-call tags so a voice turn cannot read them."""
    raw = text or ""
    cleaned = _TOOL_BLOCK.sub(" ", raw)
    cleaned = _TOOL_UNCLOSED.sub(" ", cleaned)
    cleaned = _TOOL_TAG.sub(" ", cleaned)
    return " ".join(cleaned.split())


def _tool_calls_from(msg: dict) -> list[dict]:
    calls = msg.get("tool_calls")
    if isinstance(calls, list) and calls:
        return [c for c in calls if isinstance(c, dict)]
    fn = msg.get("function_call")
    if isinstance(fn, dict) and fn.get("name"):
        return [{"id": "call_0", "type": "function", "function": fn}]
    content = msg.get("content")
    if isinstance(content, str) and "<tool_call" in content.lower():
        return _textual_tool_calls(content)
    return []


def _assistant_with_calls(msg: dict, calls: list[dict]) -> dict:
    """Structured calls stay as the API sent them. Textual calls become tool_calls."""
    structured = msg.get("tool_calls")
    if isinstance(structured, list) and structured:
        return msg
    prose = strip_tool_markup(str(msg.get("content") or ""))
    return {
        "role": "assistant",
        "content": prose or None,
        "tool_calls": calls,
    }


def _run_tool_calls(calls: list[dict]) -> list[dict]:
    from hsengine.engine import ops

    out: list[dict] = []
    for tc in calls:
        fn = tc.get("function") if isinstance(tc.get("function"), dict) else {}
        name = str(fn.get("name") or "")
        raw = fn.get("arguments") or "{}"
        if isinstance(raw, dict):
            args = raw
        else:
            try:
                args = json.loads(raw) if raw else {}
            except json.JSONDecodeError:
                args = {}
        if not isinstance(args, dict):
            args = {}
        log.info("cerebras tool %s", name)
        out.append(
            {
                "role": "tool",
                "tool_call_id": str(tc.get("id") or name or "call"),
                "content": ops.dispatch(name, args),
            }
        )
    return out


def _user_content(prompt: str, images: list[bytes] | None) -> str | list[dict]:
    """Cerebras qwen-3.8-27b: images only on user messages, JPEG/PNG data URIs."""
    if not images:
        return prompt
    import base64

    parts: list[dict] = [{"type": "text", "text": prompt}]
    for blob in images[:10]:
        if not blob:
            continue
        b64 = base64.b64encode(blob).decode("ascii")
        parts.append(
            {
                "type": "image_url",
                "image_url": {"url": f"data:image/jpeg;base64,{b64}"},
            }
        )
    return parts if len(parts) > 1 else prompt


def complete_cerebras(
    *,
    prompt: str,
    system_prompt: str = "",
    max_tokens: int = 4096,
    temperature: float = 0.7,
    reasoning_effort: str | None = None,
    tools: bool = True,
    speak: bool = True,
    session_id: str = "",
    history: list[dict] | None = None,
    recall_query: str | None = None,
    images: list[bytes] | None = None,
    tool_defs: list | None = None,
) -> CompleteResult:
    key = _cerebras_key()
    model = _cfg("hermes.engine.webrtc.interactive.cerebras_model", "qwen-3.8-27b")
    base = _cfg("hermes.engine.webrtc.interactive.cerebras_url", "https://api.cerebras.ai/v1").rstrip("/")
    effort = reasoning_effort or _cfg("hermes.engine.webrtc.interactive.reasoning_effort", "low")
    epoch = _speech_epoch(session_id) if speak else None
    sys_text, prior = _spoken_context(
        prompt=prompt,
        system_prompt=system_prompt,
        session_id=session_id,
        history=history,
        recall_query=recall_query,
    )
    messages: list[dict] = []
    if sys_text:
        messages.append({"role": "system", "content": sys_text})
    messages.extend(prior)
    messages.append({"role": "user", "content": _user_content(prompt, images)})
    headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}
    prompt_tokens = 0
    completion_tokens = 0
    text = ""
    finish = "stop"
    reasoning = ""
    data: dict = {}
    used_tools = False
    tool_names: list[str] = []
    heard = False
    who = "ripley"
    if tool_defs is not None and not speak:
        who = "vasquez"
    elif not speak:
        who = "bishop"
    from hsengine.engine.frost import bind_session, reset_session

    _frost_tok = bind_session(session_id)
    try:
        from hsengine.engine.webrtc_activity import begin, end, heartbeat, pulse
    except Exception:
        begin = end = heartbeat = pulse = lambda *_a, **_k: None  # type: ignore[misc,assignment]
    begin(who, "thinking")
    try:
        with httpx.Client(timeout=120.0) as client:
            for _round in range(_TOOL_ROUNDS if tools else 1):
                heartbeat(who)
                body: dict = {
                    "model": model,
                    "messages": messages,
                    "max_tokens": max_tokens,
                    "temperature": temperature,
                    "reasoning_effort": effort,
                }
                if tools:
                    from hsengine.engine.ops import CEREBRAS_TOOLS

                    body["tools"] = tool_defs if tool_defs is not None else CEREBRAS_TOOLS
                    body["tool_choice"] = "auto"
                r = client.post(f"{base}/chat/completions", headers=headers, json=body)
                r.raise_for_status()
                data = r.json()
                choice = (data.get("choices") or [{}])[0]
                msg = choice.get("message") or {}
                usage = data.get("usage") or {}
                prompt_tokens += int(usage.get("prompt_tokens") or 0)
                completion_tokens += int(usage.get("completion_tokens") or 0)
                finish = choice.get("finish_reason") or "stop"
                reasoning = (msg.get("reasoning") or reasoning or "").strip()
                calls = _tool_calls_from(msg) if tools else []
                if calls:
                    used_tools = True
                    if speak and not heard and isinstance(prompt, str) and prompt.strip():
                        heard = True
                        threading.Thread(
                            target=_heard_aside,
                            args=(prompt.strip(), session_id, epoch),
                            daemon=True,
                            name="heard-aside",
                        ).start()
                    pulse(who)
                    for c in calls:
                        name = ""
                        if isinstance(c, dict):
                            name = str((c.get("function") or {}).get("name") or "")
                        if name:
                            tool_names.append(name)
                            pulse(name)
                    messages.append(_assistant_with_calls(msg, calls))
                    messages.extend(_run_tool_calls(calls))
                    continue
                text = strip_tool_markup(str(msg.get("content") or ""))
                break
            # Four tool rounds and no sentence is silence, not an answer.
            if speak and used_tools and not text:
                heartbeat(who)
                body = {
                    "model": model,
                    "messages": messages
                    + [
                        {
                            "role": "user",
                            "content": (
                                "Say what those lookups found, in one or two "
                                "spoken sentences. No more tools."
                            ),
                        }
                    ],
                    "max_tokens": max_tokens,
                    "temperature": temperature,
                    "reasoning_effort": effort,
                }
                r = client.post(f"{base}/chat/completions", headers=headers, json=body)
                r.raise_for_status()
                data = r.json()
                choice = (data.get("choices") or [{}])[0]
                msg = choice.get("message") or {}
                usage = data.get("usage") or {}
                prompt_tokens += int(usage.get("prompt_tokens") or 0)
                completion_tokens += int(usage.get("completion_tokens") or 0)
                finish = choice.get("finish_reason") or "stop"
                text = strip_tool_markup(str(msg.get("content") or ""))
                log.info("cerebras spoke after tools chars=%s", len(text))
            from hsengine.engine.heard import repeats_previous_turn

            previous = ""
            for older in reversed(prior):
                if older.get("role") == "assistant":
                    previous = str(older.get("content") or "")
                    break
            if speak and text and repeats_previous_turn(previous, text):
                log.info(
                    "cerebras repeated the previous turn chars=%s; asking again",
                    len(text),
                )
                heartbeat(who)
                body = {
                    "model": model,
                    "messages": messages
                    + [
                        {"role": "assistant", "content": text},
                        {
                            "role": "user",
                            "content": (
                                "That repeats what you already said aloud. "
                                "Do not say it again. Answer the newest thing "
                                "they said, in one or two sentences. No tools."
                            ),
                        },
                    ],
                    "max_tokens": max_tokens,
                    "temperature": temperature,
                    "reasoning_effort": effort,
                }
                r = client.post(f"{base}/chat/completions", headers=headers, json=body)
                r.raise_for_status()
                data = r.json()
                choice = (data.get("choices") or [{}])[0]
                msg = choice.get("message") or {}
                usage = data.get("usage") or {}
                prompt_tokens += int(usage.get("prompt_tokens") or 0)
                completion_tokens += int(usage.get("completion_tokens") or 0)
                finish = choice.get("finish_reason") or "stop"
                text = strip_tool_markup(str(msg.get("content") or ""))
                if repeats_previous_turn(previous, text):
                    log.info("cerebras repeat persisted; not speaking it")
                    text = ""
    except Exception:
        end(who)
        reset_session(_frost_tok)
        raise
    result = CompleteResult(
        text=text,
        model=data.get("model") or model,
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        latency_ms=0.0,
        reasoning_content=reasoning,
        finish_reason=finish,
        peer="cerebras",
        capability="thinking",
        tool_names=tuple(tool_names),
    )
    spoken = spoken_text(text) if speak else ""
    if spoken:
        threading.Thread(
            target=_speak_cerebras,
            args=(spoken,),
            kwargs={"epoch": epoch},
            daemon=True,
            name="cerebras-tts",
        ).start()
    else:
        end(who)
    reset_session(_frost_tok)
    return result


def _aside_completion(system: str, user: str) -> str:
    key = _cerebras_key()
    model = _cfg("hermes.engine.webrtc.interactive.cerebras_model", "qwen-3.8-27b")
    base = _cfg("hermes.engine.webrtc.interactive.cerebras_url", "https://api.cerebras.ai/v1").rstrip("/")
    body = {
        "model": model,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
        "max_tokens": 40,
        "temperature": 0.9,
        "reasoning_effort": "none",
    }
    headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}
    with httpx.Client(timeout=15.0) as client:
        r = client.post(f"{base}/chat/completions", headers=headers, json=body)
        r.raise_for_status()
        data = r.json()
    msg = ((data.get("choices") or [{}])[0].get("message") or {})
    return (msg.get("content") or "").strip()


def _heard_aside(utterance: str, session_id: str, epoch: int | None) -> None:
    """One fresh sentence while tools run. Discard a stock ack and try once more."""
    from hsengine.engine.heard import heard_prompts, line_is_fresh

    del session_id  # the line is spoken on the live boards, not stored as a turn
    try:
        system, user = heard_prompts(utterance)
        text = _aside_completion(system, user)
        if text and not line_is_fresh(utterance, text):
            log.info("heard aside rejected %r", text[:80])
            system, user = heard_prompts(utterance, rejected=text)
            text = _aside_completion(system, user)
        if not text or not line_is_fresh(utterance, text):
            log.info("heard aside dropped %r", (text or "")[:80])
            return
        # The lookup is still in flight. Do not drop the Ripley chip when
        # this sentence finishes.
        _speak_cerebras(spoken_text(text), epoch=epoch, release=False)
    except Exception:
        log.exception("heard aside failed")


def spoken_text(text: str) -> str:
    """Plain words for Kyutai TTS — no markdown, URLs, or silent STEER notes."""
    import re

    raw = strip_tool_markup(text or "")
    if not raw:
        return ""
    if re.search(r"(?i)\bSTEER\s*:", raw) or re.search(r"(?i)\bMONOLOGUE\s*:", raw):
        from hsengine.engine.named_bots import parse_bishop_reply

        raw = parse_bishop_reply(raw).monologue
        if not raw:
            return ""
    t = " ".join(raw.split())
    t = re.sub(r"```[\s\S]*?```", " ", t)
    t = re.sub(r"`+", "", t)
    t = re.sub(r"https?://\S+", "", t)
    t = re.sub(r"[#*_\[\]]+", " ", t)
    return " ".join(t.split())


def _speech_epoch(session_id: str) -> int | None:
    if not session_id:
        return None
    try:
        from hsengine.engine.webrtc_session import HUB

        board = HUB.speech(session_id)
    except Exception:
        return None
    if board is None:
        return None
    return int(getattr(board, "epoch", 0) or 0)


_TTS_GATE = threading.Lock()


def _speak_cerebras(text: str, epoch: int | None = None, *, release: bool = True) -> None:
    # On the picture even when incoming audio is silenced locally.
    try:
        from hsengine.engine.webrtc_session import HUB

        HUB.show_agent_line(text)
    except Exception:
        log.debug("agent caption failed", exc_info=True)
    # The heard-you line may still be in the speaker. Wait for it.
    # Dropping the answer is the silence after a lookup.
    if not _TTS_GATE.acquire(timeout=12):
        log.info("tts skipped, still speaking")
        return
    try:
        from hsengine.engine.webrtc_activity import begin, end

        if release:
            begin("ripley", "speaking")
    except Exception:
        end = lambda *_a, **_k: None  # type: ignore[misc,assignment]
        release = False
    try:
        from hsengine.engine.webrtc_tts import speak_on_session_boards

        log.info("speaking %r", text[:200])
        speak_on_session_boards(text, source="cerebras", epoch=epoch)
    except Exception:
        log.exception("Kyutai TTS failed for Cerebras text")
    finally:
        if release:
            end("ripley")
        _TTS_GATE.release()


# Supervisor activate() waits 300s for :5080. A shorter client timeout
# aborts, then POST /interactive/off kills the worker that just came up.
_MOSHI_ACTIVATE_TIMEOUT_S = 330.0


def _moshi_on() -> None:
    url = _control_url().rstrip("/")
    with httpx.Client(timeout=_MOSHI_ACTIVATE_TIMEOUT_S) as client:
        r = client.post(f"{url}/interactive/on")
        if r.status_code >= 400:
            detail = r.text
            raise RuntimeError(f"moshi supervisor {r.status_code}: {detail}")
        body = r.json()
    if not body.get("ok"):
        raise RuntimeError(body.get("error") or "moshi supervisor refused activate")
    if not moshi_serving():
        raise RuntimeError("moshi-server not listening after activate")


def _moshi_off() -> None:
    url = _control_url().rstrip("/")
    try:
        with httpx.Client(timeout=30.0) as client:
            client.post(f"{url}/interactive/off")
    except Exception:
        log.warning("moshi supervisor deactivate failed", exc_info=True)


def _require_declared_workload(activity: dict) -> None:
    """Signals must echo the agent-rtc GPU claim and leave the Activity in force.

    Those claims are the YuniKorn configuration; Signals applies them.
    Cerebras dialog and CPU search are gpu=0 leaves (token-metered / compute)
    and must not appear as a local GPU floor. Missing agent-rtc or a
    non-in-force state means Connect is denied.
    """
    claims = {
        (str(c.get("leaf") or ""), int(c.get("gpu") or 0))
        for c in (activity.get("claims") or [])
        if isinstance(c, dict)
    }
    needed = {(AGENT_RTC_QUEUE, 1)}
    if not needed <= claims:
        raise RuntimeError(
            "DENY: Signals did not echo the agent-rtc workload claims on the "
            f"declared activity (got {sorted(claims)!r})"
        )
    for leaf, gpu in claims:
        if str(leaf).startswith("root.external.") and gpu:
            raise RuntimeError(
                f"DENY: {leaf} is external (Cerebras/token-metered) and must not "
                f"claim local GPUs (gpu={gpu})"
            )
    state = str(activity.get("state") or "")
    if state not in coordination.IN_FORCE:
        raise RuntimeError(
            f"DENY: declared activity is not in force (state={state!r})"
        )


def enter(owner: str = "webrtc") -> None:
    """Enter the interactive posture. Order: declare the Activity to the
    federation (via this engine → Signals; Signals applies the YK claims),
    then start moshi. Any failure releases what was declared and re-raises."""
    global _refcount, _active, _lease
    with _mu:
        _refcount += 1
        reuse = _refcount > 1 and _active
    if reuse:
        # Stale posture (prior session never left, moshi died) used to skip
        # activate and fail Connect with "STT unavailable after enter".
        if moshi_serving():
            return
        try:
            _moshi_on()
        except Exception:
            with _mu:
                _refcount = max(0, _refcount - 1)
            raise
        return
    _cerebras_key()
    lease: coordination.ActivityLease | None = None
    try:
        lease = coordination.declare_interactive(owner)
        _require_declared_workload(lease.activity)
        _moshi_on()
    except Exception as e:
        with _mu:
            _refcount = max(0, _refcount - 1)
            _active = False
            _lease = None
        if isinstance(e, httpx.TimeoutException):
            log.warning("moshi activate timed out; leaving booting worker")
        else:
            _moshi_off()
        if lease is not None:
            lease.release(f"aborted: {str(e)[:120]}")
        raise
    lease.start_renewing()
    with _mu:
        _active = True
        _lease = lease
    try:
        from hsengine.engine.named_bots import ensure_bots

        ensure_bots()
    except Exception:
        log.warning("named bots ensure failed", exc_info=True)
    log.info(
        "agent-rtc interactive posture on (activity %s declared; YK claims asserted while RUNNING)",
        lease.activity_id,
    )
    from hsengine.engine.signals_preprints_session import reconcile

    reconcile()


def leave(outcome: str = "hangup") -> None:
    global _refcount, _active, _lease
    with _mu:
        _refcount = max(0, _refcount - 1)
        if _refcount > 0:
            return
        _active = False
        lease, _lease = _lease, None
    _moshi_off()
    if lease is not None:
        lease.release(outcome)
    log.info("agent-rtc interactive posture off; activity released — peers restore their desired sets")
    from hsengine.engine.signals_preprints_session import reconcile

    reconcile()


async def enter_async(owner: str = "webrtc") -> None:
    await asyncio.to_thread(enter, owner)


async def leave_async(outcome: str = "hangup") -> None:
    await asyncio.to_thread(leave, outcome)
