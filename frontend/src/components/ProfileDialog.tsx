import { getTheme, setTheme } from '../theme'
import { useEffect, useState } from 'react'
import { api, ApiError, tokenStore } from '../api'
import type { Diet, Favourites, GroupSummary, Profile, ShareMode } from '../types'
import { AllergenPicker, CITIES } from './AuthPage'
import { FavouriteList } from './FavouriteList'
import { voicePrefs } from '../speech/prefs'
import { VoiceSettings } from './VoiceSettings'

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
  const [shareMode, setShareMode] = useState<ShareMode>(profile.share_mode ?? 'off')
  const [groups, setGroups] = useState<GroupSummary[]>([])
  const [error, setError] = useState('')
  const [voice, setVoice] = useState(voicePrefs(profile))
  const [favourites, setFavourites] = useState<Favourites | null>(null)

  useEffect(() => {
    api<Favourites>('/api/me/favourites').then(setFavourites).catch(() => undefined)
    api<GroupSummary[]>('/api/groups').then(setGroups).catch(() => undefined)
  }, [])

  async function save() {
    try {
      if (shareMode === 'limited')
        for (const g of groups)
          await api(`/api/groups/${g.group_id}/sharing`, { method: 'PATCH', json: { share_here: g.share_here } })
      onSaved(await api<Profile>('/api/me', { method: 'PATCH', json: {
        diet, allergens, city, address, budget,
        junk_weekly_limit: weekly === '' ? null : Number(weekly),
        junk_monthly_limit: monthly === '' ? null : Number(monthly),
        share_mode: shareMode,
        ...voice,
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
          Appearance
          <select defaultValue={getTheme()} onChange={(e) => setTheme(e.target.value)}>
            <option value="light">Light</option>
            <option value="dark">Dark</option>
          </select>
        </label>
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
        <label>
          Share my personal orders with groups
          <select value={shareMode} onChange={(e) => setShareMode(e.target.value as ShareMode)}>
            <option value="off">Off: tell no one</option>
            <option value="on">On: announce in all my groups</option>
            <option value="limited">Limited: only the groups I pick</option>
          </select>
        </label>
        {shareMode === 'limited' &&
          (groups.length === 0 ? (
            <p className="muted small">You are not in any group yet.</p>
          ) : (
            <div className="ticks">
              {groups.map((g) => (
                <label key={g.group_id}>
                  <input
                    type="checkbox"
                    checked={g.share_here}
                    onChange={(e) => setGroups((all) => all.map((x) => (x.group_id === g.group_id ? { ...x, share_here: e.target.checked } : x)))}
                  />
                  {g.name}
                </label>
              ))}
            </div>
          ))}
        <h3>Language and voice</h3>
        <VoiceSettings value={voice} onChange={setVoice} />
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
