import { Icon } from './Icon'
import { api } from '../api'
import type { Cart } from '../types'

export function CartPanel({ cart, onChanged }: { cart: Cart | null; onChanged: () => void }) {
  async function setQty(dishId: string, quantity: number) {
    await api('/api/cart/items', { method: 'POST', json: { dish_id: dishId, quantity, mode: 'set' } })
    onChanged()
  }
  const empty = !cart || cart.items.length === 0
  return (
    <section className="card panel">
      <h3><Icon name="basket" /> Your cart</h3>
      {cart?.junk && (cart.junk.week_limit != null || cart.junk.month_limit != null) && (
        <div className="muted small">
          Junk food: {cart.junk.week_used}/{cart.junk.week_limit ?? '∞'} this week · {cart.junk.month_used}/
          {cart.junk.month_limit ?? '∞'} this month
        </div>
      )}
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
                  <button onClick={() => setQty(i.dish_id, i.quantity - 1)} aria-label="less">−</button>
                  <span>{i.quantity}</span>
                  <button onClick={() => setQty(i.dish_id, i.quantity + 1)} aria-label="more">+</button>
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
