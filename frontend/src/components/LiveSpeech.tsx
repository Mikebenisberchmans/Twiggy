import type { CSSProperties } from 'react'
import { FOODS, foodSrc } from './Food'
import { Icon } from './Icon'
import { useCallback, useEffect, useImperativeHandle, useRef, useState, type Ref } from 'react'
import { api, ApiError } from '../api'
import { AUTO_STOP_SECONDS, MAX_RECORD_SECONDS, PcmPlayer, play, recogniseEnglish, recogniserCtor, recordWav, type Capture } from '../speech/audio'
import type { VoicePrefs } from '../types'

type Phase = 'idle' | 'warming_up' | 'listening' | 'transcribing' | 'thinking' | 'speaking' | 'error'

const LABEL: Record<Phase, string> = {
  idle: 'Talk to Genie',
  warming_up: 'Waking up voice engine…',
  listening: 'Listening. Tap again when you are done.',
  transcribing: 'Writing down what you said…',
  thinking: 'Genie is working…',
  speaking: 'Speaking. Tap the mic to interrupt.',
  error: '',
}

export interface LiveHandle {
  speak: (text: string) => void
}

export function LiveSpeech({
  ref,
  prefs,
  busy,
  onUtterance,
  onEdit,
  onExit,
}: {
  ref?: Ref<LiveHandle>
  prefs: VoicePrefs
  busy: boolean
  /** Send what was heard; resolves with Genie's reply, or null if the turn failed. */
  onUtterance: (text: string) => Promise<string | null>
  onEdit: (text: string) => void
  onExit: () => void
}) {
  const [phase, setPhase] = useState<Phase>('warming_up')
  const [error, setError] = useState('')
  const [heard, setHeard] = useState('')
  const [seconds, setSeconds] = useState(0)
  const [aloud, setAloud] = useState(true)
  const capture = useRef<Capture | null>(null)
  const player = useRef(new PcmPlayer())
  const abort = useRef<AbortController | null>(null)
  const run = useRef(0) // bumping it makes older async steps give up
  const starting = useRef(false)
  const browserFailed = useRef(false)
  const aloudRef = useRef(aloud)

  const fail = useCallback((e: unknown, fallback: string) => {
    setError(e instanceof ApiError ? e.message : fallback)
    setPhase('error')
  }, [])

  // Warm the GPU only now that the user has asked for voice.
  useEffect(() => {
    const id = run.current
    api('/api/voice/warmup', { method: 'POST' })
      .then(() => setPhase((p) => (p === 'warming_up' ? 'idle' : p)))
      .catch((e) => {
        if (id === run.current) fail(e, 'The voice engine is not responding.')
      })
  }, [fail])

  const silence = useCallback(() => {
    abort.current?.abort()
    player.current.stop()
  }, [])

  useEffect(
    () => () => {
      run.current++
      capture.current?.cancel()
      silence()
    },
    [silence],
  )

  const speak = useCallback(
    async (text: string) => {
      silence()
      const id = ++run.current
      if (!aloudRef.current || !text.trim()) return setPhase('idle')
      const ctl = (abort.current = new AbortController())
      setPhase('speaking')
      try {
        const body = { text, language: prefs.language, voice: prefs.tts_voice, normalize: prefs.tts_normalize }
        await play('/api/voice/synthesize', body, player.current, ctl.signal)
        if (id === run.current) setPhase('idle')
      } catch (e) {
        if (id === run.current) fail(e, 'Could not play the reply. It is in the chat above.')
      }
    },
    [prefs, silence, fail],
  )
  useImperativeHandle(ref, () => ({ speak: (text) => void speak(text) }), [speak])

  async function finishListening(current: Capture) {
    const id = run.current
    try {
      const got = await current.result
      if (id !== run.current) return
      let text = got.text ?? ''
      if (got.wav) {
        setPhase('transcribing')
        const res = await api<{ text: string }>(`/api/voice/transcribe?language=${prefs.language}`, {
          method: 'POST',
          headers: { 'Content-Type': 'audio/wav' },
          body: got.wav,
        })
        text = res.text
      }
      if (id !== run.current) return
      if (!text.trim()) return fail(null, 'I did not catch that. Tap the mic to try again, or type below.')
      setHeard(text)
      setPhase('thinking')
      const reply = await onUtterance(text)
      if (id !== run.current) return
      if (reply === null) setPhase('idle')
      else await speak(reply)
    } catch (e) {
      if (id !== run.current) return
      if (e instanceof Error && ['network', 'service-not-allowed', 'language-not-supported'].includes(e.message)) {
        browserFailed.current = true
        return fail(null, 'Browser speech recognition is unavailable. Tap the mic again to use Twiggy’s engine.')
      }
      fail(e, 'Could not use that recording. Check microphone access, then try again.')
    } finally {
      if (capture.current === current) capture.current = null
    }
  }

  async function toggleMic() {
    if (phase === 'listening') return capture.current?.stop()
    if (starting.current || busy) return
    starting.current = true
    silence() // barge-in
    player.current.unlock()
    const id = ++run.current
    setError('')
    setHeard('')
    setSeconds(0)
    try {
      const Ctor = recogniserCtor()
      const useBrowser = prefs.language === 'english' && prefs.english_stt === 'browser' && Ctor && !browserFailed.current
      const current = useBrowser ? recogniseEnglish(Ctor, setHeard) : await recordWav()
      if (id !== run.current) return current.cancel()
      capture.current = current
      setPhase('listening')
      void finishListening(current)
    } catch {
      fail(null, 'Microphone access was blocked. Allow it in your browser, or type below.')
    } finally {
      starting.current = false
    }
  }

  useEffect(() => {
    if (phase !== 'listening') return
    const started = Date.now()
    const timer = setInterval(() => {
      const elapsed = Math.floor((Date.now() - started) / 1000)
      setSeconds(elapsed)
      if (elapsed >= AUTO_STOP_SECONDS) capture.current?.stop()
    }, 250)
    return () => clearInterval(timer)
  }, [phase])

  return (
    <div className={`live ${phase}`} data-phase={phase}>
      <div className="orbit-wrap">
        <div className="orbit" aria-hidden="true">
          {FOODS.map((f, i) => (
            <span key={f} style={{ '--a': `${(i * 360) / FOODS.length}deg` } as CSSProperties}><img src={foodSrc(f)} alt="" /></span>
          ))}
        </div>
      <button className="mic" onClick={toggleMic} disabled={phase === 'thinking' || phase === 'transcribing' || (busy && phase !== 'listening')} aria-label={phase === 'listening' ? 'Stop recording' : 'Start recording'}>
        <Icon name={phase === 'listening' ? 'stop' : 'mic'} />
      </button>
      </div>
      <div className="grow">
        <div role="status" className={phase === 'error' ? 'error' : ''}>
          {phase === 'error' ? error : LABEL[phase]}
          {phase === 'listening' && <span className="muted"> 0:{String(seconds).padStart(2, '0')} / 0:{MAX_RECORD_SECONDS}</span>}
        </div>
        {heard && (
          <div className="muted small">
            Heard: {heard}{' '}
            {phase !== 'listening' && (
              <button className="link" onClick={() => { run.current++; silence(); setPhase('idle'); onEdit(heard) }}>Edit</button>
            )}
          </div>
        )}
        <label className="check small">
          <input
            type="checkbox"
            checked={aloud}
            onChange={(e) => {
              setAloud(e.target.checked)
              aloudRef.current = e.target.checked
              if (!e.target.checked && phase === 'speaking') {
                run.current++
                silence()
                setPhase('idle')
              }
            }}
          />
          Read replies aloud
        </label>
      </div>
      {phase === 'speaking' && (
        <button className="btn ghost small" onClick={() => { run.current++; silence(); setPhase('idle') }}>Stop speaking</button>
      )}
      <button className="back-text" onClick={onExit}>← Back to text</button>
    </div>
  )
}
