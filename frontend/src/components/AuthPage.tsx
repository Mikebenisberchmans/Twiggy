import { useState } from 'react'
import { api, ApiError } from '../api'
import type { Diet, Profile } from '../types'

export const CITIES = ['Bengaluru', 'Chennai', 'Delhi', 'Hyderabad', 'Mumbai', 'Pune']
export const ALLERGENS = ['dairy', 'gluten', 'soy', 'peanut', 'tree_nut', 'egg', 'shellfish']

export function AllergenPicker({
  value,
  onChange,
}: {
  value: string[]
  onChange: (v: string[]) => void
}) {
  return (
    <div className="chips">
      {ALLERGENS.map((a) => (
        <button
          type="button"
          key={a}
          className={`chip ${value.includes(a) ? 'on' : ''}`}
          onClick={() => onChange(value.includes(a) ? value.filter((x) => x !== a) : [...value, a])}
        >
          {a.replace('_', ' ')}
        </button>
      ))}
    </div>
  )
}

export function AuthPage({ onAuthed }: { onAuthed: (token: string, p: Profile) => void }) {
  const [mode, setMode] = useState<'login' | 'signup'>('login')
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')
  const [name, setName] = useState('')
  const [diet, setDiet] = useState<Diet>('veg')
  const [allergens, setAllergens] = useState<string[]>([])
  const [city, setCity] = useState('Bengaluru')
  const [address, setAddress] = useState('')
  const [budget, setBudget] = useState(500)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)

  const [step, setStep] = useState(0)
  const signup = mode === 'signup'
  const STEPS = ['Account', 'Food', 'Delivery']

  async function submit(e: React.FormEvent) {
    e.preventDefault()
    // Only the current step's fields are mounted, so the browser has just validated them.
    if (signup && step < 2) return setStep(step + 1)
    setBusy(true)
    setError('')
    try {
      const res =
        mode === 'login'
          ? await api<{ token: string; user: Profile }>('/api/auth/login', {
              method: 'POST',
              json: { email, password },
            })
          : await api<{ token: string; user: Profile }>('/api/auth/signup', {
              method: 'POST',
              json: { email, password, name, diet, allergens, city, address, budget },
            })
      onAuthed(res.token, res.user)
    } catch (err) {
      setError(err instanceof ApiError ? err.message : 'Could not reach the server')
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="center">
      <form className="card auth" onSubmit={submit}>
        <h1>🌿 Twiggy</h1>
        <p className="muted">Order with Genie, safely.</p>
        {signup && (
          <ol className="steps">
            {STEPS.map((s, i) => (
              <li key={s} className={i <= step ? 'on' : ''} aria-current={i === step ? 'step' : undefined}>{s}</li>
            ))}
          </ol>
        )}
        {(!signup || step === 0) && (
          <fieldset>
            {signup && (
            <input autoFocus placeholder="Your name" value={name} onChange={(e) => setName(e.target.value)} />
            )}
        <input placeholder="Email" type="email" required value={email} onChange={(e) => setEmail(e.target.value)} />
        <input
          placeholder="Password (8+ characters)"
          type="password"
          required
          minLength={mode === 'signup' ? 8 : 1}
          value={password}
          onChange={(e) => setPassword(e.target.value)}
        />
          </fieldset>
        )}
        {signup && step === 1 && (
          <fieldset>
            <label>
              Diet
              <select value={diet} onChange={(e) => setDiet(e.target.value as Diet)}>
                <option value="veg">Vegetarian</option>
                <option value="eggetarian">Eggetarian</option>
                <option value="jain">Jain</option>
                <option value="nonveg">Non-vegetarian</option>
              </select>
            </label>
            <label>
              Allergens
              <AllergenPicker value={allergens} onChange={setAllergens} />
            </label>
            <label>
              Default budget (₹)
              <input type="number" min={50} value={budget} onChange={(e) => setBudget(+e.target.value)} />
            </label>
          </fieldset>
        )}
        {signup && step === 2 && (
          <fieldset>
            <label>
              City
              <select value={city} onChange={(e) => setCity(e.target.value)}>
                {CITIES.map((c) => (
                  <option key={c}>{c}</option>
                ))}
              </select>
            </label>
            <input placeholder="Delivery address" value={address} onChange={(e) => setAddress(e.target.value)} />
          </fieldset>
        )}
        {error && <div className="error">{error}</div>}
        <button className="btn" disabled={busy}>
          {busy ? '…' : !signup ? 'Log in' : step < 2 ? 'Continue' : 'Create account'}
        </button>
        {signup && step > 0 && (
          <button type="button" className="btn ghost" onClick={() => setStep(step - 1)}>Back</button>
        )}
        <button type="button" className="link" onClick={() => { setStep(0); setError(''); setMode(signup ? 'login' : 'signup') }}>
          {mode === 'login' ? 'New here? Create an account' : 'Have an account? Log in'}
        </button>
      </form>
    </div>
  )
}
