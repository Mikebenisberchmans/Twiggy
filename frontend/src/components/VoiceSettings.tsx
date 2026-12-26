import { useEffect, useRef, useState } from 'react'
import { api } from '../api'
import { PcmPlayer, play } from '../speech/audio'
import type { VoicePrefs } from '../types'

interface VoiceOption {
  name: string
  group: string
  group_label: string
}

const LANGUAGES = [
  ['english', 'English', '“I found a paneer biryani for ₹280.”'],
  ['hinglish', 'Hinglish', '“Aapke liye ₹280 ki paneer biryani mil gayi hai.”'],
] as const

export function VoiceSettings({ value, onChange }: { value: VoicePrefs; onChange: (v: VoicePrefs) => void }) {
  const [voices, setVoices] = useState<VoiceOption[]>([])
  const [testing, setTesting] = useState(false)
  const [error, setError] = useState('')
  const player = useRef(new PcmPlayer())
  const abort = useRef<AbortController | null>(null)

  useEffect(() => {
    api<{ voices: VoiceOption[] }>('/api/voice/config')
      .then((c) => setVoices(c.voices))
      .catch(() => setError('Could not load the voice list.'))
    const p = player.current
    return () => {
      abort.current?.abort()
      p.stop()
    }
  }, [])

  const set = (patch: Partial<VoicePrefs>) => onChange({ ...value, ...patch })
  const stop = () => {
    abort.current?.abort()
    player.current.stop()
    setTesting(false)
  }

  async function test() {
    const ctl = (abort.current = new AbortController())
    player.current.unlock()
    setTesting(true)
    setError('')
    try {
      await play('/api/voice/preview', { voice: value.tts_voice, language: value.language }, player.current, ctl.signal)
    } catch (e) {
      if (!ctl.signal.aborted) setError(e instanceof Error ? e.message : 'Could not play the voice.')
    } finally {
      if (abort.current === ctl) setTesting(false)
    }
  }

  const groups = [...new Set(voices.map((v) => v.group_label))]
  return (
    <div className="voice-settings">
      <div className="lang-options" role="radiogroup" aria-label="Reply language">
        {LANGUAGES.map(([id, label, example]) => (
          <button type="button" role="radio" aria-checked={value.language === id} key={id} className="lang-option" onClick={() => set({ language: id })}>
            <strong>{label}</strong>
            <span className="muted small">{example}</span>
          </button>
        ))}
      </div>
      <label>
        Voice
        <select value={value.tts_voice} onChange={(e) => { stop(); set({ tts_voice: e.target.value }) }}>
          {voices.length === 0 && <option>{value.tts_voice}</option>}
          {groups.map((g) => (
            <optgroup key={g} label={g}>
              {voices.filter((v) => v.group_label === g).map((v) => (
                <option key={v.name}>{v.name}</option>
              ))}
            </optgroup>
          ))}
        </select>
      </label>
      <div className="row">
        <button type="button" className="btn ghost" onClick={testing ? stop : test}>
          {testing ? 'Stop' : 'Test voice'}
        </button>
        {testing && <span className="muted small">The first time can take a minute.</span>}
      </div>
      {error && <div className="error">{error}</div>}
      <label className="check">
        <input type="checkbox" checked={value.tts_normalize} onChange={(e) => set({ tts_normalize: e.target.checked })} />
        Read numbers and prices naturally
      </label>
      {value.language === 'english' && (
        <label>
          English speech recognition
          <select value={value.english_stt} onChange={(e) => set({ english_stt: e.target.value as VoicePrefs['english_stt'] })}>
            <option value="browser">Browser (your browser’s vendor may receive the audio)</option>
            <option value="server">Twiggy voice engine (tuned for Hindi and Hinglish)</option>
          </select>
        </label>
      )}
    </div>
  )
}
