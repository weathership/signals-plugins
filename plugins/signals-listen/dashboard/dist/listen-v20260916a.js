(function () {
  "use strict";

  const SDK = window.__HERMES_PLUGIN_SDK__;
  if (!SDK || !window.__HERMES_PLUGINS__) return;

  const React = SDK.React;
  const { useState, useEffect, useRef } = SDK.hooks;
  const C = SDK.components;
  const API = "/api/plugins/signals-listen";
  const POSTER = "/dashboard-plugins/signals-listen/poster.jpg";
  const JS_VERSION = "listen-js-20261214e";

  function h(type, props) {
    const children = Array.prototype.slice.call(arguments, 2);
    return React.createElement.apply(React, [type, props].concat(children));
  }

  function stashAgenda() {
    try {
      var u = new URL(window.location.href);
      var a = u.searchParams.get("agenda") || "";
      if (!a && u.hash) {
        var hm = u.hash.match(/agenda=([^&]+)/);
        if (hm) a = decodeURIComponent(hm[1].replace(/\+/g, " "));
      }
      if (a) sessionStorage.setItem("agent-rtc-agenda", a);
    } catch (_e) {}
  }
  stashAgenda();
  function listenerTimezone() {
    try {
      return Intl.DateTimeFormat().resolvedOptions().timeZone || "";
    } catch (_e) {
      return "";
    }
  }
  function agendaId() {
    try {
      var u = new URL(window.location.href);
      var a = u.searchParams.get("agenda") || "";
      if (!a && u.hash) {
        var hm = u.hash.match(/agenda=([^&]+)/);
        if (hm) a = decodeURIComponent(hm[1].replace(/\+/g, " "));
      }
      if (a) {
        sessionStorage.setItem("agent-rtc-agenda", a);
        return a;
      }
      return sessionStorage.getItem("agent-rtc-agenda") || "";
    } catch (_e) {
      return "";
    }
  }

  function waitIce(pc, ms) {
    if (pc.iceGatheringState === "complete") return Promise.resolve();
    return new Promise(function (resolve) {
      const t = setTimeout(resolve, ms);
      pc.addEventListener("icegatheringstatechange", function onChange() {
        if (pc.iceGatheringState === "complete") {
          pc.removeEventListener("icegatheringstatechange", onChange);
          clearTimeout(t);
          resolve();
        }
      });
    });
  }

  (function bounceHttpListen() {
    var dest = window.__HERMES_LISTEN_URL__;
    if (!dest || window.isSecureContext) return;
    try {
      var u = new URL(dest);
      u.search = window.location.search;
      u.hash = window.location.hash;
      window.location.replace(u.toString());
    } catch (_e) {}
  })();

  function ListenPage() {
    const videoRef = useRef(null);
    const pcRef = useRef(null);
    const sessionRef = useRef(null);
    const micRef = useRef(null);
    const audioCtxRef = useRef(null);
    const audioSinkRef = useRef(null);
    const [status, setStatus] = useState(null);
    const [statusErr, setStatusErr] = useState("");
    const [conn, setConn] = useState("idle");
    const [detail, setDetail] = useState("");
    const [source, setSource] = useState("");
    const [sendMic, setSendMic] = useState(true);
    const [sendCamera, setSendCamera] = useState(false);
    const [cameraChoices, setCameraChoices] = useState(null);
    const [reflectOn, setReflectOn] = useState(false);
    const reflectRef = useRef(null);
    const reflectWantedRef = useRef(false);
    const camRef = useRef(null);
    const videoTxRef = useRef(null);
    const [busy, setBusy] = useState(false);
    const [draft, setDraft] = useState("");
    const [sending, setSending] = useState(false);
    const [stopping, setStopping] = useState(false);
    const [lines, setLines] = useState([]);
    const [sessionId, setSessionId] = useState("");
    const [roomMuted, setRoomMuted] = useState(false);
    const [textOnly, setTextOnly] = useState(false);

    useEffect(function () {
      let cancelled = false;
      SDK.fetchJSON(API + "/status")
        .then(function (data) {
          if (!cancelled) {
            setStatus(data);
            setStatusErr("");
          }
        })
        .catch(function (err) {
          if (!cancelled) setStatusErr(String(err && err.message ? err.message : err));
        });
      return function () {
        cancelled = true;
        hangupLocal();
      };
    }, []);

    async function connect() {
      if (busy || pcRef.current) return;
      setBusy(true);
      setConn("connecting");
      setDetail(JS_VERSION);
      try {
        // Mic first, on the Connect click. Echo cancellation stays on so the
        // speaker doesn't walk back in as the user. channelCount constraints
        // fail OverconstrainedError with no prompt, so those stay off.
        let mic = null;
        if (sendMic) {
          try {
            if (!window.isSecureContext) {
              throw new Error("page is not HTTPS — Chrome will not open the mic");
            }
            try {
              mic = await navigator.mediaDevices.getUserMedia({
                audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true },
                video: false,
              });
            } catch (_strict) {
              mic = await navigator.mediaDevices.getUserMedia({ audio: true, video: false });
            }
          } catch (micErr) {
            const name = (micErr && micErr.name) || "Error";
            const msg = (micErr && micErr.message) || String(micErr);
            hangupLocal();
            setConn("idle");
            setDetail("mic " + name + ": " + msg + " (origin " + location.origin + ")");
            setBusy(false);
            return;
          }
        }
        const AC = window.AudioContext || window.webkitAudioContext;
        if (AC) {
          audioCtxRef.current = new AC();
          if (audioCtxRef.current.resume) audioCtxRef.current.resume();
        }
        const pc = new RTCPeerConnection({
          iceServers: [{ urls: "stun:stun.l.google.com:19302" }],
        });
        pcRef.current = pc;
        var reflectCh = pc.createDataChannel("reflect");
        reflectRef.current = reflectCh;
        reflectCh.onopen = function () {
          if (reflectWantedRef.current) {
            try { reflectCh.send(JSON.stringify({ on: true })); } catch (_e) {}
          }
        };
        pc.ondatachannel = function (ev) {
          if (!ev.channel || ev.channel.label !== "instructions") return;
          ev.channel.onmessage = function (msg) {
            var text = "";
            try { text = (JSON.parse(msg.data) || {}).text || ""; } catch (_e) { text = String(msg.data || ""); }
            if (!text) return;
            setLines(function (prev) { return prev.concat([{ role: "system", text: "to the performance: " + text }]); });
          };
        };
        var camTrack = camRef.current && camRef.current.getVideoTracks()[0];
        if (camTrack) {
          var sender = pc.addTrack(camTrack, camRef.current);
          videoTxRef.current = pc.getTransceivers().filter(function (t) { return t.sender === sender; })[0] || null;
        } else {
          videoTxRef.current = pc.addTransceiver("video", { direction: "sendrecv" });
        }
        if (mic) {
          micRef.current = mic;
          const tracks = mic.getAudioTracks();
          if (!tracks.length) throw new Error("no audio tracks");
          tracks.forEach(function (t) {
            t.enabled = !roomMuted;
            if (!roomMuted && t.muted) {
              try { t.enabled = true; } catch (_e) {}
            }
            pc.addTrack(t, mic);
          });
          const label = tracks[0].label || "default";
          const live = tracks[0].readyState;
          setDetail(JS_VERSION + " · mic " + live + " · " + label);
        } else {
          pc.addTransceiver("audio", { direction: "recvonly" });
          setDetail(JS_VERSION + " · mic off — type below to reply");
        }
        function attachTrack(track) {
          const el = videoRef.current;
          if (!el || !track) return;
          let ms = el.srcObject;
          if (!(ms instanceof MediaStream)) {
            ms = new MediaStream();
            el.srcObject = ms;
          }
          if (!ms.getTracks().some(function (t) { return t.id === track.id; })) {
            ms.addTrack(track);
          }
          el.defaultMuted = false;
          el.volume = 1;
          el.muted = !!textOnly;
          const p = el.play();
          // One speaker path. The element and AudioContext.destination on the
          // same track play the voice twice; Chrome's echo canceller then pumps
          // the level (speech, silence, speech).
          function playViaContext() {
            if (textOnly) return;
            if (track.kind !== "audio" || !audioCtxRef.current) return;
            try {
              const ctx = audioCtxRef.current;
              if (ctx.state === "suspended" && ctx.resume) ctx.resume();
              el.muted = true;
              if (audioSinkRef.current) {
                try { audioSinkRef.current.disconnect(); } catch (_d) {}
              }
              const src = ctx.createMediaStreamSource(new MediaStream([track]));
              src.connect(ctx.destination);
              audioSinkRef.current = src;
              setDetail(JS_VERSION + " · audio via context");
            } catch (e) {
              el.muted = false;
              setDetail(JS_VERSION + " · audio track (ctx " + e + ")");
            }
          }
          if (p && p.then) {
            p.then(function () {
              setDetail(JS_VERSION + " · audio element");
            }).catch(playViaContext);
          } else if (!p) {
            playViaContext();
          }
        }
        pc.ontrack = function (ev) {
          attachTrack(ev.track);
        };
        pc.onconnectionstatechange = function () {
          setConn(pc.connectionState || "unknown");
        };
        const offer = await pc.createOffer();
        await pc.setLocalDescription(offer);
        await waitIce(pc, 4000);
        const answer = await SDK.fetchJSON(API + "/offer", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            sdp: pc.localDescription.sdp,
            type: pc.localDescription.type,
            agenda: agendaId(),
            timezone: listenerTimezone(),
          }),
        });
        await pc.setRemoteDescription({ sdp: answer.sdp, type: answer.type || "answer" });
        pc.getReceivers().forEach(function (r) { attachTrack(r.track); });
        sessionRef.current = answer.session_id || null;
        setSessionId(answer.session_id || "");
        setSource(answer.source || "");
        setLines([]);
        setConn(pc.connectionState === "connected" ? "connected" : "connecting");
        SDK.fetchJSON(API + "/status")
          .then(function (data) { setStatus(data); })
          .catch(function () {});
      } catch (err) {
        setConn("failed");
        setDetail(String(err && err.message ? err.message : err));
        hangupLocal();
      } finally {
        setBusy(false);
      }
    }

    function hangupLocal() {
      const sid = sessionRef.current;
      sessionRef.current = null;
      if (micRef.current) {
        micRef.current.getTracks().forEach(function (t) { t.stop(); });
        micRef.current = null;
      }
      if (camRef.current) {
        camRef.current.getTracks().forEach(function (t) { t.stop(); });
        camRef.current = null;
      }
      videoTxRef.current = null;
      setSendCamera(false);
      setCameraChoices(null);
      setReflectOn(false);
      reflectWantedRef.current = false;
      reflectRef.current = null;
      if (pcRef.current) {
        try { pcRef.current.close(); } catch (_e) {}
        pcRef.current = null;
      }
      if (videoRef.current) videoRef.current.srcObject = null;
      if (sid) {
        SDK.fetchJSON(API + "/hangup", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ session_id: sid }),
        }).catch(function () {});
      }
    }

    function disconnect() {
      hangupLocal();
      setConn("idle");
      setSource("");
      setDraft("");
      setSessionId("");
    }

    async function sendText() {
      const sid = sessionRef.current;
      const text = (draft || "").trim();
      if (!sid || !text || sending) return;
      setSending(true);
      try {
        await SDK.fetchJSON(API + "/say", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ session_id: sid, text: text }),
        });
        setLines(function (prev) {
          return prev.concat([{ role: "you", text: text }]);
        });
        setDraft("");
      } catch (err) {
        setDetail("say: " + String(err && err.message ? err.message : err));
      } finally {
        setSending(false);
      }
    }

    async function stopSpeaking() {
      const sid = sessionRef.current;
      if (!sid || stopping) return;
      setStopping(true);
      try {
        const r = await SDK.fetchJSON(API + "/stop", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ session_id: sid }),
        });
        const dropped = (r && r.dropped_samples) || 0;
        setDetail(JS_VERSION + " · stopped (" + dropped + " samples dropped)");
        setLines(function (prev) {
          return prev.concat([{ role: "system", text: "stopped speaking" }]);
        });
      } catch (err) {
        setDetail("stop: " + String(err && err.message ? err.message : err));
      } finally {
        setStopping(false);
      }
    }

    function toggleRoomMute() {
      const next = !roomMuted;
      setRoomMuted(next);
      const mic = micRef.current;
      if (mic && mic.getAudioTracks) {
        mic.getAudioTracks().forEach(function (t) { t.enabled = !next; });
      }
      // The sender may hold the same track. Disable that too, or mute is
      // only a local flag and Moshi still hears the room.
      const pc = pcRef.current;
      if (pc && pc.getSenders) {
        pc.getSenders().forEach(function (s) {
          if (s && s.track && s.track.kind === "audio") s.track.enabled = !next;
        });
      }
      setDetail(next
        ? JS_VERSION + (sessionRef.current
          ? " · room muted — the mic is not sent"
          : " · mute on — the mic will not be sent")
        : JS_VERSION + (sessionRef.current ? " · mic live" : " · mute off"));
    }

    function toggleReflect() {
      var next = !reflectWantedRef.current;
      reflectWantedRef.current = next;
      setReflectOn(next);
      var ch = reflectRef.current;
      if (ch && ch.readyState === "open") {
        try { ch.send(JSON.stringify({ on: next })); } catch (_e) {}
      }
      setDetail(JS_VERSION + (next ? " · reflect on" : " · reflect off"));
    }

    function stopCamera() {
      if (camRef.current) {
        camRef.current.getTracks().forEach(function (t) { t.stop(); });
        camRef.current = null;
      }
      setSendCamera(false);
      setCameraChoices(null);
      var off = videoTxRef.current;
      if (off && off.sender && off.sender.replaceTrack) {
        off.sender.replaceTrack(null).catch(function () {});
      }
    }

    async function videoInputs() {
      var devices = await navigator.mediaDevices.enumerateDevices();
      return devices.filter(function (d) { return d.kind === "videoinput"; });
    }

    async function openCamera(deviceId, held) {
      var cam = held;
      if (!cam) {
        var video = { width: { ideal: 640 }, height: { ideal: 360 } };
        if (deviceId) video.deviceId = { exact: deviceId };
        cam = await navigator.mediaDevices.getUserMedia({ audio: false, video: video });
      }
      var track = cam.getVideoTracks()[0];
      if (!track) throw new Error("no camera track");
      if (camRef.current && camRef.current !== cam) {
        camRef.current.getTracks().forEach(function (t) { t.stop(); });
      }
      camRef.current = cam;
      setSendCamera(true);
      setCameraChoices(null);
      var tx = videoTxRef.current;
      if (tx && tx.sender && tx.sender.replaceTrack) {
        await tx.sender.replaceTrack(track);
      }
      setDetail(JS_VERSION + " · camera " + (track.label || "default"));
    }

    async function toggleCamera() {
      if (camRef.current) {
        stopCamera();
        setDetail(JS_VERSION + " · camera off");
        return;
      }
      if (cameraChoices) {
        setCameraChoices(null);
        return;
      }
      if (!window.isSecureContext) {
        setDetail(JS_VERSION + " · camera needs HTTPS");
        return;
      }
      try {
        var devices = await videoInputs();
        var held = null;
        if (!devices.length || devices.some(function (d) { return !d.label; })) {
          held = await navigator.mediaDevices.getUserMedia({ audio: false, video: true });
          devices = await videoInputs();
        }
        if (devices.length > 1) {
          if (held) held.getTracks().forEach(function (t) { t.stop(); });
          setCameraChoices(devices.map(function (d, i) {
            return { id: d.deviceId, label: d.label || ("Camera " + (i + 1)) };
          }));
          setDetail(JS_VERSION + " · choose a camera");
          return;
        }
        await openCamera(devices[0] && devices[0].deviceId, held);
      } catch (err) {
        setDetail("camera " + ((err && err.name) || "Error") + ": " + ((err && err.message) || err));
      }
    }

    function toggleTextOnly() {
      const next = !textOnly;
      setTextOnly(next);
      const el = videoRef.current;
      if (el) el.muted = next;
      if (next && audioSinkRef.current) {
        try { audioSinkRef.current.disconnect(); } catch (_d) {}
        audioSinkRef.current = null;
      }
      setDetail(next
        ? JS_VERSION + (sessionRef.current
          ? " · incoming audio is off — words stay on the video"
          : " · silence on — incoming audio will stay off")
        : JS_VERSION + (sessionRef.current ? " · hearing audio" : " · silence off"));
    }

    function onDraftKey(e) {
      if (!e) return;
      if (e.key === "Enter" && !e.shiftKey) {
        e.preventDefault();
        sendText();
      }
    }

    function toggleControl(label, pressed, onClick, enabled) {
      // Native button: the dashboard Button is a momentary press and does
      // not keep aria-pressed on the DOM, so the latch never showed.
      return h("button", {
        type: "button",
        className: "signals-listen-toggle",
        onClick: onClick,
        disabled: !enabled,
        "aria-pressed": pressed ? "true" : "false",
      },
        h("span", { className: "signals-listen-toggle-mark", "aria-hidden": "true" }),
        label,
      );
    }

    const webrtcReady = status && status.webrtc;
    const live = busy || conn === "connecting" || conn === "connected";
    const onCall = !!sessionId;
    const Card = C.Card || "div";
    const CardHeader = C.CardHeader || "div";
    const CardTitle = C.CardTitle || "h2";
    const CardContent = C.CardContent || "div";
    const Button = C.Button || "button";
    const Badge = C.Badge || "span";
    const Checkbox = C.Checkbox || "input";

    return h("div", { className: "signals-listen space-y-4" },
      h(Card, null,
        h(CardHeader, null,
          h(CardTitle, null, agendaId() ? "Listen · session" : "Listen"),
          h("p", { className: "text-sm text-muted-foreground" }, JS_VERSION + (agendaId() ? " · " + agendaId() : "")),
        ),
        h(CardContent, null,
          h("div", { className: "signals-listen-row" },
            h(Badge, null, conn),
            status ? h(Badge, null, status.webrtc ? "engine webrtc" : "engine up, no webrtc") : null,
            status && status.stt ? h(Badge, null, "captions") : null,
            statusErr ? h("span", { className: "signals-listen-status" }, statusErr) : null,
          ),
          h("div", { className: "signals-listen-row" },
            h("label", { className: "text-sm", style: { display: "flex", gap: "0.4rem", alignItems: "center" } },
              h("input", {
                type: "checkbox",
                checked: sendMic,
                onChange: function (e) { setSendMic(!!(e.target && e.target.checked)); },
              }),
              "send mic for captions (Kyutai STT)",
            ),
          ),
          h("div", { className: "signals-listen-row" },
            h(Button, {
              onClick: connect,
              disabled: live || !webrtcReady,
            }, busy ? "Negotiating…" : (live ? "Connected" : "Connect")),
            h(Button, { onClick: disconnect, disabled: !live && conn === "idle" }, "Disconnect"),
            toggleControl("Mute", roomMuted, toggleRoomMute, true),
            toggleControl("Silence", textOnly, toggleTextOnly, true),
            toggleControl("Camera", sendCamera, toggleCamera, true),
            toggleControl("Reflect", reflectOn, toggleReflect, true),
          ),
          cameraChoices ? h("div", { className: "signals-listen-row" },
            cameraChoices.map(function (cam) {
              return h("button", {
                type: "button",
                key: cam.id,
                className: "signals-listen-toggle",
                onClick: function () {
                  openCamera(cam.id).catch(function (err) {
                    setDetail("camera " + ((err && err.name) || "Error") + ": " + ((err && err.message) || err));
                  });
                },
              }, cam.label);
            })
          ) : null,
          h("p", { className: "signals-listen-status" },
            "Mute keeps local talk off the mic. Silence cuts incoming audio; words stay on the picture. Either can be set before Connect."
          ),
          h("p", { className: "signals-listen-status" }, detail),
          h("video", {
            ref: videoRef,
            autoPlay: true,
            playsInline: true,
            controls: true,
            poster: POSTER,
          }),
          source ? h("p", { className: "signals-listen-source" }, "source " + source) : null,
          h("div", { className: "signals-listen-composer" },
            lines.length ? h("ul", { className: "signals-listen-log", "aria-live": "polite" },
              lines.slice(-8).map(function (line, i) {
                return h("li", { key: i, className: "signals-listen-log-" + line.role },
                  line.role === "you" ? "You: " : "",
                  line.text
                );
              })
            ) : null,
            h("textarea", {
              className: "signals-listen-input",
              rows: 2,
              value: draft,
              placeholder: onCall ? "Type a message to the agent" : "Connect first, then type here",
              disabled: !onCall || sending,
              onChange: function (e) { setDraft(e.target.value); },
              onKeyDown: onDraftKey,
              "aria-label": "Message to the agent",
            }),
            h("div", { className: "signals-listen-row" },
              h(Button, {
                onClick: sendText,
                disabled: !onCall || sending || !(draft || "").trim(),
              }, sending ? "Sending…" : "Send"),
              h(Button, {
                onClick: stopSpeaking,
                disabled: !onCall || stopping,
                variant: "destructive",
              }, stopping ? "Stopping…" : "Stop"),
            ),
            h("p", { className: "signals-listen-status" },
              "Enter sends · Shift+Enter for a new line · Stop cuts the agent mid-sentence"
            ),
          ),
        ),
      ),
    );
  }

  window.__HERMES_PLUGINS__.register("signals-listen", ListenPage);
})();
