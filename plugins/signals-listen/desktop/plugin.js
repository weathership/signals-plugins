// Listen page for hermes webapp and Hermes Desktop.
// The deprecated dashboard tab (dashboard/dist) is not loaded by those shells.
// Signaling stays on /api/plugins/signals-listen; media is engine-local UDP.
// Disk plugins are uncompiled ESM: no JSX, only @hermes/plugin-sdk, react,
// and react/jsx-runtime.

import { useEffect, useRef, useState } from 'react'
import { jsx, jsxs } from 'react/jsx-runtime'
import { ROUTES_AREA, SIDEBAR_NAV_AREA } from '@hermes/plugin-sdk'

const VERSION = 'listen-desktop-20261214d'
// WebRtcOffer waits on moshi before it returns SDP. The Webapp REST client
// times out at 30s unless this call raises the budget to the server's 300s.
const OFFER_TIMEOUT_MS = 300000
const POSTER = '/dashboard-plugins/signals-listen/poster.jpg'

function agendaId() {
  try {
    const u = new URL(window.location.href)
    let agenda = u.searchParams.get('agenda') || ''
    if (!agenda && u.hash) {
      const match = u.hash.match(/agenda=([^&]+)/)
      if (match) agenda = decodeURIComponent(match[1])
    }
    if (agenda) sessionStorage.setItem('agent-rtc-agenda', agenda)
    return agenda || sessionStorage.getItem('agent-rtc-agenda') || ''
  } catch (_err) {
    return ''
  }
}

function listenerTimezone() {
  try {
    return Intl.DateTimeFormat().resolvedOptions().timeZone || ''
  } catch (_err) {
    return ''
  }
}

function waitIce(pc, ms) {
  if (pc.iceGatheringState === 'complete') return Promise.resolve()
  return new Promise(resolve => {
    const timer = setTimeout(done, ms)
    function done() {
      clearTimeout(timer)
      pc.removeEventListener('icegatheringstatechange', onChange)
      resolve()
    }
    function onChange() {
      if (pc.iceGatheringState === 'complete') done()
    }
    pc.addEventListener('icegatheringstatechange', onChange)
  })
}

function messageOf(err) {
  if (!err) return 'request failed'
  if (typeof err === 'string') return err
  return err.message || String(err)
}

function ListenPage({ ctx }) {
  const videoRef = useRef(null)
  const pcRef = useRef(null)
  const sessionRef = useRef(null)
  const micRef = useRef(null)
  const audioCtxRef = useRef(null)
  const audioSinkRef = useRef(null)
  const [status, setStatus] = useState(null)
  const [statusErr, setStatusErr] = useState('')
  const [conn, setConn] = useState('idle')
  const [detail, setDetail] = useState('')
  const [source, setSource] = useState('')
  const [sendMic, setSendMic] = useState(true)
  const [sendCamera, setSendCamera] = useState(false)
  const [cameraChoices, setCameraChoices] = useState(null)
  const [reflectOn, setReflectOn] = useState(false)
  const reflectRef = useRef(null)
  const reflectWantedRef = useRef(false)
  const camRef = useRef(null)
  const videoTxRef = useRef(null)
  const [busy, setBusy] = useState(false)
  const [draft, setDraft] = useState('')
  const [sending, setSending] = useState(false)
  const [stopping, setStopping] = useState(false)
  const [lines, setLines] = useState([])
  const [sessionId, setSessionId] = useState('')
  const [roomMuted, setRoomMuted] = useState(false)
  const [textOnly, setTextOnly] = useState(false)

  function hangupLocal() {
    const sid = sessionRef.current
    sessionRef.current = null
    if (micRef.current) {
      micRef.current.getTracks().forEach(track => track.stop())
      micRef.current = null
    }
    if (camRef.current) {
      camRef.current.getTracks().forEach(track => track.stop())
      camRef.current = null
    }
    videoTxRef.current = null
    setSendCamera(false)
    setCameraChoices(null)
    setReflectOn(false)
    reflectWantedRef.current = false
    reflectRef.current = null
    if (audioSinkRef.current) {
      try { audioSinkRef.current.disconnect() } catch (_err) { /* already gone */ }
      audioSinkRef.current = null
    }
    if (pcRef.current) {
      try { pcRef.current.close() } catch (_err) { /* already closed */ }
      pcRef.current = null
    }
    if (videoRef.current) videoRef.current.srcObject = null
    if (sid) {
      ctx.rest('/hangup', { method: 'POST', body: { session_id: sid } }).catch(() => {})
    }
  }

  useEffect(() => {
    let cancelled = false
    ctx.rest('/status').then(data => {
      if (!cancelled) {
        setStatus(data)
        setStatusErr('')
      }
    }).catch(err => {
      if (!cancelled) setStatusErr(messageOf(err))
    })
    return () => {
      cancelled = true
      hangupLocal()
    }
  }, [])

  function attachTrack(track) {
    const el = videoRef.current
    if (!el || !track) return
    let stream = el.srcObject
    if (!(stream instanceof MediaStream)) {
      stream = new MediaStream()
      el.srcObject = stream
    }
    if (!stream.getTracks().some(item => item.id === track.id)) stream.addTrack(track)
    el.volume = 1
    el.muted = textOnly
    const played = el.play()
    function playViaContext() {
      if (textOnly || track.kind !== 'audio' || !audioCtxRef.current) return
      try {
        const audio = audioCtxRef.current
        if (audio.state === 'suspended' && audio.resume) audio.resume()
        el.muted = true
        if (audioSinkRef.current) {
          try { audioSinkRef.current.disconnect() } catch (_err) { /* already gone */ }
        }
        const src = audio.createMediaStreamSource(new MediaStream([track]))
        src.connect(audio.destination)
        audioSinkRef.current = src
        setDetail(`${VERSION} · audio via context`)
      } catch (err) {
        el.muted = false
        setDetail(`${VERSION} · audio track (${messageOf(err)})`)
      }
    }
    if (played && played.then) {
      played.then(() => setDetail(`${VERSION} · audio element`)).catch(playViaContext)
    } else if (!played) {
      playViaContext()
    }
  }

  async function connect() {
    if (busy || pcRef.current) return
    setBusy(true)
    setConn('connecting')
    setDetail(VERSION)
    try {
      let mic = null
      if (sendMic) {
        if (!window.isSecureContext) {
          throw new Error(`page is not a secure context — the mic stays closed (${window.location.origin})`)
        }
        try {
          mic = await navigator.mediaDevices.getUserMedia({
            audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true },
            video: false
          })
        } catch (_strict) {
          mic = await navigator.mediaDevices.getUserMedia({ audio: true, video: false })
        }
      }
      const AudioCtx = window.AudioContext || window.webkitAudioContext
      if (AudioCtx) {
        audioCtxRef.current = new AudioCtx()
        if (audioCtxRef.current.resume) audioCtxRef.current.resume()
      }
      const pc = new RTCPeerConnection({ iceServers: [{ urls: 'stun:stun.l.google.com:19302' }] })
      pcRef.current = pc
      const reflectCh = pc.createDataChannel('reflect')
      reflectRef.current = reflectCh
      reflectCh.onopen = () => {
        if (reflectWantedRef.current) {
          try { reflectCh.send(JSON.stringify({ on: true })) } catch (_err) { /* channel closed */ }
        }
      }
      pc.ondatachannel = event => {
        const channel = event.channel
        if (!channel || channel.label !== 'instructions') return
        channel.onmessage = message => {
          let text = ''
          try { text = (JSON.parse(message.data) || {}).text || '' } catch (_err) { text = String(message.data || '') }
          if (text) setLines(prev => prev.concat([{ role: 'system', text: `to the performance: ${text}` }]))
        }
      }
      const camTrack = camRef.current && camRef.current.getVideoTracks()[0]
      if (camTrack) {
        const sender = pc.addTrack(camTrack, camRef.current)
        videoTxRef.current = pc.getTransceivers().find(item => item.sender === sender) || null
      } else {
        videoTxRef.current = pc.addTransceiver('video', { direction: 'sendrecv' })
      }
      if (mic) {
        micRef.current = mic
        const tracks = mic.getAudioTracks()
        if (!tracks.length) throw new Error('no audio tracks')
        tracks.forEach(track => {
          track.enabled = !roomMuted
          pc.addTrack(track, mic)
        })
        setDetail(`${VERSION} · mic ${tracks[0].readyState} · ${tracks[0].label || 'default'}`)
      } else {
        pc.addTransceiver('audio', { direction: 'recvonly' })
        setDetail(`${VERSION} · mic off — type below to reply`)
      }
      pc.ontrack = ev => attachTrack(ev.track)
      pc.onconnectionstatechange = () => setConn(pc.connectionState || 'unknown')
      const offer = await pc.createOffer()
      await pc.setLocalDescription(offer)
      await waitIce(pc, 4000)
      const answer = await ctx.rest('/offer', {
        method: 'POST',
        timeoutMs: OFFER_TIMEOUT_MS,
        body: {
          sdp: pc.localDescription.sdp,
          type: pc.localDescription.type,
          agenda: agendaId(),
          timezone: listenerTimezone()
        }
      })
      await pc.setRemoteDescription({ sdp: answer.sdp, type: answer.type || 'answer' })
      pc.getReceivers().forEach(receiver => attachTrack(receiver.track))
      sessionRef.current = answer.session_id || null
      setSessionId(answer.session_id || '')
      setSource(answer.source || '')
      setLines([])
      setConn(pc.connectionState === 'connected' ? 'connected' : 'connecting')
    } catch (err) {
      setConn('failed')
      setDetail(messageOf(err))
      hangupLocal()
    } finally {
      setBusy(false)
    }
  }

  function disconnect() {
    hangupLocal()
    setConn('idle')
    setSource('')
    setDraft('')
    setSessionId('')
  }

  async function sendText() {
    const sid = sessionRef.current
    const text = (draft || '').trim()
    if (!sid || !text || sending) return
    setSending(true)
    try {
      await ctx.rest('/say', { method: 'POST', body: { session_id: sid, text } })
      setLines(prev => prev.concat([{ role: 'you', text }]))
      setDraft('')
    } catch (err) {
      setDetail(`say: ${messageOf(err)}`)
    } finally {
      setSending(false)
    }
  }

  async function stopSpeaking() {
    const sid = sessionRef.current
    if (!sid || stopping) return
    setStopping(true)
    try {
      const reply = await ctx.rest('/stop', { method: 'POST', body: { session_id: sid } })
      const dropped = (reply && reply.dropped_samples) || 0
      setDetail(`${VERSION} · stopped (${dropped} samples dropped)`)
      setLines(prev => prev.concat([{ role: 'system', text: 'stopped speaking' }]))
    } catch (err) {
      setDetail(`stop: ${messageOf(err)}`)
    } finally {
      setStopping(false)
    }
  }

  function toggleRoomMute() {
    const next = !roomMuted
    setRoomMuted(next)
    const mic = micRef.current
    if (mic && mic.getAudioTracks) {
      mic.getAudioTracks().forEach(track => { track.enabled = !next })
    }
    const pc = pcRef.current
    if (pc && pc.getSenders) {
      pc.getSenders().forEach(sender => {
        if (sender && sender.track && sender.track.kind === 'audio') sender.track.enabled = !next
      })
    }
  }

  function toggleReflect() {
    const next = !reflectWantedRef.current
    reflectWantedRef.current = next
    setReflectOn(next)
    const channel = reflectRef.current
    if (channel && channel.readyState === 'open') {
      try { channel.send(JSON.stringify({ on: next })) } catch (_err) { /* channel closed */ }
    }
    setDetail(`${VERSION} · reflect ${next ? 'on' : 'off'}`)
  }

  function stopCamera() {
    if (camRef.current) {
      camRef.current.getTracks().forEach(track => track.stop())
      camRef.current = null
    }
    setSendCamera(false)
    setCameraChoices(null)
    const off = videoTxRef.current
    if (off && off.sender && off.sender.replaceTrack) {
      off.sender.replaceTrack(null).catch(() => {})
    }
  }

  async function videoInputs() {
    const devices = await navigator.mediaDevices.enumerateDevices()
    return devices.filter(device => device.kind === 'videoinput')
  }

  async function openCamera(deviceId, held) {
    let cam = held
    if (!cam) {
      const video = { width: { ideal: 640 }, height: { ideal: 360 } }
      if (deviceId) video.deviceId = { exact: deviceId }
      cam = await navigator.mediaDevices.getUserMedia({ audio: false, video })
    }
    const track = cam.getVideoTracks()[0]
    if (!track) throw new Error('no camera track')
    if (camRef.current && camRef.current !== cam) {
      camRef.current.getTracks().forEach(item => item.stop())
    }
    camRef.current = cam
    setSendCamera(true)
    setCameraChoices(null)
    const tx = videoTxRef.current
    if (tx && tx.sender && tx.sender.replaceTrack) {
      await tx.sender.replaceTrack(track)
    }
    setDetail(`${VERSION} · camera ${track.label || 'default'}`)
  }

  async function toggleCamera() {
    if (camRef.current) {
      stopCamera()
      setDetail(`${VERSION} · camera off`)
      return
    }
    if (cameraChoices) {
      setCameraChoices(null)
      return
    }
    if (!window.isSecureContext) {
      setDetail(`${VERSION} · camera needs a secure context (${window.location.origin})`)
      return
    }
    try {
      let devices = await videoInputs()
      let held = null
      if (!devices.length || devices.some(device => !device.label)) {
        held = await navigator.mediaDevices.getUserMedia({ audio: false, video: true })
        devices = await videoInputs()
      }
      if (devices.length > 1) {
        if (held) held.getTracks().forEach(track => track.stop())
        setCameraChoices(devices.map((device, index) => ({
          id: device.deviceId,
          label: device.label || `Camera ${index + 1}`
        })))
        setDetail(`${VERSION} · choose a camera`)
        return
      }
      await openCamera(devices[0] && devices[0].deviceId, held)
    } catch (err) {
      setDetail(`camera ${messageOf(err)}`)
    }
  }

  function toggleTextOnly() {
    const next = !textOnly
    setTextOnly(next)
    const el = videoRef.current
    if (el) el.muted = next
    if (next && audioSinkRef.current) {
      try { audioSinkRef.current.disconnect() } catch (_err) { /* already gone */ }
      audioSinkRef.current = null
    }
  }

  const webrtcReady = Boolean(status && status.webrtc)
  const live = busy || conn === 'connecting' || conn === 'connected'
  const onCall = Boolean(sessionId)
  const agenda = agendaId()
  const button = 'rounded border border-(--ui-border) px-3 py-1 text-sm disabled:opacity-40'

  return jsxs('div', {
    className: 'flex h-full min-h-0 flex-col gap-3 overflow-auto p-4 text-sm',
    children: [
      jsxs('div', {
        children: [
          jsx('h1', { className: 'text-base font-medium', children: agenda ? 'Listen · session' : 'Listen' }),
          jsx('p', {
            className: 'text-(--ui-text-tertiary)',
            children: agenda ? `${VERSION} · ${agenda}` : VERSION
          })
        ]
      }),
      jsxs('div', {
        className: 'flex flex-wrap items-center gap-2',
        children: [
          jsx('span', { children: conn }),
          status ? jsx('span', { children: status.webrtc ? 'engine webrtc' : 'engine up, no webrtc' }) : null,
          status && status.stt ? jsx('span', { children: 'captions' }) : null,
          statusErr ? jsx('span', { className: 'text-(--ui-text-tertiary)', children: statusErr }) : null
        ]
      }),
      jsxs('label', {
        className: 'flex items-center gap-2',
        children: [
          jsx('input', {
            type: 'checkbox',
            checked: sendMic,
            onChange: event => setSendMic(Boolean(event.target && event.target.checked))
          }),
          'send mic for captions (Kyutai STT)'
        ]
      }),
      jsxs('div', {
        className: 'flex flex-wrap gap-2',
        children: [
          jsx('button', {
            type: 'button',
            className: button,
            onClick: connect,
            disabled: live || !webrtcReady,
            children: busy ? 'Negotiating…' : 'Connect'
          }),
          jsx('button', {
            type: 'button',
            className: button,
            onClick: disconnect,
            disabled: !live && conn === 'idle',
            children: 'Disconnect'
          }),
          jsx('button', {
            type: 'button',
            className: button,
            onClick: toggleRoomMute,
            'aria-pressed': roomMuted ? 'true' : 'false',
            children: roomMuted ? 'Muted' : 'Mute'
          }),
          jsx('button', {
            type: 'button',
            className: button,
            onClick: toggleTextOnly,
            'aria-pressed': textOnly ? 'true' : 'false',
            children: textOnly ? 'Silenced' : 'Silence'
          }),
          jsx('button', {
            type: 'button',
            className: button,
            onClick: toggleCamera,
            'aria-pressed': sendCamera ? 'true' : 'false',
            children: 'Camera'
          }),
          jsx('button', {
            type: 'button',
            className: button,
            onClick: toggleReflect,
            'aria-pressed': reflectOn ? 'true' : 'false',
            children: 'Reflect'
          }),
          ...(cameraChoices || []).map(cam => jsx('button', {
            type: 'button',
            className: button,
            onClick: () => {
              openCamera(cam.id).catch(err => setDetail(`camera ${messageOf(err)}`))
            },
            children: cam.label
          }, cam.id))
        ]
      }),
      jsx('p', {
        className: 'text-(--ui-text-tertiary)',
        children: 'Mute keeps local talk off the mic. Silence cuts incoming audio. Either can be set before Connect. Open this page on HTTPS or 127.0.0.1 so the mic is allowed.'
      }),
      detail ? jsx('p', { className: 'text-(--ui-text-tertiary)', children: detail }) : null,
      jsx('video', {
        ref: videoRef,
        autoPlay: true,
        playsInline: true,
        controls: true,
        poster: POSTER,
        className: 'w-full max-h-[70vh] bg-black'
      }),
      source ? jsx('p', { className: 'text-(--ui-text-tertiary)', children: `source ${source}` }) : null,
      lines.length
        ? jsx('ul', {
          className: 'max-h-32 overflow-auto',
          children: lines.slice(-8).map((line, index) => jsx('li', {
            children: line.role === 'you' ? `You: ${line.text}` : line.text
          }, String(index)))
        })
        : null,
      jsx('textarea', {
        className: 'min-h-16 w-full rounded border border-(--ui-border) bg-transparent p-2',
        rows: 2,
        value: draft,
        placeholder: onCall ? 'Type a message to the agent' : 'Connect first, then type here',
        disabled: !onCall || sending,
        'aria-label': 'Message to the agent',
        onChange: event => setDraft(event.target.value),
        onKeyDown: event => {
          if (event.key === 'Enter' && !event.shiftKey) {
            event.preventDefault()
            sendText()
          }
        }
      }),
      jsxs('div', {
        className: 'flex gap-2',
        children: [
          jsx('button', {
            type: 'button',
            className: button,
            onClick: sendText,
            disabled: !onCall || sending || !(draft || '').trim(),
            children: sending ? 'Sending…' : 'Send'
          }),
          jsx('button', {
            type: 'button',
            className: button,
            onClick: stopSpeaking,
            disabled: !onCall || stopping,
            children: stopping ? 'Stopping…' : 'Stop'
          })
        ]
      })
    ]
  })
}

export default {
  id: 'signals-listen',
  name: 'Listen',
  description: 'AgentRTC: browser peer for the Hermes engine WebRTC call.',
  register(ctx) {
    ctx.registerMany([
      {
        id: 'page',
        area: ROUTES_AREA,
        title: 'Listen',
        data: { path: '/listen' },
        render: () => jsx(ListenPage, { ctx })
      },
      {
        id: 'nav',
        area: SIDEBAR_NAV_AREA,
        data: { path: '/listen', label: 'Listen', codicon: 'radio-tower' }
      }
    ])
  }
}
