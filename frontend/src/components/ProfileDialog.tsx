import { useEffect, useState } from 'react'
import { api, ApiError, tokenStore } from '../api'
import type { Diet, Favourites, Profile } from '../types'
import { AllergenPicker, CITIES } from './AuthPage'
import { FavouriteList } from './FavouriteList'

export function ProfileDialog({
  profile,
  onClose,
  onSaved,
}: {
  profile: Profile
  onClose: () => void
  onSaved: (p: Profile) => void
}) {
  const [diet, setDiet] = useState<Diet>(profile.diet)
  const [allergens, setAllergens] = useState(profile.allergens)
  const [city, setCity] = useState(profile.city)
  const [address, setAddress] = useState(profile.address)
  const [budget, setBudget] = useState(profile.budget)
  const [weekly, setWeekly] = useState(profile.junk_weekly_limit?.toString() ?? '')
  const [monthly, setMonthly] = useState(profile.junk_monthly_limit?.toString() ?? '')
  const [error, setError] = useState('')
  const [favourites, setFavourites] = useState<Favourites | null>(null)

  useEffect(() => {
    api<Favourites>('/api/me/favourites').then(setFavourites).catch(() => undefined)
  }, [])

  async function save() {
    try {
      onSaved(await api<Profile>('/api/me', { method: 'PATCH', json: {
        diet, allergens, city, address, budget,
        junk_weekly_limit: weekly === '' ? null : Number(weekly),
        junk_monthly_limit: monthly === '' ? null : Number(monthly),
      } }))
    } catch (e) {
      setError(e instanceof ApiError ? e.message : 'Failed to save')
    }
  }

  return (
    <div className="overlay" onClick={onClose}>
      <div className="card dialog" onClick={(e) => e.stopPropagation()}>
        <h2>Your profile</h2>
        <p className="muted">Genie and the server enforce these on every dish.</p>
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
          City
          <select value={city} onChange={(e) => setCity(e.target.value)}>
            {CITIES.map((c) => (
              <option key={c}>{c}</option>
            ))}
          </select>
        </label>
        <label>
          Delivery address
          <input value={address} onChange={(e) => setAddress(e.target.value)} />
        </label>
        <label>
          Default budget (₹)
          <input type="number" min={50} value={budget} onChange={(e) => setBudget(+e.target.value)} />
        </label>
        <label>
          Junk food per week (blank = unlimited)
          <input type="number" min={0} max={500} value={weekly} onChange={(e) => setWeekly(e.target.value)} />
        </label>
        <label>
          Junk food per month (blank = unlimited)
          <input type="number" min={0} max={500} value={monthly} onChange={(e) => setMonthly(e.target.value)} />
        </label>
        {favourites && (
          <div>
            <div className="muted small">Favourites, learned from your orders</div>
            {favourites.restaurants.length + favourites.dishes.length > 0 ? (
              <FavouriteList favourites={favourites} />
            ) : (
              <p className="small">None yet. Order a dish or from a restaurant more than twice.</p>
            )}
          </div>
        )}
        <details>
          <summary className="muted small">Use Twiggy from Claude, ChatGPT, Cursor… (MCP)</summary>
          <p className="muted small">
            Server URL: <code>{`${window.location.origin}/mcp`}</code> (or your API host). Send your token as a
            Bearer header. It acts as you, so keep it private.
          </p>
          <button
            type="button"
            className="btn ghost small"
            onClick={() => navigator.clipboard.writeText(tokenStore.get() ?? '')}
          >
            Copy my MCP token
          </button>
        </details>
        {error && <div className="error">{error}</div>}
        <div className="row">
          <button className="btn ghost" onClick={onClose}>Cancel</button>
          <button className="btn" onClick={save}>Save</button>
        </div>
      </div>
    </div>
  )
}
