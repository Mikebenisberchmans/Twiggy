import { useEffect, useRef, useState } from 'react'
import { api, ApiError } from '../api'
import { SUITS, useWeather } from '../weather'
import { FavouriteList } from './FavouriteList'
import type { DayType, OverallSuggestions, QuerySuggestions, SuggestedDish } from '../types'

type Tab = 'overall' | 'query'

export function SuggestionsPanel({
  sessionId,
  turn,
  refreshKey,
  cartDishIds,
  onAdded,
  onFresh,
  city = '',
}: {
  city?: string
  /** Called when a new search has dishes to show. */
  onFresh?: () => void
  sessionId: string | null
  /** Bumps when a chat turn finishes, i.e. when a new search may exist. */
  turn: number
  /** Changes when the profile or order history changes. */
  refreshKey: string
  cartDishIds: Set<string>
  onAdded: () => void
}) {
  const [tab, setTab] = useState<Tab>('overall')
  const [day, setDay] = useState<DayType | null>(null) // null = today
  const [overall, setOverall] = useState<OverallSuggestions | null>(null)
  const [query, setQuery] = useState<QuerySuggestions | null>(null)
  const [failed, setFailed] = useState({ overall: false, query: false })
  const lastKey = useRef<string | null>(null)

  useEffect(() => {
    let stale = false
    api<OverallSuggestions>(`/api/suggestions/overall${day ? `?day=${day}` : ''}`)
      .then((r) => {
        if (stale) return
        setOverall(r)
        setFailed((f) => ({ ...f, overall: false }))
      })
      .catch(() => {
        if (!stale) setFailed((f) => ({ ...f, overall: true }))
      })
    return () => {
      stale = true
    }
  }, [day, refreshKey])

  useEffect(() => {
    let stale = false
    const request = sessionId
      ? api<QuerySuggestions>(`/api/suggestions/query?session_id=${sessionId}`)
      : Promise.resolve(null)
    request
      .then((r) => {
        if (stale) return
        setQuery(r)
        setFailed((f) => ({ ...f, query: false }))
        // Show the tab by itself when Genie has just searched for something new.
        if (r?.key && r.key !== lastKey.current) {
          setTab('query')
          onFresh?.()
        }
        lastKey.current = r?.key ?? null
      })
      .catch((e) => {
        if (stale) return
        setQuery(null)
        setFailed((f) => ({ ...f, query: !(e instanceof ApiError && e.status === 404) }))
      })
    return () => {
      stale = true
    }
  }, [sessionId, turn, refreshKey, onFresh])

  const weather = useWeather(city)
  const all = overall ? [...overall.usuals, ...overall.from_favourites, ...overall.top_rated] : []
  const forWeather = weather
    ? [...new Map(all.filter((d) => SUITS[weather.climate].test(d.name)).map((d) => [d.dish_id, d])).values()]
    : []

  const row = (d: SuggestedDish) => (
    <DishRow key={d.dish_id} dish={d} inCart={cartDishIds.has(d.dish_id)} onAdded={onAdded} />
  )

  return (
    <aside className="card suggest" data-climate={weather?.climate} aria-label="Suggestions">
      <div className="tabs" role="tablist">
        <button role="tab" aria-selected={tab === 'overall'} onClick={() => setTab('overall')}>
          For you
        </button>
        <button role="tab" aria-selected={tab === 'query'} onClick={() => setTab('query')}>
          This search
        </button>
      </div>
      <div className="suggest-body" role="tabpanel">
        {tab === 'overall' ? (
          <>
            {failed.overall && <p className="error">Couldn't load suggestions. Reload to try again.</p>}
            {weather && (
              <section className="weather">
                <h4>
                  {weather.climate === 'hot' ? 'Hot' : weather.climate === 'chill' ? 'Chilly' : 'Mild'} in {city}, {weather.temp}°C
                </h4>
                {forWeather.length ? (
                  <ul className="dishes">{forWeather.map(row)}</ul>
                ) : (
                  <p className="muted small">None of your suggestions match this weather yet.</p>
                )}
              </section>
            )}
            {overall ? (
              <Overall data={overall} onDay={setDay} row={row} />
            ) : (
              !failed.overall && <p className="muted">Loading…</p>
            )}
          </>
        ) : (
          <>
            {failed.query && <p className="error">Couldn't load other options. Send another message to retry.</p>}
            {!failed.query && !query?.key && (
              <p className="muted">Ask Genie for a dish, such as “biryani”, and the other options appear here.</p>
            )}
            {query?.key && <ForQuery data={query} row={row} />}
          </>
        )}
      </div>
    </aside>
  )
}

function Overall({
  data,
  onDay,
  row,
}: {
  data: OverallSuggestions
  onDay: (d: DayType) => void
  row: (d: SuggestedDish) => React.ReactNode
}) {
  const pref = data.preferences[data.day_type]
  return (
    <>
      <div className="chips">
        {(['weekday', 'weekend'] as const).map((d) => (
          <button key={d} className={`chip ${data.day_type === d ? 'on' : ''}`} onClick={() => onDay(d)}>
            {d === 'weekday' ? 'Weekdays' : 'Weekends'}
            {data.today === d && ' (today)'}
          </button>
        ))}
      </div>
      <p className="muted small pref">
        {pref.order_count === 0
          ? `No ${data.day_type} orders yet. Your habits will show up here after you order.`
          : `${pref.order_count} ${data.day_type} order${pref.order_count > 1 ? 's' : ''}, mostly ${pref.top_cuisines.join(', ')}, about ₹${pref.average_total} each.`}
      </p>
      {data.usuals.length > 0 && (
        <section>
          <h4>Your {data.day_type} usuals</h4>
          <ul className="dishes">{data.usuals.map(row)}</ul>
        </section>
      )}
      {(data.favourites.restaurants.length > 0 || data.favourites.dishes.length > 0) && (
        <section>
          <h4>Your favourites</h4>
          <FavouriteList favourites={data.favourites} />
        </section>
      )}
      {data.from_favourites.length > 0 && (
        <section>
          <h4>Try next, based on your favourites</h4>
          <ul className="dishes">{data.from_favourites.map(row)}</ul>
        </section>
      )}
      <section>
      <h4>Top rated for you</h4>
      {data.top_rated.length === 0 ? (
        <p className="muted small">Nothing open nearby fits your diet and budget right now.</p>
      ) : (
        <ul className="dishes">{data.top_rated.map(row)}</ul>
      )}
      </section>
    </>
  )
}

function ForQuery({ data, row }: { data: QuerySuggestions; row: (d: SuggestedDish) => React.ReactNode }) {
  return (
    <>
      <p className="asked">“{data.query_text}”</p>
      {data.picked.length > 0 && <p className="muted small">Genie picked {data.picked.join(', ')}.</p>}
      {data.groups.length === 0 && <p className="muted small">No other dishes match this search.</p>}
      {data.groups.map((g) => (
        <section key={g.label}>
          <h4>{g.label}</h4>
          {g.total_matches > g.dishes.length && (
            <p className="muted small">
              Showing {g.dishes.length} of {g.total_matches} other matches.
            </p>
          )}
          <ul className="dishes">{g.dishes.map(row)}</ul>
        </section>
      ))}
    </>
  )
}

function DishRow({ dish, inCart, onAdded }: { dish: SuggestedDish; inCart: boolean; onAdded: () => void }) {
  const [busy, setBusy] = useState(false)
  const [conflict, setConflict] = useState(false)
  const [error, setError] = useState('')

  async function add(replace: boolean) {
    setBusy(true)
    setError('')
    try {
      await api('/api/cart/items', { method: 'POST', json: { dish_id: dish.dish_id, replace_cart: replace } })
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
    <li>
      <div className="dish-main">
        <div className="grow">
          {dish.reason && <div className="reason small">{dish.reason}</div>}
          <div className="dish-name">{dish.name}</div>
          <div className="muted small">{dish.restaurant_name}</div>
          <div className="small">
            ★ {dish.rating.toFixed(1)}, ₹{dish.price}, {dish.eta_minutes} min
            {dish.times_ordered > 0 && <span className="muted">, ordered {dish.times_ordered}×</span>}
          </div>
        </div>
        <button
          className="btn ghost small"
          disabled={busy || inCart}
          onClick={() => add(false)}
          aria-label={`Add ${dish.name} from ${dish.restaurant_name}`}
        >
          {inCart ? 'In bucket' : 'Add'}
        </button>
      </div>
      {conflict && !inCart && (
        <div className="warn">
          Your bucket has another restaurant's food. Empty it and add this instead?
          <div className="row">
            <button className="btn small" disabled={busy} onClick={() => add(true)}>Replace bucket</button>
            <button className="btn ghost small" disabled={busy} onClick={() => setConflict(false)}>Keep bucket</button>
          </div>
        </div>
      )}
      {error && <div className="error small">{error}</div>}
    </li>
  )
}
