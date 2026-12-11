import React, { useEffect, useLayoutEffect, useRef, useState } from 'react'
import { createRoot } from 'react-dom/client'
import {
  LiveKitRoom, RoomAudioRenderer, StartAudio, useLocalParticipant,
  useTranscriptions, useVoiceAssistant,
} from '@livekit/components-react'
import {
  Activity, ArrowUpRight, CalendarDays, Check, Headphones,
  House, MapPin, Mic, MicOff, Phone, PhoneOff, Radio,
} from 'lucide-react'
import './app.css'

const headers = { 'X-Demo-Action': 'roofing-demo' }
const lead = { name: 'Alex Morgan', request: 'Roofing estimate', zip_code: '78704' }
const labels = {
  lead_received: 'Sample lead received',
  availability: 'Calendar checked',
  offer_ready: 'Estimate offered',
  booked: 'Booking saved',
  slot_unavailable: 'Slot unavailable',
  stale_offer: 'Offer replaced',
  needs_confirmation: 'Confirmation required',
  outside_service_area: 'Outside service area',
  invalid_details: 'Details need review',
  already_booked: 'Estimate already booked',
}

function describe(event) {
  const { kind, data } = event
  if (kind === 'availability') return `${data.slots.length} open times`
  if (kind === 'offer_ready' || kind === 'booked') return data.label
  if (kind === 'lead_received') return data.request
  return null
}

async function loadSnapshot(id) {
  const response = await fetch(`/api/sessions/${id}`, { cache: 'no-store' })
  if (!response.ok) throw new Error('Could not read the booking result.')
  return response.json()
}

function Transcript({ lines }) {
  if (!lines.length) {
    return <p className="placeholder">The transcript will appear when the conversation starts.</p>
  }
  return (
    <ol className="transcript" aria-label="Call transcript">
      {lines.map(({ id, text, homeowner }) => (
        <li key={id} className={homeowner ? 'homeowner' : 'agent'}>
          <span>{homeowner ? 'Alex' : 'Riley'}</span>
          <p>{text}</p>
        </li>
      ))}
    </ol>
  )
}

function Call({ onEnd, onError, transcriptRef }) {
  const { localParticipant, isMicrophoneEnabled, microphoneTrack } = useLocalParticipant()
  const { state } = useVoiceAssistant()
  const lines = useTranscriptions().filter((line) => line.text.trim()).map((line) => ({
    id: line.streamInfo.id,
    text: line.text,
    homeowner: line.participantInfo.identity === localParticipant.identity
      || (microphoneTrack && line.streamInfo.attributes?.['lk.transcribed_track_id'] === microphoneTrack.trackSid),
  }))
  useLayoutEffect(() => {
    if (lines.length) transcriptRef.current = lines
  }, [lines, transcriptRef])
  const talking = state === 'speaking'
  const label = {
    connecting: 'Riley is connecting', listening: 'Riley is listening',
    thinking: 'Riley is thinking', speaking: 'Riley is speaking',
    initializing: 'Riley is connecting', idle: 'Riley is ready',
  }[state] ?? 'Riley is connecting'

  return (
    <>
      <div className="call-status" role="status">
        <div className={talking ? 'wave active' : 'wave'} aria-hidden="true">
          {[1, 2, 3, 4, 5].map((bar) => <i key={bar} />)}
        </div>
        {label}
      </div>
      <div className="controls">
        <button className="secondary" type="button" aria-pressed={!isMicrophoneEnabled} onClick={() => {
          localParticipant.setMicrophoneEnabled(!isMicrophoneEnabled).catch(() => onError('Microphone access failed. Check your browser permissions.'))
        }}>
          {isMicrophoneEnabled ? <Mic size={17} /> : <MicOff size={17} />}
          {isMicrophoneEnabled ? 'Mute' : 'Unmute'}
        </button>
        <button className="end" type="button" onClick={onEnd}><PhoneOff size={17} /> End call</button>
      </div>
      <StartAudio label="Enable call audio" className="secondary start-audio" />
      <RoomAudioRenderer />
      <div className="transcript-panel">
        <h3>Transcript</h3>
        <Transcript lines={lines} />
      </div>
    </>
  )
}

function Booking({ snapshot }) {
  const booking = snapshot?.booking
  const events = snapshot?.events ?? []
  return (
    <aside className="card booking-card">
      <div className="card-heading">
        <CalendarDays size={19} />
        <h2>Booking outcome</h2>
      </div>
      {booking ? (
        <div className="result booked" role="status">
          <span className="result-status"><Check size={15} /> Confirmed</span>
          <strong>{booking.label}</strong>
          <span>{booking.address}, {booking.zip_code}</span>
          <code>{booking.confirmation_code}</code>
        </div>
      ) : (
        <div className="result">
          <span className="result-status">Awaiting booking</span>
          <p>A confirmed visit will appear here after it’s saved.</p>
        </div>
      )}
      <div className="trace">
        <h3><Activity size={15} /> Booking trace</h3>
        {events.length > 0 ? (
          <ol>
            {events.map((event, index) => (
              <li key={index}>
                <span>{labels[event.kind] ?? event.kind.replaceAll('_', ' ')}</span>
                {describe(event) && <small>{describe(event)}</small>}
              </li>
            ))}
          </ol>
        ) : <p className="placeholder">Start a call to see booking events.</p>}
      </div>
    </aside>
  )
}

function App() {
  const [connection, setConnection] = useState(null)
  const [snapshot, setSnapshot] = useState(null)
  const [transcript, setTranscript] = useState(null)
  const [callEnded, setCallEnded] = useState(false)
  const [pending, setPending] = useState(false)
  const [error, setError] = useState('')
  const transcriptRef = useRef([])
  const activeSession = useRef(null)
  const latestSession = useRef(null)

  useEffect(() => {
    if (!connection) return
    let active = true
    let timeout
    async function poll() {
      try {
        const data = await loadSnapshot(connection.id)
        if (active) setSnapshot(data)
      } catch (failure) {
        if (active) setError(failure.message)
      } finally {
        if (active) timeout = window.setTimeout(poll, 800)
      }
    }
    poll()
    return () => {
      active = false
      window.clearTimeout(timeout)
    }
  }, [connection])

  async function start() {
    setPending(true)
    setError('')
    setTranscript(null)
    setCallEnded(false)
    transcriptRef.current = []
    latestSession.current = null
    try {
      if (!navigator.mediaDevices) throw new Error('Open the demo on localhost to use your microphone.')
      const microphone = await navigator.mediaDevices.getUserMedia({ audio: true })
      microphone.getTracks().forEach((track) => track.stop())
      const response = await fetch('/api/sessions', { method: 'POST', headers })
      const data = await response.json()
      if (!response.ok) throw new Error(data.detail || 'Could not start the call.')
      activeSession.current = data.id
      latestSession.current = data.id
      setSnapshot(data)
      setConnection(data)
    } catch (failure) {
      setError(failure.name === 'NotAllowedError' ? 'Allow microphone access and try again.' : failure.message)
    } finally {
      setPending(false)
    }
  }

  function end(id, showEnded = true) {
    if (activeSession.current !== id) return
    activeSession.current = null
    setTranscript(transcriptRef.current)
    setCallEnded(showEnded)
    setConnection(null)
    fetch(`/api/sessions/${id}/close`, { method: 'POST', headers, keepalive: true })
      .then(() => loadSnapshot(id))
      .then((data) => { if (latestSession.current === id) setSnapshot(data) })
      .catch((failure) => { if (latestSession.current === id) setError(failure.message) })
  }

  return (
    <div className="page">
      <header className="site-header">
        <div className="brand">
          <div className="brand-icon"><House size={23} strokeWidth={2.1} /></div>
          <span>Summit Roofing</span>
        </div>
        <div className="environment"><Radio size={15} /> Voice demo</div>
      </header>

      <main>
        <section className="intro">
          <h1>Roofing appointment<br className="desktop-break" /> setter</h1>
          <p>Take a call as a homeowner and see how Riley qualifies the lead and books an estimate.</p>
        </section>
        <div className="workspace">
          <section className="card call-card">
            <div className="card-heading"><Headphones size={19} /><h2>Homeowner call</h2></div>
            <div className="lead">
              <div className="avatar" aria-hidden="true">AM</div>
              <div><strong>{lead.name}</strong><span>{lead.request}</span></div>
              <span className="zip"><MapPin size={14} /> {lead.zip_code}</span>
            </div>
            {error && <p className="error" role="alert">{error}</p>}
            {connection ? (
              <LiveKitRoom
                serverUrl={connection.server_url}
                token={connection.access_token}
                audio
                onError={(failure) => { setError(failure.message); end(connection.id, false) }}
                onDisconnected={() => end(connection.id)}
                onMediaDeviceFailure={() => setError('Microphone access failed. Check your browser permissions.')}
              >
                <Call onEnd={() => end(connection.id)} onError={setError} transcriptRef={transcriptRef} />
              </LiveKitRoom>
            ) : (
              <>
                <button type="button" className="primary" onClick={start} disabled={pending}>
                  <Phone size={18} /> {pending ? 'Starting call…' : 'Start demo call'} <ArrowUpRight size={16} />
                </button>
                {callEnded && <p className="call-status" role="status">Call ended</p>}
                {!!transcript?.length && <div className="transcript-panel"><h3>Transcript</h3><Transcript lines={transcript} /></div>}
              </>
            )}
          </section>
          <Booking snapshot={snapshot} />
        </div>
      </main>
      <footer>Gemini 4 Live <span aria-hidden="true">·</span> LiveKit Cloud <span aria-hidden="true">·</span> Sample homeowner data</footer>
    </div>
  )
}

createRoot(document.getElementById('root')).render(<App />)
