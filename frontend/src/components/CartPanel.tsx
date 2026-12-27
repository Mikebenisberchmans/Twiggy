import { useRef, useState } from 'react'
import { Icon } from './Icon'
import { api } from '../api'
import type { Cart } from '../types'

export function CartPanel({ cart, onChanged }: { cart: Cart | null; onChanged: () => unknown }) {
  // Quantities the person has clicked but the server has not confirmed yet.
  const [pending, setPending] = useState<Record<string, number>>({})
  const [failed, setFailed] = useState('')
  const queue = useRef(Promise.resolve())
  const waiting = useRef(0)
  function setQty(dishId: string, quantity: number) {
    setPending((p) => ({ ...p, [dishId]: Math.max(0, quantity) }))
    setFailed('')
    waiting.current++
    // One request at a time, so quick clicks reach the server in order.
    queue.current = queue.current.then(async () => {
      try {
        await api('/api/cart/items', { method: 'POST', json: { dish_id: dishId, quantity: Math.max(0, quantity), mode: 'set' } })
      } catch (e) {
        setFailed(e instanceof Error ? e.message : 'Could not update the bucket')
      }
      if (--waiting.current > 0) return
      await onChanged()
      if (waiting.current === 0) setPending({})
    })
  }
  const empty = !cart || cart.items.length === 0
  return (
    <section className="card panel">
      <h3><Icon name="basket" /> Your bucket</h3>
      {cart?.junk && (cart.junk.week_limit != null || cart.junk.month_limit != null) && (
        <div className="muted small">
          Junk food: {cart.junk.week_used}/{cart.junk.week_limit ?? '∞'} this week · {cart.junk.month_used}/
          {cart.junk.month_limit ?? '∞'} this month
        </div>
      )}
      {failed && <div className="error small" role="alert">{failed}</div>}
      {empty ? (
        <p className="muted">Empty. Ask Genie for something tasty.</p>
      ) : (
        <>
          <div className="muted small">{cart.restaurant_name}</div>
          <ul className="lines">
            {cart.items.map((i) => (
              <li key={i.dish_id}>
                <div className="grow">
                  <div>{i.name}</div>
                  <div className="muted small">₹{i.unit_price} · spice {i.spice_level}/5</div>
                </div>
                <div className="qty">
                  <button onClick={() => setQty(i.dish_id, (pending[i.dish_id] ?? i.quantity) - 1)} aria-label="less">−</button>
                  <span>{pending[i.dish_id] ?? i.quantity}</span>
                  <button onClick={() => setQty(i.dish_id, (pending[i.dish_id] ?? i.quantity) + 1)} aria-label="more">+</button>
                </div>
                <div className="price">₹{i.line_total}</div>
              </li>
            ))}
          </ul>
          <div className="totals">
            <span>Total</span>
            <strong>₹{cart.total}</strong>
          </div>
          {cart.eta_minutes != null && <div className="muted small">ETA ~{cart.eta_minutes} min</div>}
          {cart.warnings.map((w) => (
            <div key={w.code} className="warn">⚠ {w.message}</div>
          ))}
        </>
      )}
    </section>
  )
}
