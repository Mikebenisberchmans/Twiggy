import { useEffect, useState } from 'react'
import { api, streamSSE } from '../api'
import type { Order, OrderStatus } from '../types'

const LABEL: Record<OrderStatus, string> = {
  PLACED: 'Placed',
  ACCEPTED: 'Accepted',
  PREPARING: 'Preparing',
  OUT_FOR_DELIVERY: 'On the way',
  DELIVERED: 'Delivered',
  CANCELLED: 'Cancelled',
}

// The bar shows three stages; the badge still names the exact status.
const STAGES = ['Placed / Preparing', 'Out for delivery', 'Delivered']
const STAGE: Record<OrderStatus, number> = { PLACED: 0, ACCEPTED: 0, PREPARING: 0, OUT_FOR_DELIVERY: 1, DELIVERED: 2, CANCELLED: -1 }

/** Live order card: status is pushed over SSE (/api/orders/:id/stream), no polling. */
export function OrderTracker({
  orderId,
  initial,
  compact,
}: {
  orderId: string
  initial?: Order
  compact?: boolean
}) {
  const [order, setOrder] = useState<Order | undefined>(initial)

  useEffect(() => {
    // A finished order never changes: don't hold a browser connection open for it.
    if (initial?.status === 'DELIVERED' || initial?.status === 'CANCELLED') return
    const ctl = new AbortController()
    let stopped = false
    const run = async () => {
      // Reconnect with exponential backoff if the stream drops before the order is final.
      for (let attempt = 0; !stopped; attempt++) {
        let final = false
        try {
          await streamSSE(`/api/orders/${orderId}/stream`, {}, (e) => {
            if (e.type === 'order') {
              const o = e as unknown as Order
              setOrder(o)
              final = o.status === 'DELIVERED' || o.status === 'CANCELLED'
            }
          }, ctl.signal)
          if (final) return
          attempt = 0
        } catch {
          if (ctl.signal.aborted) return
        }
        await new Promise((r) => setTimeout(r, Math.min(15000, 500 * 2 ** attempt)))
      }
    }
    void run()
    return () => {
      stopped = true
      ctl.abort()
    }
  }, [orderId, initial?.status])

  async function cancel() {
    setOrder(await api<Order>(`/api/orders/${orderId}/cancel`, { method: 'POST' }))
  }

  if (!order) return <div className="muted small">Loading {orderId}…</div>
  const idx = STAGE[order.status]
  const cancelled = order.status === 'CANCELLED'
  return (
    <div className={`order ${compact ? 'compact' : ''}`}>
      <div className="row between">
        <strong>{order.order_id}</strong>
        <span className={`badge ${cancelled ? 'bad' : order.status === 'DELIVERED' ? 'good' : ''}`}>
          {LABEL[order.status]}
        </span>
      </div>
      <div className="muted small">
        {order.restaurant_name} · ₹{order.total} · {order.items.map((i) => `${i.quantity}× ${i.name}`).join(', ')}
      </div>
      {order.group_name && (
        <div className="small">
          Group order · {order.group_name} · your contribution ₹{order.your_share ?? 0}
        </div>
      )}
      {!cancelled && (
        <div className="steps">
          {STAGES.map((s, i) => (
            <div key={s} className={`step ${i <= idx ? 'done' : ''}`} title={s} />
          ))}
        </div>
      )}
      {order.cancellable && (
        <button className="btn ghost small" onClick={cancel}>Cancel order</button>
      )}
    </div>
  )
}
