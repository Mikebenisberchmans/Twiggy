import { useState } from 'react'
import { api } from '../../api'
import type { GroupCart, GroupPreview, Menu, MenuSearch, Order, Share } from '../../types'
import { OrderTracker } from '../OrderTracker'
import { useAction, useLoad } from './useLoad'

const rupees = (n: number) => `₹${n.toLocaleString('en-IN')}`

export function GroupCartTab({ base, version }: { base: string; version: number }) {
  const { data: cart, error, reload } = useLoad<GroupCart>(`${base}/cart`, version)
  const action = useAction()
  const [placed, setPlaced] = useState<string | null>(null)

  const change = (dishId: string, quantity: number, memberId?: string) =>
    action.run(async () => {
      await api(`${base}/cart/items`, { method: 'POST', json: { dish_id: dishId, quantity, mode: 'set', member_id: memberId } })
      reload()
    })

  if (!cart) return <div className="group-body muted">{error || 'Loading…'}</div>
  return (
    <div className="group-body">
      {placed && (
        <div className="card-msg msg">
          <div className="good-title">Group order placed</div>
          <OrderTracker orderId={placed} />
        </div>
      )}
      {cart.items.length === 0 ? (
        <p className="muted">The group bucket is empty.</p>
      ) : (
        <>
          <div className="muted small">
            {cart.restaurant_name}
            {cart.eta_minutes != null && ` · ETA ~${cart.eta_minutes} min`}
          </div>
          <ul className="lines">
            {cart.items.map((i) => (
              <li key={`${i.member_id}:${i.dish_id}`}>
                <div className="grow">
                  <div>{i.name}</div>
                  <div className="muted small">{i.yours ? 'You' : i.member_name} · ₹{i.unit_price}</div>
                  {i.your_allergens.length > 0 && <div className="warn">⚠ Contains {i.your_allergens.join(', ')} (your allergen)</div>}
                </div>
                {i.yours ? (
                  <div className="qty">
                    <button disabled={action.busy} onClick={() => change(i.dish_id, i.quantity - 1)} aria-label={`less ${i.name}`}>−</button>
                    <span>{i.quantity}</span>
                    <button disabled={action.busy} onClick={() => change(i.dish_id, i.quantity + 1)} aria-label={`more ${i.name}`}>+</button>
                  </div>
                ) : (
                  <span>{i.quantity}×</span>
                )}
                <div className="price">₹{i.line_total}</div>
                {!i.yours && i.can_remove && (
                  <button className="link" disabled={action.busy} aria-label={`Remove ${i.member_name}'s ${i.name}`} onClick={() => change(i.dish_id, 0, i.member_id)}>Remove</button>
                )}
              </li>
            ))}
          </ul>
          <div className="totals"><span>Total</span><strong>{rupees(cart.total)}</strong></div>
          {cart.budget != null && <div className="muted small">Budget per checkout: {rupees(cart.budget)}</div>}
          {cart.pending_shares.length === 0 && (
            <p className="contribution">
              Your contribution (estimate): <strong>{rupees(cart.your_estimated_share)}</strong>
              <span className="muted small"> · final once the admin picks who splits</span>
            </p>
          )}
        </>
      )}
      {cart.warnings.map((w) => (
        <div key={w.code + w.message} className="warn">⚠ {w.message}</div>
      ))}
      {action.error && <div className="error" role="alert">{action.error}</div>}
      {cart.pending_shares.length > 0 && (
        <div className="card-msg msg preview">
          <strong>About to be ordered</strong>
          <Shares shares={cart.pending_shares} />
        </div>
      )}
      {cart.is_admin && cart.items.length > 0 && (
        <Checkout
          base={base}
          cart={cart}
          onChanged={reload}
          onPlaced={(id) => {
            setPlaced(id)
            reload()
          }}
        />
      )}
      {cart.delivery_address ? (
        <AddFood base={base} lockedTo={cart.restaurant_id} onAdded={reload} />
      ) : (
        <p className="warn">{cart.is_admin ? 'Set the delivery address in Group info to start adding food.' : 'The admin has to set the delivery address first.'}</p>
      )}
    </div>
  )
}

function Shares({ shares }: { shares: Share[] }) {
  return (
    <ul className="lines">
      {shares.map((s) => (
        <li key={s.member_id}>
          <span className="grow">
            {s.is_you ? <strong>Your contribution</strong> : s.name}
            {!s.in_split && <span className="muted small"> · treated</span>}
          </span>
          <span>{rupees(s.amount)}</span>
        </li>
      ))}
    </ul>
  )
}

function Checkout({ base, cart, onChanged, onPlaced }: { base: string; cart: GroupCart; onChanged: () => void; onPlaced: (orderId: string) => void }) {
  // Ticked by default: everyone with food in the cart.
  const [overrides, setOverrides] = useState<Record<string, boolean>>({})
  const [preview, setPreview] = useState<{ data: GroupPreview; of: string } | null>(null)
  const action = useAction()
  const eaters = new Set(cart.items.map((i) => i.member_id))
  const picked = cart.members.filter((m) => overrides[m.member_id] ?? eaters.has(m.member_id)).map((m) => m.member_id)
  // Anything that changes the bill or who pays it retires the preview on screen.
  const state = JSON.stringify([picked, cart.members.map((m) => m.member_id), cart.items.map((i) => [i.member_id, i.dish_id, i.quantity]), cart.budget, cart.delivery_address])
  const current = preview?.of === state ? preview.data : null

  const review = () =>
    action.run(async () => {
      const data = await api<GroupPreview>(`${base}/orders/preview`, { method: 'POST', json: { split_member_ids: picked } })
      setPreview({ data, of: state })
      onChanged()
    })

  const confirm = (p: GroupPreview) =>
    action.run(async () => {
      try {
        const order = await api<Order>('/api/group-orders', { method: 'POST', json: { confirmation_id: p.confirmation_id, acknowledge_warnings: true } })
        onPlaced(order.order_id)
      } finally {
        setPreview(null)
      }
    })

  return (
    <fieldset className="checkout">
      <legend>Checkout (admin)</legend>
      <div className="muted small">Who splits the bill?</div>
      <div className="ticks">
        {cart.members.map((m) => (
          <label key={m.member_id}>
            <input type="checkbox" checked={picked.includes(m.member_id)} onChange={(e) => setOverrides((o) => ({ ...o, [m.member_id]: e.target.checked }))} />
            {m.is_you ? 'You' : m.name}
          </label>
        ))}
      </div>
      {!current ? (
        <button className="btn" disabled={action.busy || picked.length === 0} onClick={review}>Review group order</button>
      ) : (
        <div>
          <div className="muted small">
            {current.restaurant_name} · {rupees(current.total)} · ETA ~{current.eta_minutes} min · to {current.delivery_address}
          </div>
          {current.warnings.map((w) => (
            <div key={w.code} className="warn">⚠ {w.message}</div>
          ))}
          <button className="btn" disabled={action.busy} onClick={() => confirm(current)}>
            Confirm group order · {rupees(current.total)}
          </button>
        </div>
      )}
      {action.error && <div className="error" role="alert">{action.error}</div>}
      <button className="link" disabled={action.busy} onClick={() => action.run(async () => { await api(`${base}/cart`, { method: 'DELETE' }); onChanged() })}>
        Clear the group bucket
      </button>
    </fieldset>
  )
}

function AddFood({ base, lockedTo, onAdded }: { base: string; lockedTo: string | null; onAdded: () => void }) {
  const [input, setInput] = useState('')
  const [query, setQuery] = useState('')
  const [picked, setPicked] = useState<string | null>(null)
  const restaurant = lockedTo ?? picked
  return (
    <div className="add-food">
      <h4>Add food</h4>
      {restaurant ? (
        <>
          {!lockedTo && <button className="link" onClick={() => setPicked(null)}>← All restaurants</button>}
          <MenuList base={base} restaurantId={restaurant} onAdded={onAdded} />
        </>
      ) : (
        <>
          <form
            className="row"
            onSubmit={(e) => {
              e.preventDefault()
              setQuery(input)
            }}
          >
            <input aria-label="Search food" placeholder="Search a dish, cuisine or restaurant" value={input} onChange={(e) => setInput(e.target.value)} />
            <button className="btn">Search</button>
          </form>
          <Restaurants base={base} query={query} onPick={setPicked} />
        </>
      )}
    </div>
  )
}

function Restaurants({ base, query, onPick }: { base: string; query: string; onPick: (id: string) => void }) {
  const { data, error } = useLoad<MenuSearch>(`${base}/restaurants?q=${encodeURIComponent(query)}`)
  if (!data) return <p className="muted">{error || 'Loading…'}</p>
  return (
    <ul className="dishes">
      {data.note && <li className="muted">{data.note}</li>}
      {data.restaurants.map((r) => (
        <li key={r.id}>
          <button className="link" onClick={() => onPick(r.id)}>{r.name}</button>
          <span className="muted small"> {r.cuisine} · ★ {r.rating}</span>
        </li>
      ))}
    </ul>
  )
}

function MenuList({ base, restaurantId, onAdded }: { base: string; restaurantId: string; onAdded: () => void }) {
  const { data, error } = useLoad<Menu>(`${base}/restaurants/${restaurantId}/menu`)
  const action = useAction()
  if (!data) return <p className="muted">{error || 'Loading…'}</p>
  return (
    <>
      <div className="muted small">{data.restaurant.name} · only dishes that suit your diet and allergies</div>
      {action.error && <div className="error" role="alert">{action.error}</div>}
      <ul className="dishes">
        {data.dishes.map((d) => (
          <li key={d.id} className="dish-main">
            <div className="grow">
              <div className="dish-name">{d.name}</div>
              <div className="muted small">₹{d.price} · spice {d.spice_level}/5</div>
            </div>
            <button
              className="btn small"
              disabled={action.busy}
              aria-label={`Add ${d.name}`}
              onClick={() => action.run(async () => { await api(`${base}/cart/items`, { method: 'POST', json: { dish_id: d.id } }); onAdded() })}
            >
              Add
            </button>
          </li>
        ))}
      </ul>
    </>
  )
}
