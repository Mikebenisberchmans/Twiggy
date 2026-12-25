import { useState } from 'react'
import { api } from '../../api'
import type { GroupInfo } from '../../types'
import { CITIES } from '../AuthPage'
import { useAction, useLoad } from './useLoad'

export const inviteUrl = (token: string) => `${window.location.origin}${window.location.pathname}?invite=${encodeURIComponent(token)}`

export function GroupInfoTab({ base, version, onChanged, onLeft }: { base: string; version: number; onChanged: () => void; onLeft: () => void }) {
  const { data: info, error, reload } = useLoad<GroupInfo>(base, version)
  const action = useAction()
  const [link, setLink] = useState('')
  const [copied, setCopied] = useState(false)

  const call = (path: string, method: string, json?: unknown) =>
    action.run(async () => {
      await api(base + path, { method, json })
      reload()
      onChanged()
    })

  const invite = (reset: boolean) =>
    action.run(async () => {
      const { token } = await api<{ token: string }>(`${base}/invite${reset ? '?reset=true' : ''}`, { method: 'POST' })
      const url = inviteUrl(token)
      setLink(url)
      // The link stays on screen, so it can be copied by hand if the clipboard is blocked.
      setCopied(await navigator.clipboard?.writeText(url).then(() => true, () => false) ?? false)
    })

  if (!info) return <div className="group-body muted">{error || 'Loading…'}</div>
  return (
    <div className="group-body">
      {action.error && <div className="error" role="alert">{action.error}</div>}
      <h4>Invite</h4>
      <div className="row">
        <button className="btn" disabled={action.busy} onClick={() => invite(false)}>🔗 Copy invite link</button>
        {info.is_admin && <button className="btn ghost" disabled={action.busy} onClick={() => invite(true)}>Reset link</button>}
      </div>
      {link && (
        <>
          <input aria-label="Invite link" readOnly value={link} onFocus={(e) => e.target.select()} />
          <div className="muted small">{copied ? 'Copied. ' : ''}Works for 7 days; the admin approves each person.</div>
        </>
      )}
      {info.join_requests.length > 0 && (
        <>
          <h4>Waiting to join</h4>
          <ul className="lines">
            {info.join_requests.map((r) => (
              <li key={r.member_id}>
                <span className="grow">{r.name}</span>
                <button className="btn small" disabled={action.busy} onClick={() => call(`/requests/${r.member_id}/approve`, 'POST')}>Approve</button>
                <button className="btn ghost small" disabled={action.busy} onClick={() => call(`/requests/${r.member_id}/reject`, 'POST')}>Reject</button>
              </li>
            ))}
          </ul>
        </>
      )}
      <h4>Members ({info.members.length})</h4>
      <ul className="lines">
        {info.members.map((m) => (
          <li key={m.member_id}>
            <span className="grow">
              {m.name}
              {m.is_you && ' (you)'}
              {m.is_admin && <span className="badge good">admin</span>}
            </span>
            {info.is_admin && !m.is_you && (
              <>
                <button className="link small" disabled={action.busy} onClick={() => window.confirm(`Make ${m.name} the admin? You will stop being admin.`) && call(`/members/${m.member_id}/admin`, 'POST')}>Make admin</button>
                <button className="link small" disabled={action.busy} aria-label={`Remove ${m.name}`} onClick={() => window.confirm(`Remove ${m.name} from the group?`) && call(`/members/${m.member_id}`, 'DELETE')}>Remove</button>
              </>
            )}
          </li>
        ))}
      </ul>
      <h4>Budget per checkout</h4>
      <p>{info.budget == null ? 'No budget set' : `₹${info.budget}`}</p>
      <h4>Delivery address</h4>
      <p>{info.address ? `${info.address}, ${info.city}` : 'Not set yet'}</p>
      {info.is_admin && <Settings key={`${info.budget}|${info.city}|${info.address}`} info={info} busy={action.busy} onSave={(v) => call('', 'PATCH', v)} />}
      <label className="tick">
        <input type="checkbox" checked={info.share_here} disabled={action.busy} onChange={(e) => call('/sharing', 'PATCH', { share_here: e.target.checked })} />
        Announce my personal orders here when my sharing is set to “Limited”
      </label>
      <div className="row">
        <button
          className="btn ghost"
          disabled={action.busy}
          onClick={async () => {
            if (window.confirm('Leave this group? Your items in its cart are removed.') && (await action.run(() => api(`${base}/leave`, { method: 'POST' })))) onLeft()
          }}
        >
          Leave group
        </button>
        {info.is_admin && (
          <button
            className="btn ghost"
            disabled={action.busy}
            onClick={async () => {
              if (window.confirm('Delete this group and its chat for everyone?') && (await action.run(() => api(base, { method: 'DELETE' })))) onLeft()
            }}
          >
            Delete group
          </button>
        )}
      </div>
    </div>
  )
}

function Settings({ info, busy, onSave }: { info: GroupInfo; busy: boolean; onSave: (changes: Record<string, unknown>) => void }) {
  const [city, setCity] = useState(info.city ?? CITIES[0])
  const [address, setAddress] = useState(info.address)
  const [budget, setBudget] = useState(info.budget?.toString() ?? '')
  return (
    <form
      className="settings"
      onSubmit={(e) => {
        e.preventDefault()
        onSave({ budget: budget === '' ? null : Number(budget), ...(address.trim() ? { city, address } : {}) })
      }}
    >
      <label>
        City
        <select value={city} onChange={(e) => setCity(e.target.value)}>
          {CITIES.map((c) => (
            <option key={c}>{c}</option>
          ))}
        </select>
      </label>
      <label>
        Group address
        <input value={address} maxLength={300} onChange={(e) => setAddress(e.target.value)} />
      </label>
      <label>
        Budget per checkout, ₹ (blank = none)
        <input type="number" min={1} value={budget} onChange={(e) => setBudget(e.target.value)} />
      </label>
      <button className="btn" disabled={busy}>Save</button>
    </form>
  )
}
