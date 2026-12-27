import { Icon } from '../Icon'
import { useEffect, useState } from 'react'
import { api, streamSSE } from '../../api'
import type { GroupInfo, GroupSummary } from '../../types'
import { GroupCartTab } from './GroupCartTab'
import { GroupChatTab } from './GroupChatTab'
import { GroupInfoTab } from './GroupInfoTab'
import { useAction, useLoad } from './useLoad'

type Tab = 'cart' | 'chat' | 'info'

/** Counts the group's changes, as pushed over SSE. Reconnects with backoff. */
function useGroupChanges(groupId: string, onGone: () => void) {
  const [version, setVersion] = useState(0)
  useEffect(() => {
    const ctl = new AbortController()
    let gone = false
    const run = async () => {
      for (let attempt = 0; !ctl.signal.aborted && !gone; attempt++) {
        try {
          await streamSSE(`/api/groups/${groupId}/stream`, {}, (e) => {
            attempt = 0
            if (e.type === 'gone') {
              gone = true
              onGone()
            } else setVersion((v) => v + 1)
          }, ctl.signal)
        } catch {
          if (ctl.signal.aborted) return
        }
        await new Promise((r) => setTimeout(r, Math.min(15000, 500 * 2 ** attempt)))
      }
    }
    void run()
    return () => ctl.abort()
  }, [groupId, onGone])
  return version
}

export function GroupsView({ initialGroup, onClose }: { initialGroup?: string | null; onClose: () => void }) {
  const [selected, setSelected] = useState<string | null>(initialGroup ?? null)
  const [tick, setTick] = useState(0)
  const [name, setName] = useState('')
  const { data: groups, error, reload } = useLoad<GroupSummary[]>('/api/groups', tick)
  const action = useAction()

  useEffect(() => {
    const id = setInterval(() => setTick((n) => n + 1), 5000) // unread badges
    return () => clearInterval(id)
  }, [])

  // Keeps the last group open; drops one the user is no longer in.
  const open = groups?.find((g) => g.group_id === selected) ?? null

  async function create() {
    await action.run(async () => {
      const g = await api<GroupInfo>('/api/groups', { method: 'POST', json: { name } })
      setName('')
      setSelected(g.group_id)
      reload()
    })
  }

  return (
    <main className={`groups ${open ? 'has-open' : ''}`} aria-label="Your groups">
      <aside className="card panel group-list">
        <div className="row between">
          <h3><Icon name="group" /> Group chats</h3>
          <button className="btn ghost small" onClick={onClose}>Back to Genie</button>
        </div>
        <form
          className="row"
          onSubmit={(e) => {
            e.preventDefault()
            void create()
          }}
        >
          <input aria-label="New group name" placeholder="New group name" value={name} maxLength={60} onChange={(e) => setName(e.target.value)} />
          <button className="btn" disabled={action.busy || !name.trim()}>Create</button>
        </form>
        {(action.error || error) && <div className="error">{action.error || error}</div>}
        {groups?.length === 0 && <p className="muted">No groups yet. Create one, or open an invite link.</p>}
        <ul className="group-names">
          {groups?.map((g) => (
            <li key={g.group_id}>
              <button className={g.group_id === selected ? 'on' : ''} aria-current={g.group_id === selected} onClick={() => setSelected(g.group_id)}>
                <span className="grow">{g.name}</span>
                <span className="muted small">{g.member_count} {g.member_count === 1 ? 'member' : 'members'}</span>
                {g.unread > 0 && g.group_id !== selected && <span className="badge bad" aria-label={`${g.unread} unread`}>{g.unread}</span>}
              </button>
            </li>
          ))}
        </ul>
      </aside>
      {open ? (
        <GroupPage
          key={open.group_id}
          group={open}
          onBack={() => setSelected(null)}
          onChanged={reload}
          onLeft={() => {
            setSelected(null)
            reload()
          }}
        />
      ) : (
        <section className="card panel center muted">Pick a group to see its bucket and chat.</section>
      )}
    </main>
  )
}

function GroupPage({ group, onBack, onChanged, onLeft }: { group: GroupSummary; onBack: () => void; onChanged: () => void; onLeft: () => void }) {
  const [tab, setTab] = useState<Tab>('cart')
  const [gone, setGone] = useState(false)
  const [onGone] = useState(() => () => setGone(true))
  const version = useGroupChanges(group.group_id, onGone)
  const base = `/api/groups/${group.group_id}`

  if (gone)
    return (
      <section className="card panel center">
        <div>
          <p>You are no longer in this group.</p>
          <button className="btn" onClick={onLeft}>OK</button>
        </div>
      </section>
    )
  return (
    <section className="card group-page" aria-label={group.name}>
      <div className="chat-head">
        <button type="button" className="btn ghost small group-back" onClick={onBack}>← Groups</button>
        <h3>{group.name}</h3>
      </div>
      <div className="tabs" role="tablist">
        {(['cart', 'chat', 'info'] as const).map((t) => (
          <button key={t} role="tab" aria-selected={tab === t} onClick={() => setTab(t)}>
            {t === 'cart' ? 'Bucket' : t === 'chat' ? `Chat${group.unread && tab !== 'chat' ? ` (${group.unread})` : ''}` : 'Group info'}
          </button>
        ))}
      </div>
      {tab === 'cart' && <GroupCartTab base={base} version={version} />}
      {tab === 'chat' && <GroupChatTab base={base} version={version} onRead={onChanged} />}
      {tab === 'info' && <GroupInfoTab base={base} version={version} onChanged={onChanged} onLeft={onLeft} />}
    </section>
  )
}
