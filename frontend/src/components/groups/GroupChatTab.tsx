import { useEffect, useRef, useState } from 'react'
import { api } from '../../api'
import type { GroupMessage } from '../../types'
import { useAction, useLoad } from './useLoad'

export function GroupChatTab({ base, version, onRead }: { base: string; version: number; onRead: () => void }) {
  const { data: messages, error, reload } = useLoad<GroupMessage[]>(`${base}/messages`, version)
  const [input, setInput] = useState('')
  const action = useAction()
  const bottom = useRef<HTMLDivElement>(null)
  const latest = messages?.at(-1)?.id

  useEffect(() => {
    if (latest == null) return
    bottom.current?.scrollIntoView?.({ behavior: 'smooth' })
    api(`${base}/read`, { method: 'POST' }).then(onRead).catch(() => undefined)
  }, [latest, base, onRead])

  async function send() {
    const body = input
    await action.run(async () => {
      await api(`${base}/messages`, { method: 'POST', json: { body } })
      setInput('')
      reload()
    })
  }

  return (
    <>
      <div className="messages">
        {error && <div className="error">{error}</div>}
        {messages?.map((m) => {
          const remove = m.can_delete && (
            <button className="link small" onClick={() => action.run(async () => { await api(`${base}/messages/${m.id}`, { method: 'DELETE' }); reload() })}>
              Delete
            </button>
          )
          if (m.deleted) return <div key={m.id} className="notice muted small">Message deleted</div>
          if (m.kind !== 'text')
            return (
              <div key={m.id} className={`notice small ${m.kind === 'share' ? 'shared' : 'muted'}`}>
                {m.kind === 'share' && '📣 '}
                {m.body} {remove}
              </div>
            )
          return (
            <div key={m.id} className={`msg ${m.is_you ? 'user' : 'bot member'}`} data-initial={m.name?.[0]?.toUpperCase()}>
              <div className="who small">
                {m.is_you ? 'You' : m.name} · {new Date(m.created_at).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })} {remove}
              </div>
              {m.body}
            </div>
          )
        })}
        <div ref={bottom} />
      </div>
      {action.error && <div className="error group-error" role="alert">{action.error}</div>}
      <form
        className="composer"
        onSubmit={(e) => {
          e.preventDefault()
          void send()
        }}
      >
        <input aria-label="Message" placeholder="Message the group" value={input} maxLength={1000} onChange={(e) => setInput(e.target.value)} />
        <button className="btn" disabled={action.busy || !input.trim()}>Send</button>
      </form>
    </>
  )
}
