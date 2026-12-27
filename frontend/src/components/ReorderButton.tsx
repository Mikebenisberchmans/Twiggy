import { useState } from 'react'
import { api, ApiError } from '../api'
import type { RankedDish } from '../types'

/** Adds one portion through the ordinary bucket endpoint, so every cart rule applies. */
export function ReorderButton({
  dish,
  inCart,
  onAdded,
}: {
  dish: RankedDish
  inCart: boolean
  onAdded: () => void
}) {
  const [busy, setBusy] = useState(false)
  const [conflict, setConflict] = useState(false)
  const [error, setError] = useState('')

  async function add(replace: boolean) {
    setBusy(true)
    setError('')
    try {
      await api('/api/cart/items', {
        method: 'POST',
        json: { dish_id: dish.dish_id, replace_cart: replace },
      })
      setConflict(false)
      onAdded()
    } catch (e) {
      if (e instanceof ApiError && e.code === 'CART_RESTAURANT_CONFLICT') setConflict(true)
      else setError(e instanceof Error ? e.message : 'Could not add this dish')
    } finally {
      setBusy(false)
    }
  }

  return (
    <>
      <button
        className="btn ghost small"
        disabled={busy || inCart || !!dish.unavailable_reason}
        onClick={() => add(false)}
        aria-label={`Reorder ${dish.name} from ${dish.restaurant_name}`}
      >
        {inCart ? 'In bucket' : 'Reorder'}
      </button>
      {conflict && !inCart && (
        <div className="warn reorder-note">
          Your bucket has another restaurant's food. Empty it and add this instead?
          <div className="row">
            <button className="btn small" disabled={busy} onClick={() => add(true)}>
              Replace bucket
            </button>
            <button className="btn ghost small" disabled={busy} onClick={() => setConflict(false)}>
              Keep bucket
            </button>
          </div>
        </div>
      )}
      {error && (
        <div className="error small reorder-note" role="alert">
          {error}
        </div>
      )}
    </>
  )
}
