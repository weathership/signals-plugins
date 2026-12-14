"""Operational snapshot for the voice loop — Gaius-style sitrep, lattice facts.

Cerebras calls these tools; the spoken reply is analysis of the JSON.
Facts come from signals-protocol (Engine/Status, Scheduler/ListActivities)
and local probes. This process never talks to Kubernetes.
"""
from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timezone
from typing import Any

log = logging.getLogger("hsengine.engine.ops")

_MAX_ACTIVITIES = 24


def _brief_activity(d: dict[str, Any]) -> dict[str, Any]:
    aid = str(d.get("activity_id") or "")
    reason = str(d.get("reason") or "")
    return {
        "id": aid[-8:] if len(aid) > 8 else aid,
        "kind": d.get("kind") or "",
        "peer": d.get("peer") or "",
        "state": d.get("state") or "",
        "dag": d.get("dag_id") or "",
        "owner": d.get("owner") or "",
        "reason": reason[:160],
        "claims": d.get("claims") or [],
    }


def _peer_row(target: str) -> dict[str, Any]:
    from hsengine.engine import federation

    st = federation.peer_status(target, use_cache=False)
    if not st:
        return {"target": target, "reachable": False}
    endpoints = []
    for ep in st.get("endpoints") or []:
        if not isinstance(ep, dict):
            continue
        endpoints.append(
            {
                "capability": ep.get("capability") or "",
                "model": ep.get("model") or "",
                "healthy": bool(ep.get("healthy")),
                "gpus": list(ep.get("gpu_ids") or []),
                "detail": ep.get("detail") or "",
            }
        )
    return {
        "target": target,
        "reachable": True,
        "project": st.get("project") or "",
        "total_gpus": int(st.get("total_gpus") or 0),
        "endpoints": endpoints,
        "surfaces": [
            {
                "kind": s.get("kind"),
                "healthy": bool(s.get("healthy")),
                "url": s.get("url") or "",
            }
            for s in (st.get("surfaces") or [])
            if isinstance(s, dict)
        ],
    }


def _status_targets() -> list[str]:
    from hsengine.config import load_config
    from hsengine.engine import coordination, federation

    directory = ""
    try:
        directory = str(load_config().get("hermes.engine.federation.directory") or "")
    except Exception:
        directory = ""
    seen: list[str] = []
    for item in [*federation.federation_peers(), coordination.target(), directory]:
        t = str(item or "").replace("grpc://", "").strip()
        if t and t not in seen:
            seen.append(t)
    return seen


def hermes_local() -> dict[str, Any]:
    from hsengine.engine import interactive, probe
    from hsengine.engine.yk_sentinel import moshi_serving, our_gpu_ids

    dash = probe.probe_dashboard()
    return {
        "project": "hermes",
        "dashboard": {"healthy": dash.healthy, "detail": dash.detail},
        "moshi": bool(moshi_serving()),
        "interactive": bool(interactive.is_active()),
        "gpus": our_gpu_ids(),
        "workload": "interactive.agent_rtc",
    }


def activities(*, kind: str = "", active_only: bool = True) -> dict[str, Any]:
    from hsengine.engine import coordination

    try:
        rows = coordination.list_activities(
            kind=kind or "",
            active_only=bool(active_only),
            peer="",
        )
        return {
            "ok": True,
            "kind": kind or "all",
            "active_only": bool(active_only),
            "count": len(rows),
            "activities": [_brief_activity(r) for r in rows[:_MAX_ACTIVITIES]],
        }
    except Exception as e:
        log.warning("list_activities failed: %s", e)
        return {"ok": False, "error": str(e)[:240], "activities": []}


def _probe_airflow() -> dict[str, Any]:
    """Airflow 3 live health. ``/health`` is a 404 that is not unreachable."""
    import urllib.error
    import urllib.request

    base = "http://127.0.0.1:30800"
    for path in ("/api/v2/monitor/health", "/health"):
        url = base + path
        try:
            req = urllib.request.Request(url, method="GET")
            with urllib.request.urlopen(req, timeout=2.5) as resp:
                code = int(getattr(resp, "status", 0) or 0)
                if code == 200:
                    return {"reachable": True, "url": url, "detail": f"http {code}"}
        except urllib.error.HTTPError as e:
            if int(e.code) == 404 and path == "/health":
                continue
            return {"reachable": False, "url": url, "detail": f"http {e.code}"}
        except Exception as e:
            return {
                "reachable": False,
                "url": url,
                "detail": f"{type(e).__name__}: {e}",
            }
    return {"reachable": False, "url": base, "detail": "no health path answered 200"}


def _parse_miss_detail(raw: str) -> tuple[str, list[str], bool]:
    """Guru and missed kinds from Status detail.

    ``miss:`` is the wire. The old ``theta_not_caught_up`` token is still
    accepted so a Gaius that has not reloaded does not go silent.
    """
    guru = ""
    missed: list[str] = []
    text = raw or ""
    not_caught = "theta_not_caught_up" in text
    if text.startswith("#"):
        guru = text.split()[0]
    elif "#CO." in text:
        for tok in text.split():
            if tok.startswith("#CO."):
                guru = tok
                break
    if "miss:" in text:
        missed = [x.strip() for x in text.split("miss:", 1)[1].split()[0].split(",") if x.strip()]
    if "fail:" in text:
        for x in text.split("fail:", 1)[1].split()[0].split(","):
            k = x.strip()
            if k and k not in missed:
                missed.append(k)
    if not_caught and "theta_cycle" not in missed:
        missed.append("theta_cycle")
    return guru, missed, not_caught


def _theta_persistent_failures(missed: list[str], *, not_caught: bool = False) -> list[str]:
    """Theta miss / not-caught-up is a standing failure, not a briefing."""
    if not_caught or "theta_cycle" in missed:
        return ["theta_cycle not caught up"]
    return []


def _coordination_row(peer: str, surf: dict[str, Any], *, detail: str = "") -> dict[str, Any]:
    raw_url = str(surf.get("url") or "")
    blob = detail or raw_url
    guru, missed, not_caught = _parse_miss_detail(blob)
    url = "" if raw_url.startswith("#") else raw_url
    af = _probe_airflow()
    fails = _theta_persistent_failures(missed, not_caught=not_caught)
    return {
        "peer": peer,
        "healthy": bool(surf.get("healthy")),
        "url": url,
        "guru": guru,
        "missed_ticks": missed,
        "theta_not_caught_up": not_caught or "theta_cycle" in missed,
        "persistent_failures": fails,
        "airflow_reachable": bool(af.get("reachable")),
        "airflow_health": af.get("url") or "",
        "detail": blob,
    }


def persistent_failures(snap: dict[str, Any] | None = None) -> list[str]:
    """Theta misses the federated workspace treats as standing failures."""
    if snap is None:
        snap = sitrep()
    out: list[str] = []
    for item in snap.get("persistent_failures") or []:
        s = str(item)
        if s and s not in out:
            out.append(s)
    for h in snap.get("airflow_hub") or []:
        if not isinstance(h, dict):
            continue
        for item in h.get("persistent_failures") or []:
            s = str(item)
            if s and s not in out:
                out.append(s)
        if h.get("theta_not_caught_up") or "theta_cycle" in (h.get("missed_ticks") or []):
            label = "theta_cycle not caught up"
            if label not in out:
                out.append(label)
    return out


def sitrep() -> dict[str, Any]:
    """Single pane: local Hermes, federated Status, in-force activities."""
    peers = [_peer_row(t) for t in _status_targets()]
    acts = activities(kind="", active_only=True)
    airflow_hub = []
    for p in peers:
        coord_ep = next(
            (
                e
                for e in (p.get("endpoints") or [])
                if isinstance(e, dict) and e.get("capability") == "coordination"
            ),
            None,
        )
        for s in p.get("surfaces") or []:
            if s.get("kind") == "coordination":
                row = _coordination_row(
                    str(p.get("project") or p.get("target") or ""),
                    s,
                    detail=str((coord_ep or {}).get("detail") or ""),
                )
                if coord_ep is not None:
                    row["healthy"] = bool(coord_ep.get("healthy"))
                airflow_hub.append(row)
    fails: list[str] = []
    for h in airflow_hub:
        for item in h.get("persistent_failures") or []:
            if item not in fails:
                fails.append(item)
    return {
        "when": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%MZ"),
        "hermes": hermes_local(),
        "peers": peers,
        "activities": acts.get("activities") or [],
        "activities_ok": bool(acts.get("ok")),
        "activities_error": acts.get("error") or "",
        "airflow_hub": airflow_hub,
        "persistent_failures": fails,
        "reachable_peers": sum(1 for p in peers if p.get("reachable")),
        "peer_count": len(peers),
    }


_MAX_THOUGHTS = 8


def _brief_thought(project: str, t: Any) -> dict[str, Any]:
    at = datetime.fromtimestamp(int(t.at_ms) / 1000, tz=timezone.utc) if t.at_ms else None
    return {
        "project": project,
        "when": at.strftime("%Y-%m-%d %H:%MZ") if at else "",
        "kind": t.kind or "",
        "title": t.title or "",
        "summary": t.summary or t.excerpt or "",
        "domains": list(t.domains)[:6],
        "salience": round(float(t.salience or 0.0), 2),
        "chain": (t.chain_id or "")[-8:],
        "generation": int(t.generation or 0),
    }


def recent_thoughts(*, limit: int = 6, since_hours: int = 24, kind: str = "") -> dict[str, Any]:
    """What the federation's cognition has been thinking about — the newest
    persisted thoughts of every peer that serves ServerQuery kind=THOUGHTS
    (gaius today), newest first, with each peer's own honest note (idle, empty,
    unreachable). Content, not counts; the peers' KBs stay the deep surface."""
    from hsengine.engine import federation
    from hsengine.engine.generated.zndx.engine.v1 import engine_pb2 as zpb

    n = max(1, min(int(limit or 6), _MAX_THOUGHTS))
    hours = max(1, int(since_hours or 24))
    since_ms = int((datetime.now(timezone.utc).timestamp() - hours * 3600) * 1000)
    peers: list[dict[str, Any]] = []
    thoughts: list[dict[str, Any]] = []
    briefs: list[dict[str, Any]] = []
    for target in _status_targets():
        resp = federation.query_peer(
            target, zpb.SERVER_QUERY_KIND_THOUGHTS, limit=n, since_ms=since_ms, stream=kind or ""
        )
        if resp is None:
            peers.append({"target": target, "reachable": False})
            continue
        h = resp.thoughts_hint
        if not h.project and not h.thoughts and not h.note:
            continue  # this peer has no cognition unit — honest silence, not an error
        newest = (
            datetime.fromtimestamp(int(h.newest_ms) / 1000, tz=timezone.utc).strftime("%Y-%m-%d %H:%MZ")
            if h.newest_ms
            else ""
        )
        row = {
            "target": target,
            "project": h.project or resp.project,
            "reachable": True,
            "in_window": int(h.total_in_window),
            "cycles": int(h.cycles_in_window),
            "newest": newest,
            "note": h.note or "",
        }
        # The peer's own Thoughts BRIEF (written by its cognition cycle in the
        # Agenda framing): the ready answer. `spoken` is the voice form.
        if h.spoken or h.brief:
            at = datetime.fromtimestamp(int(h.brief_at_ms) / 1000, tz=timezone.utc) if h.brief_at_ms else None
            row["brief"] = {
                "spoken": h.spoken or "",
                "written": h.brief or "",
                "when": at.strftime("%Y-%m-%d %H:%MZ") if at else "",
                "age_min": int((datetime.now(timezone.utc) - at).total_seconds() // 60) if at else None,
                "thoughts_considered": int(h.brief_thoughts),
            }
            briefs.append({"project": row["project"], **row["brief"]})
        peers.append(row)
        thoughts.extend(_brief_thought(h.project or resp.project, t) for t in h.thoughts)
    thoughts.sort(key=lambda t: t.get("when") or "", reverse=True)
    return {
        "ok": True,
        "when": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%MZ"),
        "window_hours": hours,
        "kind": kind or "all",
        "briefs": briefs,
        "count": len(thoughts[:n]),
        "thoughts": thoughts[:n],
        "peers": peers,
    }


# ── agenda: today · tomorrow · the coming week, and one item on request ───────

_MAX_AGENDA_ITEMS = 16


def _brief_agenda_item(project: str, it: Any, *, with_body: bool = False) -> dict[str, Any]:
    def _when(ms: int) -> str:
        return datetime.fromtimestamp(int(ms) / 1000, tz=timezone.utc).strftime("%Y-%m-%d %H:%MZ") if ms else ""

    row = {
        "project": project,
        "id": it.id,
        "day": it.day or "",
        "kind": it.kind or "",
        "intent": it.intent or "",
        "title": it.title or "",
        "summary": it.summary or "",
        "starts": _when(it.starts_ms),
        "ends": _when(it.ends_ms),
        "tags": list(it.tags)[:6],
        "pinned": bool(it.pinned),
        "open_checks": int(it.open_checks or 0),
        "with": it.with_whom or "",
    }
    if with_body:
        row["body"] = it.body or ""
    return row


def agenda(*, item_id: str = "") -> dict[str, Any]:
    """The Agenda over the protocol: each peer's pre-prepared Agenda BRIEF (today ·
    tomorrow · the coming week, written by its own workflow with judgement about
    what matters) plus the index of items it covered; with `item_id`, that one
    item in full. Peers without an agenda are honest silence; unreachable ones
    are said. The peers' Agenda notes remain the deep surface."""
    from hsengine.engine import federation
    from hsengine.engine.generated.zndx.engine.v1 import engine_pb2 as zpb

    peers: list[dict[str, Any]] = []
    briefs: list[dict[str, Any]] = []
    items: list[dict[str, Any]] = []
    found: dict[str, Any] | None = None
    for target in _status_targets():
        resp = federation.query_peer(target, zpb.SERVER_QUERY_KIND_AGENDA, note_id=item_id or "")
        if resp is None:
            peers.append({"target": target, "reachable": False})
            continue
        h = resp.agenda_hint
        if not h.project and not h.items and not h.note and not h.brief:
            continue  # no agenda unit on this peer — honest silence
        project = h.project or resp.project
        at = datetime.fromtimestamp(int(h.brief_at_ms) / 1000, tz=timezone.utc) if h.brief_at_ms else None
        peers.append(
            {
                "target": target,
                "project": project,
                "reachable": True,
                "timezone": h.timezone or "",
                "today": h.today or "",
                "in_window": int(h.total_in_window),
                "note": h.note or "",
            }
        )
        if h.spoken or h.brief:
            briefs.append(
                {
                    "project": project,
                    "spoken": h.spoken or "",
                    "written": h.brief or "",
                    "when": at.strftime("%Y-%m-%d %H:%MZ") if at else "",
                    "age_min": int((datetime.now(timezone.utc) - at).total_seconds() // 60) if at else None,
                    "timezone": h.timezone or "",
                    "today": h.today or "",
                }
            )
        items.extend(_brief_agenda_item(project, it) for it in h.items)
        if item_id and h.item and h.item.id:
            found = _brief_agenda_item(project, h.item, with_body=True)
    out: dict[str, Any] = {
        "ok": True,
        "when": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%MZ"),
        "briefs": briefs,
        "items": items[:_MAX_AGENDA_ITEMS],
        "peers": peers,
    }
    if item_id:
        out["item_id"] = item_id
        out["item"] = found
        if found is None:
            out["item_note"] = "no peer has an agenda item with that id — read the id from a previous agenda call"
    return out


_BUFFER_STREAMS = frozenset({"hn", "fmp", "buffer"})


def search(*, query: str, stream: str = "all", limit: int = 6) -> dict[str, Any]:
    """KB and/or web hits via ServerQuery SEARCH (two hops to Gaius).

    ``stream=buffer|hn|fmp`` is the dual-cognition glance (AST upper buffer
    plus live HN/FMP entropy). Those streams allow an empty query.
    """
    from hsengine.engine import federation
    from hsengine.engine.generated.zndx.engine.v1 import engine_pb2 as zpb

    q = " ".join((query or "").split())
    kind = (stream or "all").strip().lower() or "all"
    if kind not in {"kb", "web", "all"} | _BUFFER_STREAMS:
        kind = "all"
    try:
        n = max(1, min(int(limit or 6), 8))
    except (TypeError, ValueError):
        n = 6
    if not q and kind not in _BUFFER_STREAMS:
        return {"ok": False, "error": "empty query", "hits": []}
    peers: list[dict[str, Any]] = []
    hits: list[dict[str, Any]] = []
    notes: list[str] = []
    for target in _status_targets():
        resp = federation.query_peer(
            target, zpb.SERVER_QUERY_KIND_SEARCH, query=q, stream=kind, limit=n
        )
        if resp is None:
            peers.append({"target": target, "reachable": False})
            continue
        h = resp.search_hint
        if not h.project and not h.hits and not h.note:
            continue
        peers.append({"target": target, "project": h.project or resp.project, "reachable": True})
        if h.note:
            notes.append(f"{h.project or target}: {h.note}")
        for hit in h.hits:
            hits.append(
                {
                    "title": hit.title or "",
                    "url": hit.url or "",
                    "snippet": hit.snippet or "",
                    "source": hit.source or "",
                    "score": float(hit.score or 0.0),
                    "project": h.project or resp.project,
                }
            )
    return {
        "ok": True,
        "query": q,
        "stream": kind,
        "hits": hits[: n * 2],
        "peers": peers,
        "note": "; ".join(notes),
    }


_FMP_KV = re.compile(
    r"\b(px|chg|vol|o|h|l|c)=([+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?)"
)
_FMP_PCT = re.compile(r"([+-]?\d+(?:\.\d+)?)%")


def enrich_fmp_hit(hit: dict[str, Any]) -> dict[str, Any]:
    """Lift px=/c=/chg=/vol= out of the Gaius snippet into numeric fields."""
    if not isinstance(hit, dict):
        return hit
    sn = str(hit.get("snippet") or "")
    dest = {
        "px": "price",
        "chg": "change",
        "vol": "volume",
        "o": "open",
        "h": "high",
        "l": "low",
        "c": "close",
    }
    for key, val in _FMP_KV.findall(sn):
        name = dest.get(key)
        if not name or hit.get(name) not in (None, ""):
            continue
        try:
            num = float(val)
        except ValueError:
            continue
        hit[name] = int(num) if name == "volume" else num
    if hit.get("change_percent") in (None, ""):
        found = _FMP_PCT.search(sn)
        if found:
            try:
                hit["change_percent"] = float(found.group(1))
            except ValueError:
                pass
    if hit.get("price") in (None, "") and hit.get("close") not in (None, ""):
        hit["price"] = hit["close"]
    return hit


def fmp(*, query: str, stream: str = "search", limit: int = 6) -> dict[str, Any]:
    """Live FMP via ServerQuery FMP (Gaius holds the key).

    stream: search|quote|news|filings|statement|metrics|calendar|employees|eight_k|insider|profile|eod
    """
    from hsengine.engine import federation
    from hsengine.engine.generated.zndx.engine.v1 import engine_pb2 as zpb

    fmp_kind = getattr(zpb, "SERVER_QUERY_KIND_FMP", None)
    if fmp_kind is None:
        return {
            "ok": False,
            "error": "FMP is not on this engine's wire (regenerate zndx.engine.v1 stubs)",
            "hits": [],
        }
    q = " ".join((query or "").split())
    kind = (stream or "search").strip().lower() or "search"
    _streams = (
        "search",
        "quote",
        "news",
        "filings",
        "statement",
        "metrics",
        "calendar",
        "employees",
        "eight_k",
        "8k",
        "insider",
        "profile",
        "eod",
        "price",
    )
    if kind not in _streams:
        kind = "search"
    try:
        cap = 90 if kind in ("eod", "price") else 8
        n = max(1, min(int(limit or 6), cap))
    except (TypeError, ValueError):
        n = 6
    if kind != "news" and not q:
        return {"ok": False, "error": "empty query", "hits": []}
    peers: list[dict[str, Any]] = []
    hits: list[dict[str, Any]] = []
    notes: list[str] = []
    spoken = ""
    for target in _status_targets():
        resp = federation.query_peer(
            target, fmp_kind, query=q, stream=kind, limit=n
        )
        if resp is None:
            peers.append({"target": target, "reachable": False})
            continue
        h = getattr(resp, "fmp_hint", None)
        if h is None or (not h.project and not h.hits and not h.note):
            continue
        peers.append({"target": target, "project": h.project or resp.project, "reachable": True})
        if h.note:
            notes.append(f"{h.project or target}: {h.note}")
        if h.spoken and not spoken:
            spoken = h.spoken
        for hit in h.hits:
            hits.append(
                enrich_fmp_hit(
                    {
                        "symbol": hit.symbol or "",
                        "title": hit.title or "",
                        "snippet": hit.snippet or "",
                        "url": hit.url or "",
                        "exchange": hit.exchange or "",
                        "as_of": hit.as_of or "",
                        "source": hit.source or kind,
                        "project": h.project or resp.project,
                    }
                )
            )
    return {
        "ok": True,
        "query": q,
        "stream": kind,
        "hits": hits[: n * 2],
        "spoken": spoken,
        "peers": peers,
        "note": "; ".join(notes),
    }


def cognition_glance(*, stream: str = "buffer", limit: int = 6) -> dict[str, Any]:
    """Succinct dual-cognition buffer: AST upper buffer + HN/FMP entropy."""
    kind = (stream or "buffer").strip().lower() or "buffer"
    if kind not in _BUFFER_STREAMS:
        kind = "buffer"
    return search(query="", stream=kind, limit=limit)


def hermes(*, prompt: str) -> dict[str, Any]:
    """Run the primary Hermes agent (configured Grok / xai-oauth, full tools).

    Spoken Ripley stays on Cerebras. This hop is the CLI surface — kanban,
    files, terminal, browser, delegate_task — bound to the live AgentRTC
    SessionDB so the voice transcript is the conversation Hermes sees.
    """
    q = " ".join((prompt or "").split())
    if not q:
        return {"ok": False, "error": "empty prompt"}
    try:
        from hsengine.engine.interactive import is_active
        from hsengine.engine import primary_hermes, session_history
    except Exception as e:
        return {"ok": False, "error": str(e)}
    if not is_active():
        return {"ok": False, "error": "interactive AgentRTC is not in force"}
    webrtc_id = session_history.live_webrtc_id()
    sid = session_history.hermes_session_id(webrtc_id) if webrtc_id else None
    history = session_history.transcript_messages(webrtc_id) if webrtc_id else []
    db = session_history._store() if webrtc_id else None
    try:
        return primary_hermes.run(
            prompt=q, session_id=sid, session_db=db, history=history
        )
    except Exception as e:
        log.warning("primary hermes failed", exc_info=True)
        return {"ok": False, "error": str(e)[:240]}


def glance_spoken(d: dict[str, Any] | None) -> str:
    """Plain-speech glance for a silence cue. Empty if the buffer was silent."""
    if not d or not d.get("ok"):
        return ""
    note = str(d.get("note") or "").strip()
    payload = note
    if ": " in note:
        prefix, rest = note.split(": ", 1)
        if prefix and " " not in prefix and rest:
            payload = rest.strip()
    if payload and "empty" not in payload.lower():
        return payload
    lines: list[str] = []
    by: dict[str, list[dict[str, Any]]] = {}
    for hit in d.get("hits") or []:
        if isinstance(hit, dict):
            by.setdefault(str(hit.get("source") or "other"), []).append(hit)
    if by.get("attention"):
        bits = [
            f"{h.get('title')}: {h.get('snippet')}"
            for h in by["attention"][:4]
            if h.get("snippet")
        ]
        if bits:
            lines.append("Attending " + "; ".join(bits))
    if by.get("hn"):
        bits = [str(h.get("title") or h.get("snippet") or "") for h in by["hn"][:4]]
        lines.append("HN: " + "; ".join(b for b in bits if b))
    if by.get("fmp"):
        bits = [str(h.get("title") or h.get("snippet") or "") for h in by["fmp"][:4]]
        lines.append("FMP: " + "; ".join(b for b in bits if b))
    return " ".join(lines)


def narrative(*, at_minute: float | None = None) -> dict[str, Any]:
    """Time-aligned presenterm place for the live AgentRTC call."""
    from hsengine.engine.webrtc_session import HUB

    return HUB.narrative_checkin(at_minute=at_minute)


def conversation(*, limit: int = 32) -> dict[str, Any]:
    """This call's recent turns plus the time-aligned narrative place."""
    from hsengine.engine import session_history
    from hsengine.engine.webrtc_session import HUB

    sid = session_history.live_webrtc_id()
    if not sid:
        return {"ok": False, "error": "no live AgentRTC session"}
    try:
        n = max(1, min(int(limit or 32), session_history.VOICE_WINDOW))
    except (TypeError, ValueError):
        n = 32
    turns = session_history.recent_turns(sid, limit=n)
    meta = session_history.window_meta(sid, shown=len(turns))
    place = HUB.narrative_checkin()
    story = {
        k: place.get(k)
        for k in (
            "elapsed_min",
            "slide",
            "slides",
            "title",
            "body",
            "notes",
            "previous",
            "next",
            "session",
            "note",
        )
        if k in place
    }
    body = str(story.get("body") or "")
    if len(body) > 1200:
        story["body"] = body[:1199].rstrip() + "…"
    return {
        "ok": True,
        "session_id": sid,
        "hermes_session_id": meta["hermes_session_id"],
        "turns": turns,
        "count": len(turns),
        "older_count": meta["older_count"],
        "total": meta["total"],
        "narrative": story,
    }


def session_search(
    *,
    query: str = "",
    session_id: str = "",
    limit: int = 3,
    around_message_id: int | None = None,
    window: int = 5,
) -> dict[str, Any]:
    """Recall this AgentRTC call and other Hermes sessions (FTS5)."""
    from hsengine.engine import session_history
    from tools.session_search_tool import session_search as _search

    live_w = session_history.live_webrtc_id()
    live = session_history.hermes_session_id(live_w) if live_w else ""
    sid = (session_id or "").strip()
    q = (query or "").strip()
    if q and not sid and around_message_id is None and live_w:
        hits = session_history.search_this_call(live_w, q, limit=max(limit, 8))
        last_user = ""
        for t in reversed(session_history.recent_turns(live_w, limit=4)):
            if str(t.get("role") or "") == "user":
                last_user = str(t.get("text") or "").strip()
                break
        hits = [h for h in hits if str(h.get("text") or "").strip() != last_user]
        if hits:
            return {
                "ok": True,
                "mode": "this_call",
                "hermes_session_id": live,
                "hits": hits,
                "count": len(hits),
            }
    kwargs: dict[str, Any] = {
        "query": q,
        "limit": limit,
        "window": window,
    }
    if live:
        kwargs["current_session_id"] = live
    if around_message_id is not None:
        kwargs["around_message_id"] = around_message_id
        kwargs["session_id"] = sid or live
    elif sid:
        kwargs["session_id"] = sid
    elif not q and live:
        kwargs["session_id"] = live
    elif q:
        from hsengine.engine.recall import focus_query

        focused = focus_query(q)
        if focused:
            kwargs["query"] = focused
        kwargs["sort"] = "newest"
    raw = _search(**kwargs)
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return {"ok": False, "error": raw}
    if isinstance(data, dict):
        data.setdefault("hermes_session_id", live)
        return data
    return {"ok": True, "result": data, "hermes_session_id": live}


CEREBRAS_TOOLS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "sitrep",
            "description": (
                "How the lattice is doing right now (health, peers, in-force "
                "work). For a silent invent pass. Ripley must not read this "
                "aloud as a briefing or operating-posture readout — one or "
                "two spoken sentences only, and only if something is actually "
                "wrong or they asked. persistent_failures (theta_cycle not "
                "caught up) are failures, not briefing. airflow_hub.healthy "
                "False with MISSTICK is missed scheduled kinds (not Airflow "
                "down); airflow_reachable is the Airflow 3 probe. Empty "
                "thoughts/agenda is ServerQuery, not cognition capability. "
                "Theta miss remediates via daily Airflow increments that refine "
                "the week-level consolidation artifact (max_active_runs=1), "
                "not DAG catchup."
            ),
            "parameters": {
                "type": "object",
                "properties": {},
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_activities",
            "description": (
                "What work is running or queued across the federation. "
                "Use after a check-in if they want more on a project or a "
                "failed job. Casual phrasing counts; they will not name this tool."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "kind": {
                        "type": "string",
                        "description": "Activity kind, or empty for all kinds.",
                    },
                    "active_only": {
                        "type": "boolean",
                        "description": "If true, only in-force activities.",
                    },
                },
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "recent_thoughts",
            "description": (
                "What you have been thinking about lately. Returns each peer's "
                "Thoughts BRIEF — a short first-person summary its cognition wrote "
                "at the end of its last cycle (briefs[].spoken is already in plain "
                "speech) — plus the newest individual thoughts (patterns, "
                "connections, questions) with when each was thought. Call this "
                "whenever they ask what's on your mind, what you've been thinking, "
                "any new ideas, insights or connections, or what the research has "
                "turned up — casual phrasing counts. Speak the brief in your own "
                "words — not as a readout. If "
                "there is no brief or the note says cognition is idle, say that "
                "plainly."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "limit": {"type": "integer", "description": "How many thoughts, 1–8 (default 6)."},
                    "since_hours": {"type": "integer", "description": "Look back this many hours (default 24)."},
                    "kind": {
                        "type": "string",
                        "description": "pattern | connection | question | reflection | audit, or empty for all.",
                    },
                },
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "agenda",
            "description": (
                "The agenda: today's items, tomorrow, the week. Returns briefs "
                "and an item index (id, when, kind, title). For a silent invent "
                "pass or a follow-up on ONE item (item_id). Ripley must not read "
                "the brief aloud as a scheduler readout — talk like a person. "
                "If the agenda is empty, say so plainly."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "item_id": {
                        "type": "string",
                        "description": "An item id from a previous agenda call, to read that item in full. Empty for the brief and index.",
                    }
                },
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "agenda_create",
            "description": (
                "Create an Agenda item on Gaius (Gaius holds the Agenda). "
                "Use for a session they should join later, a reminder, or a "
                "brief. Ripley/Grok identify as origin_agent. Optional "
                "session_prompt is a novel AgentRTC opening, not speaker notes."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "title": {"type": "string", "description": "Item title."},
                    "body": {"type": "string", "description": "Public lede / notes."},
                    "intent": {
                        "type": "string",
                        "description": "session | reminder | brief (default session).",
                    },
                    "starts_ms": {
                        "type": "integer",
                        "description": "Session start as unix ms UTC. Default now.",
                    },
                    "session_prompt": {
                        "type": "string",
                        "description": "Optional novel Connect opening prompt.",
                    },
                    "session_materials": {
                        "type": "string",
                        "description": "Optional supporting notes, not speaker notes.",
                    },
                    "origin_agent": {
                        "type": "string",
                        "description": "ripley | grok | hermes (who is asking).",
                    },
                },
                "required": ["title"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "conversation",
            "description": (
                "This call's own context: recent turns plus the running "
                "story. Do not announce elapsed time. Recent turns are "
                "already in context; call this after a pause or when you "
                "have lost the thread. If older_count is greater than zero, "
                "earlier turns of this call are in Hermes — use "
                "session_search, do not guess. Casual phrasing counts."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "limit": {
                        "type": "integer",
                        "description": "How many recent turns to include (default 32).",
                    }
                },
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "session_search",
            "description": (
                "Recall earlier turns of this call and other Hermes "
                "sessions, newest first. Use for what we talked about, "
                "our notes from a prior AgentRTC or CLI session, or when "
                "older_count on conversation is greater than zero. Pass "
                "keywords (not the whole question). Omit query to read "
                "this call; pass session_id from a prior result to read "
                "that session. Do not invent earlier turns. Not Gaius — "
                "that is kb_search."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "Keywords to find in this call or past sessions.",
                    },
                    "session_id": {
                        "type": "string",
                        "description": "Hermes session id to read (default: this AgentRTC call).",
                    },
                    "limit": {
                        "type": "integer",
                        "description": "How many matching sessions (default 3).",
                    },
                    "around_message_id": {
                        "type": "integer",
                        "description": "Scroll around this message id inside session_id.",
                    },
                    "window": {
                        "type": "integer",
                        "description": "Messages either side of around_message_id (default 5).",
                    },
                },
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "narrative",
            "description": (
                "Check in with the running session story (the presenterm "
                "place). Use it to resume a thread, not to announce the "
                "clock. Call this after a pause or whenever you have lost "
                "the thread. Casual phrasing counts; they will not name "
                "this tool."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "at_minute": {
                        "type": "number",
                        "description": "Override elapsed minutes (tests). Omit to use wall time since Connect.",
                    }
                },
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "kb_search",
            "description": (
                "Search the Gaius lattice KB (cards, thoughts, research on "
                "the federation). Not Hermes session transcripts and not "
                "the local wiki under HERMES_HOME — those are in the recall "
                "block and session_search. Use for lattice/Gaius knowledge "
                "or a wiki link from a presentation deck. Then resume the "
                "presentation from a slide heading if you were presenting."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "What to look up in the KB."},
                },
                "required": ["query"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "web_search",
            "description": (
                "Search the public web via Brave on the lattice. Use when they "
                "ask what's happening outside our notes, a fact you do not "
                "have, or news — even casually. Then resume the presentation "
                "from a slide heading if you were presenting. Do not invent URLs."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Web search query."},
                },
                "required": ["query"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "source_drop",
            "description": (
                "File a dropped URL as two kanban cards. The first is 8 PDF pages "
                "on CPU. For an arXiv, bioRxiv, or medRxiv PDF, the full card is "
                "a Mistral document analysis and lands in the Hermes wiki at "
                "current/kb/arXiv, current/kb/bioRxiv, or current/kb/medRxiv. "
                "Another URL for the same preprint reuses that card. Any "
                "other PDF is blocked until the user explicitly approves it; "
                "pass approve=true only after they do, and that approval "
                "stays off Mistral. Claims no GPU. Do not run docling. Speak one "
                "sentence that the work is on the board. Do not say a file "
                "is written until that card is done."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "url": {
                        "type": "string",
                        "description": "The dropped http(s) URL.",
                    },
                    "performer": {
                        "type": "string",
                        "description": "hermes (wiki scratch) or gaius (KB scratch). Default hermes. The Mistral note always lands in the Hermes wiki.",
                    },
                    "approve": {
                        "type": "boolean",
                        "description": "True only after the user explicitly approves a PDF that is not arXiv, bioRxiv, or medRxiv. Default false.",
                    },
                },
                "required": ["url"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "hermes",
            "description": (
                "Silent Hermes partner (configured Grok / xai-oauth, full "
                "CLI tools: kanban, skill_manage, cronjob_manage, terminal, "
                "files, browser, memory, delegate_task). You stay on Cerebras; "
                "this is not a voice swap. Shares this AgentRTC session. "
                "A dropped paper or page URL is source_drop, not a Gaius "
                "docling flow. "
                "A silent partner: do the work, then speak one natural "
                "sentence if needed. Never say the word steer. Never read "
                "STEER or MONOLOGUE labels. Do not dump JSON or name Grok. "
                "Files it creates belong under HERMES_HOME, never the "
                "operator home. wiki/... is the Hermes wiki vault. For a "
                "wiki write, tell it to write_file; do not claim a path "
                "from a plan. Use for kanban, skills, cron, and when the "
                "voice tools are not enough."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "prompt": {
                        "type": "string",
                        "description": "What Hermes should do.",
                    }
                },
                "required": ["prompt"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "bishop_suggest",
            "description": (
                "Ask Bishop for one suggestion while several kanban lanes "
                "are already in flight. Use at most once on such a turn, "
                "then stay with the foreground topic. Speak one sentence "
                "from the suggestion if it earns a place. Do not call this "
                "for a greeting, a simple lookup, or when the board note "
                "does not say several lanes are in flight. Never name Bishop."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "topic": {
                        "type": "string",
                        "description": "What the suggestion should bear on.",
                    }
                },
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "viz_show",
            "description": (
                "Put a HoloViews page on the AgentRTC video. The figure shows "
                "only the series it was given; it is not an argument by "
                "itself. Say what is on the axes, not that the picture "
                "proves a thesis. "
                "Price, from FMP eod bars: "
                "curve (one close, or several names indexed to 100), "
                "relative (always indexed to 100), "
                "candle (one name, open-high-low-close), "
                "volume (close above volume), "
                "range (high-low band with the close), "
                "returns (day-to-day percent), "
                "heatmap (names × dates of those daily returns; needs "
                "at least two names). "
                "Briefing patterns, from data you pass (not a fetched narrative): "
                "return_board, price_structure, cash_conversion, roic, "
                "consensus, reverse_dcf. "
                "consensus with one as-of is a snapshot, not a revision history. "
                "reverse_dcf draws only admissible cells. "
                "Options kinds are refused: no verified chain. "
                "Filings are a different question: timeline (dots) or "
                "density (week × ticker counts). Do not use those for price. "
                "kind=kanban is the board, and only when no figure is on "
                "the video. "
                "data JSON {tickers:['XOM','SPY']} or "
                "{bars:[{at,open,high,low,close,volume}]} or "
                "{series:[{name,points}]} or {events:[{at,lane,label}]}. "
                "Call this instead of describing a figure that is not up."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "kind": {"type": "string"},
                    "title": {"type": "string"},
                    "highlight": {"type": "string"},
                    "source": {"type": "string"},
                    "data": {"type": "string"},
                    "fade_s": {"type": "number"},
                },
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "viz_select",
            "description": (
                "Highlight a node on the live AgentRTC video figure "
                "(drill into an ontology arc or data feature)."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "node": {"type": "string", "description": "Node or label to emphasize."},
                },
                "required": ["node"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "viz_clear",
            "description": "Fade the live HoloViews page out and restore the looping clip.",
            "parameters": {
                "type": "object",
                "properties": {"fade_s": {"type": "number"}},
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "viz_hover",
            "description": (
                "Hover the live HoloViews figure so Bokeh popup details "
                "follow the narrative. lane=SLB (or node). t=0..1 along "
                "the time axis (default mid). Use this on density/"
                "timeline — this is the live video, not a still."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "lane": {"type": "string"},
                    "node": {"type": "string"},
                    "t": {"type": "number"},
                    "at": {"type": "string"},
                },
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "viz_input",
            "description": (
                "Agent pointer on the live HoloViews page (CSS pixels of "
                "the 1280x720 compositor). type=mouseMoved|mousePressed|"
                "mouseReleased|mouseWheel. Spectators cannot drive this."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "x": {"type": "number"},
                    "y": {"type": "number"},
                    "type": {"type": "string"},
                    "button": {"type": "string"},
                },
                "required": ["x", "y"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "fmp",
            "description": (
                "Look up markets on Financial Modeling Prep via Gaius "
                "(the engine holds the API key). Streams: search, quote, "
                "news, filings, statement, metrics, calendar, employees, "
                "eight_k, insider, profile, eod. quote is a live price; "
                "eight_k/news/insider are per-ticker. quote hits include "
                "numeric price, change, change_percent, volume. eod is "
                "daily OHLC (use limit=90) for a price figure "
                "(curve, relative, candle, volume, range, returns, heatmap). "
                "Use this instead of web_search for tickers. Speak from hits."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "Company name or ticker. Optional for news/calendar/8k/insider.",
                    },
                    "stream": {
                        "type": "string",
                        "description": (
                            "search|quote|news|filings|statement|metrics|"
                            "calendar|employees|eight_k|insider|profile|eod"
                        ),
                    },
                },
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "frost_consult",
            "description": (
                "Ask Frost what the camera shows. He returns one short text "
                "note from the frames already on this call. Use when a camera "
                "is on and the picture may have changed. Not for Ripley to "
                "read aloud. Not a greeting."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "question": {
                        "type": "string",
                        "description": "Optional focus, such as the instrument or the display.",
                    },
                },
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "grok_consult",
            "description": (
                "Ask the configured Hermes Grok subscription (xai-oauth) for a "
                "second opinion. Use when the thread is circling the same idea "
                "or the undertaking is too complex for one Cerebras turn. At "
                "most once per stuck topic. Not for greetings or simple lookups."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "question": {
                        "type": "string",
                        "description": "The stuck distinction or question.",
                    },
                    "context": {
                        "type": "string",
                        "description": "Short excerpt of the looping thread.",
                    },
                },
                "required": ["question"],
                "additionalProperties": False,
            },
        },
    },
]

def _int_arg(args: dict[str, Any], key: str, default: int) -> int:
    raw = args.get(key)
    try:
        return int(raw) if raw not in (None, "") else default
    except (TypeError, ValueError):
        return default


def _dispatch_sitrep(_args: dict[str, Any]) -> str:
    return json.dumps(sitrep(), default=str)


def _dispatch_activities(args: dict[str, Any]) -> str:
    kind = str(args.get("kind") or "")
    active_only = args.get("active_only")
    if active_only is None:
        active_only = True
    return json.dumps(activities(kind=kind, active_only=bool(active_only)), default=str)


def _dispatch_thoughts(args: dict[str, Any]) -> str:
    return json.dumps(
        recent_thoughts(
            limit=_int_arg(args, "limit", 6),
            since_hours=_int_arg(args, "since_hours", 24),
            kind=str(args.get("kind") or ""),
        ),
        default=str,
    )


def _dispatch_agenda(args: dict[str, Any]) -> str:
    return json.dumps(agenda(item_id=str(args.get("item_id") or "")), default=str)


def _dispatch_agenda_create(args: dict[str, Any]) -> str:
    from hsengine.engine.agenda_put import put_agenda_item

    return json.dumps(
        put_agenda_item(
            title=str(args.get("title") or ""),
            body=str(args.get("body") or ""),
            intent=str(args.get("intent") or "session"),
            starts_ms=_int_arg(args, "starts_ms", 0),
            session_prompt=str(args.get("session_prompt") or ""),
            session_materials=str(args.get("session_materials") or ""),
            origin_agent=str(args.get("origin_agent") or "ripley"),
        ),
        default=str,
    )


def _dispatch_conversation(args: dict[str, Any]) -> str:
    return json.dumps(conversation(limit=_int_arg(args, "limit", 32)), default=str)


def _dispatch_narrative(args: dict[str, Any]) -> str:
    raw = args.get("at_minute")
    minute = None
    if raw is not None and raw != "":
        try:
            minute = float(raw)
        except (TypeError, ValueError):
            minute = None
    return json.dumps(narrative(at_minute=minute), default=str)


def _dispatch_kb(args: dict[str, Any]) -> str:
    return json.dumps(search(query=str(args.get("query") or ""), stream="kb"), default=str)


def _dispatch_source_drop(args: dict[str, Any]) -> str:
    from hsengine.engine import session_history
    from hsengine.engine.source_drop import enqueue

    sid = ""
    try:
        sid = session_history.live_webrtc_id() or ""
    except Exception:
        sid = ""
    return json.dumps(
        enqueue(
            url=str(args.get("url") or ""),
            session_id=sid,
            performer=str(args.get("performer") or "hermes"),
            approve=bool(args.get("approve") or False),
        ),
        default=str,
    )


def _dispatch_web(args: dict[str, Any]) -> str:
    return json.dumps(search(query=str(args.get("query") or ""), stream="web"), default=str)


def _dispatch_fmp(args: dict[str, Any]) -> str:
    try:
        from hsengine.engine.webrtc_activity import pulse

        pulse("fmp")
    except Exception:
        pass
    return json.dumps(
        fmp(query=str(args.get("query") or ""), stream=str(args.get("stream") or "search")),
        default=str,
    )


def _dispatch_bishop_suggest(args: dict[str, Any]) -> str:
    from hsengine.engine.hicks import (
        _load_active,
        board_aside,
        suggestion_busy,
        suggestion_enter,
        suggestion_exit,
    )

    # Bishop's own tool round must not call this again.
    if suggestion_busy():
        return json.dumps({"ok": False, "error": "already asking Bishop"})
    try:
        active = _load_active()
    except Exception as e:
        return json.dumps({"ok": False, "error": str(e)[:160]})
    if len(active) < 2:
        return json.dumps({"ok": False, "error": "no multi-phase work on the board"})
    from hsengine.engine.named_bots import bishop_run
    from hsengine.engine.session_history import live_webrtc_id

    token = suggestion_enter()
    try:
        outcome = bishop_run(
            session_id=live_webrtc_id(),
            move="board",
            glance=board_aside(),
            utterance=str(args.get("topic") or ""),
        )
    except Exception as e:
        log.warning("bishop suggest failed", exc_info=True)
        return json.dumps({"ok": False, "error": str(e)[:200]})
    finally:
        suggestion_exit(token)
    spoken = (outcome.monologue or outcome.steer or "").strip()
    return json.dumps(
        {
            "ok": bool(spoken),
            "suggestion": spoken,
            "error": "" if spoken else "Bishop returned nothing to say",
        }
    )


def _dispatch_hermes(args: dict[str, Any]) -> str:
    return json.dumps(hermes(prompt=str(args.get("prompt") or "")), default=str)


def spoken_tool_defs() -> list[dict[str, Any]]:
    """Tools on Ripley's turn. She talks. She does not fetch or draw.

    Market data, figures, and workflow runs belong to Bishop, Vasquez,
    Hicks, and the runners. The full tool list stays available to them.
    """
    skip = {
        "fmp",
        "frost_consult",
        "viz_show",
        "viz_select",
        "viz_hover",
        "viz_input",
        "viz_clear",
    }
    return [tool for tool in CEREBRAS_TOOLS if tool.get("function", {}).get("name") not in skip]


def _dispatch_viz_show(args: dict[str, Any]) -> str:
    from hsengine.engine import webrtc_program

    fade = args.get("fade_s")
    try:
        fade_s = float(fade) if fade not in (None, "") else 0.7
    except (TypeError, ValueError):
        fade_s = 0.7
    return json.dumps(
        webrtc_program.show(
            kind=str(args.get("kind") or "chord"),
            title=str(args.get("title") or ""),
            highlight=str(args.get("highlight") or ""),
            source=str(args.get("source") or ""),
            data=str(args.get("data") or ""),
            fade_s=fade_s,
        ),
        default=str,
    )


def _dispatch_viz_select(args: dict[str, Any]) -> str:
    from hsengine.engine import webrtc_program

    return json.dumps(
        webrtc_program.select(node=str(args.get("node") or args.get("highlight") or "")),
        default=str,
    )


def _dispatch_viz_clear(args: dict[str, Any]) -> str:
    from hsengine.engine import webrtc_program

    fade = args.get("fade_s")
    try:
        fade_s = float(fade) if fade not in (None, "") else 0.7
    except (TypeError, ValueError):
        fade_s = 0.7
    return json.dumps(webrtc_program.clear(fade_s=fade_s), default=str)


def _dispatch_viz_hover(args: dict[str, Any]) -> str:
    from hsengine.engine import webrtc_viz

    t = args.get("t")
    try:
        frac = float(t) if t not in (None, "") else None
    except (TypeError, ValueError):
        frac = None
    return json.dumps(
        webrtc_viz.hover(
            lane=str(args.get("lane") or args.get("node") or ""),
            t=frac,
            at=str(args.get("at") or ""),
        ),
        default=str,
    )


def _dispatch_viz_input(args: dict[str, Any]) -> str:
    from hsengine.engine import webrtc_viz

    try:
        x = float(args.get("x"))
        y = float(args.get("y"))
    except (TypeError, ValueError):
        return json.dumps({"ok": False, "error": "x and y are required CSS pixels"})
    return json.dumps(
        webrtc_viz.pointer(
            x=x,
            y=y,
            type=str(args.get("type") or "mousePressed"),
            button=str(args.get("button") or "left"),
        ),
        default=str,
    )


def _dispatch_frost_consult(args: dict[str, Any]) -> str:
    from hsengine.engine.frost import consult

    session_id = str(args.get("session_id") or "").strip()
    return json.dumps(
        consult(session_id, question=str(args.get("question") or "")),
        default=str,
    )


def _dispatch_grok_consult(args: dict[str, Any]) -> str:
    from hsengine.engine.grok_consult import consult

    return json.dumps(
        consult(
            question=str(args.get("question") or ""),
            context=str(args.get("context") or ""),
        ),
        default=str,
    )


def _dispatch_session_search(args: dict[str, Any]) -> str:
    around = args.get("around_message_id")
    around_id = None
    if around not in (None, ""):
        try:
            around_id = int(around)
        except (TypeError, ValueError):
            around_id = None
    return json.dumps(
        session_search(
            query=str(args.get("query") or ""),
            session_id=str(args.get("session_id") or ""),
            limit=_int_arg(args, "limit", 3),
            around_message_id=around_id,
            window=_int_arg(args, "window", 5),
        ),
        default=str,
    )


_DISPATCH = {
    "sitrep": _dispatch_sitrep,
    "list_activities": _dispatch_activities,
    "recent_thoughts": _dispatch_thoughts,
    "agenda": _dispatch_agenda,
    "agenda_create": _dispatch_agenda_create,
    "conversation": _dispatch_conversation,
    "session_search": _dispatch_session_search,
    "narrative": _dispatch_narrative,
    "kb_search": _dispatch_kb,
    "web_search": _dispatch_web,
    "source_drop": _dispatch_source_drop,
    "fmp": _dispatch_fmp,
    "grok_consult": _dispatch_grok_consult,
    "frost_consult": _dispatch_frost_consult,
    "hermes": _dispatch_hermes,
    "bishop_suggest": _dispatch_bishop_suggest,
    "viz_show": _dispatch_viz_show,
    "viz_select": _dispatch_viz_select,
    "viz_clear": _dispatch_viz_clear,
    "viz_input": _dispatch_viz_input,
    "viz_hover": _dispatch_viz_hover,
}


def dispatch(name: str, args: dict[str, Any] | None = None) -> str:
    args = args or {}
    fn = _DISPATCH.get(name)
    if fn is None:
        return json.dumps({"ok": False, "error": f"unknown tool {name}"})
    try:
        from hsengine.engine.webrtc_activity import pulse

        pulse(name)
    except Exception:
        pass
    return fn(args)
