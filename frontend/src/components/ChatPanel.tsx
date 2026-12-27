import { FoodLoader } from './FoodLoader'
import { Icon } from './Icon'
import { useCallback, useEffect, useRef, useState } from 'react'
import { api, streamSSE, type SseEvent } from '../api'
import type { ChatItem, Preview, ToolTrace, VoicePrefs } from '../types'
import { LiveSpeech, type LiveHandle } from './LiveSpeech'
import { OrderTracker } from './OrderTracker'

const CART_TOOLS = new Set(['add_to_cart', 'place_order', 'cancel_order', 'preview_order'])
const PREVIEW_TOOLS = new Set(['preview_order', 'preview_group_order'])
const SUGGESTIONS = [
  'order something spicy under ₹300 that arrives in 30 minutes, no peanuts',
  'a light lunch',
  'chicken biryani for two',
  'something nice',
]

interface SavedMessage {
  role: 'user' | 'assistant' | 'tool'
  content?: string
  name?: string
  args?: Record<string, unknown>
  ok?: boolean
  data?: Record<string, unknown>
}

function fromSaved(msgs: SavedMessage[], awaiting: boolean): ChatItem[] {
  const items: ChatItem[] = msgs.map((m, i) =>
    m.role === 'user'
      ? { kind: 'user', text: m.content ?? '' }
      : m.role === 'assistant'
        ? { kind: 'assistant', text: m.content ?? '' }
        : {
            kind: 'tool',
            trace: {
              id: `saved-${i}`,
              name: m.name ?? 'tool',
              args: m.args ?? {},
              status: m.ok ? 'ok' : 'error',
              data: m.data,
            },
          },
  )
  if (awaiting) {
    const last = [...msgs].reverse().find((m) => m.role === 'tool' && PREVIEW_TOOLS.has(m.name ?? '') && m.ok)
    if (Array.isArray(last?.data?.items)) items.push({ kind: 'preview', preview: last!.data as unknown as Preview, resolved: false })
  }
  return items
}

export function ChatPanel({
  prefs,
  live,
  onVoice,
  onSuggestions,
  onExitLive,
  onOpenSession,
  cartEdits,
  onTurnDone,
  onCartMayHaveChanged,
  onOrderPlaced,
  onProfileMayHaveChanged,
}: {
  prefs: VoicePrefs
  /** Voice mode: show the mic bar and read replies aloud. */
  live: boolean
  onVoice?: () => void
  onSuggestions?: () => void
  onExitLive: () => void
  onOpenSession: (sessionId: string) => void
  /** Counts bucket changes made outside the chat; any open preview is then out of date. */
  cartEdits: number
  onTurnDone: (sessionId: string | null) => void
  onCartMayHaveChanged: () => void
  onOrderPlaced: () => void
  onProfileMayHaveChanged: () => void
}) {
  const [items, setItems] = useState<ChatItem[]>([])
  const [input, setInput] = useState('')
  const [busy, setBusy] = useState(false)
  const sessionRef = useRef<string | null>(localStorage.getItem('twiggy_session'))
  const bottomRef = useRef<HTMLDivElement>(null)
  const inputRef = useRef<HTMLInputElement>(null)
  const liveRef = useRef<LiveHandle>(null)
  const request = useRef<AbortController | null>(null)
  const [history, setHistory] = useState<{ id: string; title: string }[]>([])
  const [finished, setFinished] = useState(0)

  // A reply still streaming into a closed chat must not touch the new one. The server saves it anyway.
  useEffect(() => () => request.current?.abort(), [])

  useEffect(() => {
    api<{ id: string; title: string }[]>('/api/chat/sessions')
      .then((rows) => setHistory(Array.isArray(rows) ? rows : []))
      .catch(() => undefined)
  }, [finished])
  const [seenEdits, setSeenEdits] = useState(cartEdits)
  if (seenEdits !== cartEdits) {
    // Adjusted during render (not in an effect): the bucket changed, so old previews are stale.
    setSeenEdits(cartEdits)
    setItems((prev) => prev.map((it) => (it.kind === 'preview' ? { ...it, resolved: true } : it)))
  }

  useEffect(() => {
    const sid = sessionRef.current
    if (!sid) return
    api<{ messages: SavedMessage[]; gate: { stage?: string } }>(`/api/chat/sessions/${sid}`)
      .then((s) => setItems(fromSaved(s.messages, s.gate?.stage === 'AWAIT_CONFIRM')))
      .catch(() => {
        sessionRef.current = null
        localStorage.removeItem('twiggy_session')
      })
  }, [])

  useEffect(() => {
    bottomRef.current?.scrollIntoView({ behavior: 'smooth' })
  }, [items])

  const handle = useCallback(
    (e: SseEvent) => {
      switch (e.type) {
        case 'session':
          sessionRef.current = e.session_id as string
          localStorage.setItem('twiggy_session', e.session_id as string)
          break
        case 'text':
          setItems((prev) => {
            const last = prev[prev.length - 1]
            if (last?.kind === 'assistant' && last.streaming)
              return [...prev.slice(0, -1), { ...last, text: last.text + (e.delta as string) }]
            return [...prev, { kind: 'assistant', text: e.delta as string, streaming: true }]
          })
          break
        case 'tool_call': {
          const trace: ToolTrace = {
            id: e.id as string,
            name: e.name as string,
            args: (e.args as Record<string, unknown>) ?? {},
            status: 'running',
          }
          setItems((prev) => [...closeStreaming(prev), { kind: 'tool', trace }])
          break
        }
        case 'tool_result': {
          const ok = e.ok as boolean
          const data = e.data as Record<string, unknown>
          setItems((prev) => {
            const next = prev.map((it) =>
              it.kind === 'tool' && it.trace.id === e.id
                ? { ...it, trace: { ...it.trace, status: ok ? ('ok' as const) : ('error' as const), data } }
                : it,
            )
            if (ok && PREVIEW_TOOLS.has(e.name as string))
              return [
                ...next.map((it) => (it.kind === 'preview' ? { ...it, resolved: true } : it)),
                { kind: 'preview', preview: data as unknown as Preview, resolved: false },
              ]
            return next
          })
          if (CART_TOOLS.has(e.name as string)) onCartMayHaveChanged()
          if (ok && e.name === 'update_preferences') {
            // The server has dropped any open preview; grey it out here too.
            setItems((prev) => prev.map((it) => (it.kind === 'preview' ? { ...it, resolved: true } : it)))
            onProfileMayHaveChanged()
            onCartMayHaveChanged()
          }
          break
        }
        case 'order':
          setItems((prev) => [
            ...prev.map((it) => (it.kind === 'preview' ? { ...it, resolved: true } : it)),
            { kind: 'order', orderId: (e.order as { order_id: string }).order_id },
          ])
          onOrderPlaced()
          break
        case 'done':
          setItems((prev) => closeStreaming(prev))
          onCartMayHaveChanged()
          onTurnDone(sessionRef.current)
          break
        case 'error':
          setItems((prev) => [...closeStreaming(prev), { kind: 'error', text: e.message as string }])
          break
      }
    },
    [onCartMayHaveChanged, onOrderPlaced, onProfileMayHaveChanged, onTurnDone],
  )

  const send = useCallback(
    async (text: string, action?: 'confirm', voice = false): Promise<string | null> => {
      if (busy || (!text.trim() && !action)) return null
      setBusy(true)
      setItems((prev) => [
        ...prev.map((it) => (it.kind === 'preview' && action ? { ...it, resolved: true } : it)),
        { kind: 'user', text: action ? 'Yes, place the order' : text },
      ])
      const ctl = (request.current = new AbortController())
      let reply = ''
      let failed = false
      const json = {
        message: text,
        session_id: sessionRef.current,
        action,
        language: prefs.language,
        input_mode: voice ? 'voice' : 'text',
        live,
      }
      try {
        await streamSSE(
          '/api/chat',
          { method: 'POST', json },
          (e) => {
            if (ctl.signal.aborted) return
            if (e.type === 'text') reply += e.delta as string
            if (e.type === 'text_break') reply += ' '
            if (e.type === 'error') failed = true
            handle(e)
          },
          ctl.signal,
        )
      } catch (err) {
        failed = true
        if (!ctl.signal.aborted)
          setItems((prev) => [...prev, { kind: 'error', text: err instanceof Error ? err.message : 'Connection lost' }])
      } finally {
        setBusy(false)
        setFinished((n) => n + 1)
      }
      return failed ? null : reply
    },
    [busy, handle, live, prefs.language],
  )

  async function confirmOrder() {
    const reply = await send('', 'confirm')
    if (reply) liveRef.current?.speak(reply)
  }

  function newChat() {
    sessionRef.current = null
    localStorage.removeItem('twiggy_session')
    setItems([])
    onTurnDone(null)
  }

  return (
    <section className={`card chat ${live ? 'voice' : ''}`}>
      <div className="chat-head">
        <h3 className="genie-title">Genie</h3>
        <div className="chat-actions">
          {history.length > 0 && (
            <select
              aria-label="Chat history"
              className="history"
              value=""
              disabled={busy}
              onChange={(e) => onOpenSession(e.target.value)}
            >
              <option value="" disabled>History</option>
              {history.map((h) => (
                <option key={h.id} value={h.id}>{h.title}</option>
              ))}
            </select>
          )}
          <button className="btn ghost small" onClick={newChat} disabled={busy}>New chat</button>
        </div>
      </div>
      <div className="messages">
        {items.length === 0 && (
          <div className="empty">
            <p>Hi! Tell me what you feel like eating. I know your diet and allergies.</p>
            <div className="chips">
              {SUGGESTIONS.map((s) => (
                <button key={s} className="chip" onClick={() => send(s)}>{s}</button>
              ))}
            </div>
          </div>
        )}
        {items.map((it, i) => {
          if (it.kind !== 'tool') return <Item key={i} item={it} busy={busy} onConfirm={confirmOrder} onSuggestions={() => onSuggestions?.()} />
          // One strip per turn, drawn where that turn's latest call is.
          let end = items.findIndex((x, j) => j > i && x.kind === 'user')
          if (end < 0) end = items.length
          if (items.slice(i + 1, end).some((x) => x.kind === 'tool')) return null
          let start = i
          while (start > 0 && items[start - 1].kind !== 'user') start--
          return <ToolStrip key={i} traces={items.slice(start, i + 1).flatMap((x) => (x.kind === 'tool' ? [x.trace] : []))} />
        })}
        {busy && <div className="typing muted small">Genie is working…</div>}
        <div ref={bottomRef} />
      </div>
      {live && (
        <LiveSpeech
          ref={liveRef}
          prefs={prefs}
          busy={busy}
          onUtterance={(text) => send(text, undefined, true)}
          onEdit={(text) => {
            setInput(text)
            onExitLive()
            setTimeout(() => inputRef.current?.focus())
          }}
          onExit={onExitLive}
        />
      )}
      <form
        className="composer"
        onSubmit={(e) => {
          e.preventDefault()
          const t = input
          setInput('')
          void send(t)
        }}
      >
        <input
          ref={inputRef}
          value={input}
          onChange={(e) => setInput(e.target.value)}
          placeholder="e.g. paneer biryani under ₹300, no dairy"
          maxLength={2000}
          disabled={busy}
          autoFocus
        />
        <button type="button" className="mic-btn" aria-label="Live Speech Mode" onClick={onVoice}><Icon name="mic" /></button>
        <button className="btn" disabled={busy || !input.trim()}><Icon name="send" /> Send</button>
      </form>
    </section>
  )
}

function closeStreaming(items: ChatItem[]): ChatItem[] {
  return items.map((it) => (it.kind === 'assistant' && it.streaming ? { ...it, streaming: false } : it))
}

function Item({
  item,
  busy,
  onConfirm,
  onSuggestions,
}: {
  item: ChatItem
  busy: boolean
  onConfirm: () => void
  onSuggestions: () => void
}) {
  switch (item.kind) {
    case 'user':
      return <div className="msg user">{item.text}</div>
    case 'assistant':
      return <div className="msg bot">{renderMarkdownLite(item.text)}{item.streaming && <span className="cursor" />}</div>
    case 'error':
      return <div className="msg error">{item.text}</div>
    case 'tool':
      return null
    case 'order':
      return (
        <div className="msg card-msg">
          <div className="good-title">Order placed</div>
          <OrderTracker orderId={item.orderId} />
        </div>
      )
    case 'preview': {
      const p = item.preview
      return (
        <div className={`msg card-msg preview ${item.resolved ? 'resolved' : ''}`}>
          <div className="row between">
            <strong>
              {p.group_name ? `Group order preview · ${p.group_name}` : 'Order preview'} · {p.restaurant_name}
            </strong>
            <span className="muted small">ETA ~{p.eta_minutes} min</span>
          </div>
          <ul className="lines">
            {p.items.map((i) => (
              <li key={i.dish_id}>
                <span className="grow">{i.quantity}× {i.name}</span>
                <span>₹{i.line_total}</span>
              </li>
            ))}
          </ul>
          <div className="totals"><span>Total</span><strong>₹{p.total}</strong></div>
          {p.shares && (
            <div className="small">Each pays: {p.shares.map((s) => `${s.is_you ? 'You' : s.name} ₹${s.amount}`).join(', ')}</div>
          )}
          <div className="muted small">Deliver to: {p.delivery_address}</div>
          {p.junk && (p.junk.week_limit != null || p.junk.month_limit != null || p.junk.this_order > 0) && (
            <div className="muted small">
              Junk in this order: {p.junk.this_order} · week {p.junk.week_used}/{p.junk.week_limit ?? '∞'} · month{' '}
              {p.junk.month_used}/{p.junk.month_limit ?? '∞'} so far
            </div>
          )}
          {p.warnings?.map((w) => (
            <div key={w.code} className="warn">⚠ {w.message}</div>
          ))}
          {!item.resolved && (
            <div className="row">
              <button className="btn" disabled={busy} onClick={onConfirm}>Confirm order</button>
              <button className="btn ghost" disabled={busy} onClick={onSuggestions}>Go to Suggestions</button>
            </div>
          )}
        </div>
      )
    }
  }
}

/** Tool names and codes are fixed API identifiers; only what is shown says "bucket". */
const shown = (s: string) => s.replace(/cart/g, 'bucket').replace(/CART/g, 'BUCKET')

function ToolRow({ trace }: { trace: ToolTrace }) {
  const icon = trace.status === 'running' ? <FoodLoader /> : trace.status === 'ok' ? '✓' : '✗'
  const err = trace.status === 'error' ? ((trace.data?.error as { code?: string })?.code ?? 'error') : ''
  return (
    <span className={`tool ${trace.status}`}>
      <span className="tool-icon">{icon}</span>
      <code>{shown(trace.name)}</code>
      {err && <span className="badge bad">{shown(err)}</span>}
    </span>
  )
}

/** One quiet pill for the call in progress; parameters appear only on request. */
function ToolStrip({ traces }: { traces: ToolTrace[] }) {
  const [open, setOpen] = useState(false)
  const current = traces.findLast((t) => t.status === 'running') ?? traces[traces.length - 1]
  return (
    <div className="tool-strip">
      <div className="tool-pill">
        <ToolRow trace={current} />
        <button type="button" className="steps-toggle" aria-expanded={open} aria-label={open ? 'Hide tool details' : 'Show tool details'} onClick={() => setOpen(!open)}>
          <svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" strokeWidth="2.5" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
            <path d={open ? 'M6 15l6-6 6 6' : 'M6 9l6 6 6-6'} />
          </svg>
        </button>
      </div>
      {open &&
        traces.map((t) => (
          <div key={t.id} className="tool-params">
            <ToolRow trace={t} />
            <pre>{shown(JSON.stringify(t.args, null, 2))}</pre>
          </div>
        ))}
    </div>
  )
}

/** Just **bold** and line breaks; never raw HTML (model/tool text is untrusted). */
function renderMarkdownLite(text: string) {
  return text.split('\n').map((line, i) => (
    <p key={i}>
      {line.split(/(\*\*[^*]+\*\*)/g).map((part, j) =>
        part.startsWith('**') && part.endsWith('**') ? <strong key={j}>{part.slice(2, -2)}</strong> : part,
      )}
    </p>
  ))
}
