import { useState } from 'react'
import { api, ApiError } from '../api'
import type { Profile, VoicePrefs } from '../types'
import { voicePrefs } from '../speech/prefs'
import { VoiceSettings } from './VoiceSettings'

export function VoiceOnboarding({ profile, onDone }: { profile: Profile; onDone: (p: Profile) => void }) {
  const [prefs, setPrefs] = useState<VoicePrefs>(voicePrefs(profile))
  const [error, setError] = useState('')

  async function finish(patch: Partial<VoicePrefs>) {
    try {
      onDone(await api<Profile>('/api/me', { method: 'PATCH', json: { ...patch, voice_onboarded: true } }))
    } catch (e) {
      setError(e instanceof ApiError ? e.message : 'Could not save. Try again.')
    }
  }

  return (
    <div className="overlay">
      <div className="card dialog" role="dialog" aria-label="Language and voice">
        <h2>How should Genie talk to you?</h2>
        <p className="muted">You can change this any time in your profile.</p>
        <VoiceSettings value={prefs} onChange={setPrefs} />
        {error && <div className="error">{error}</div>}
        <div className="row">
          <button className="btn ghost" onClick={() => finish({})}>Skip</button>
          <button className="btn" onClick={() => finish(prefs)}>Save and start</button>
        </div>
      </div>
    </div>
  )
}
