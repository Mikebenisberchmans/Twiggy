import { useEffect, useState } from 'react'
import { api } from '../api'
import type { Analytics, Period } from '../types'
import { ReorderButton } from './ReorderButton'

const PERIODS: { id: Period; label: string }[] = [
  { id: 'week', label: 'Week' },
  { id: 'month', label: 'Month' },
  { id: 'year', label: 'Year' },
  { id: 'overall', label: 'Overall' },
]

const rupees = (n: number) => `₹${n.toLocaleString('en-IN')}`
const count = (n: number, word: string) => `${n} ${word}${n === 1 ? '' : 's'}`

export function Dashboard({
  refreshKey,
  cartDishIds,
  onAdded,
  onClose,
}: {
  /** Changes when the profile or order history changes. */
  refreshKey: string
  cartDishIds: Set<string>
  onAdded: () => void
  onClose: () => void
}) {
  const [period, setPeriod] = useState<Period>('month')
  const [data, setData] = useState<Analytics | null>(null)
  const [failed, setFailed] = useState(false)
  const [attempt, setAttempt] = useState(0)

  useEffect(() => {
    let stale = false // a slow answer for an earlier filter must not replace a newer one
    api<Analytics>(`/api/analytics?period=${period}`)
      .then((r) => {
        if (stale) return
        setData(r)
        setFailed(false)
      })
      .catch(() => {
        if (!stale) setFailed(true)
      })
    return () => {
      stale = true
    }
  }, [period, refreshKey, attempt])

  const current = data?.period === period ? data : null

  return (
    <main className="dash" aria-label="Your dashboard">
      <div className="dash-inner">
        <div className="dash-head">
          <h2>Your food, in numbers</h2>
          <div className="chips" role="group" aria-label="Time period">
            {PERIODS.map((p) => (
              <button
                key={p.id}
                className={`chip ${period === p.id ? 'on' : ''}`}
                aria-pressed={period === p.id}
                onClick={() => {
                  setFailed(false)
                  setPeriod(p.id)
                }}
              >
                {p.label}
              </button>
            ))}
          </div>
          <button className="btn ghost" onClick={onClose}>
            Back to chat
          </button>
        </div>
        {failed ? (
          <div role="alert">
            <p className="error">Couldn't load your dashboard.</p>
            <button className="btn" onClick={() => setAttempt((n) => n + 1)}>
              Try again
            </button>
          </div>
        ) : !current ? (
          <p className="muted">Loading…</p>
        ) : !current.has_orders ? (
          <p className="muted">No orders yet. Order something with Genie and it shows up here.</p>
        ) : (
          <Report data={current} cartDishIds={cartDishIds} onAdded={onAdded} />
        )}
      </div>
    </main>
  )
}

function Report({
  data,
  cartDishIds,
  onAdded,
}: {
  data: Analytics
  cartDishIds: Set<string>
  onAdded: () => void
}) {
  const { summary, previous, habits, junk } = data
  const peak = Math.max(1, ...data.trend.map((t) => t.spend))
  // With many bars, label every nth one so the labels stay readable.
  const every = Math.ceil(data.trend.length / 12)

  return (
    <>
      <section className="card dash-hero" aria-label="Spending">
        <div className="spend">{rupees(summary.spend)}</div>
        <p>
          {count(summary.orders, 'order')}
          {summary.orders > 0 && `, ${rupees(summary.average_order)} on average`}
          {summary.cancelled > 0 && `, ${summary.cancelled} cancelled`}
        </p>
        {previous && (
          <p className="muted small">
            {previous.orders === 0
              ? `No orders by this point last ${data.period}.`
              : `Same point last ${data.period}: ${rupees(previous.spend)} over ${count(previous.orders, 'order')}.`}
          </p>
        )}
        {data.trend.length > 0 ? (
          <ol className="bars">
            {data.trend.map((t, i) => {
              const text = `${t.label}: ${rupees(t.spend)}, ${count(t.orders, 'order')}`
              return (
                <li key={t.start} title={text} aria-label={text}>
                  <span className="bar-track">
                    <span className="bar" style={{ height: `${(t.spend / peak) * 100}%` }} />
                  </span>
                  <span className="bar-label" aria-hidden="true">
                    {i % every === 0 ? t.label : ''}
                  </span>
                </li>
              )
            })}
          </ol>
        ) : (
          <p className="muted">No orders in this period. Try a longer one.</p>
        )}
        {data.insights.length > 0 && (
          <ul className="insights">
            {data.insights.map((line) => (
              <li key={line}>{line}</li>
            ))}
          </ul>
        )}
      </section>

      <section className="card dash-block" aria-label="Junk food and budget">
        <h3>Junk food and budget</h3>
        <Limit label="This week" used={junk.usage.week_used} limit={junk.usage.week_limit} />
        <Limit label="This month" used={junk.usage.month_used} limit={junk.usage.month_limit} />
        <p className="small">
          {count(junk.period_portions, 'junk portion')} in the period shown.
        </p>
        <p className="muted small">Only dishes marked as junk when an order was previewed are counted.</p>
        <p>
          {data.over_budget_orders === 0
            ? 'No orders over budget in this period.'
            : `${count(data.over_budget_orders, 'order')} over your budget at the time.`}
        </p>
      </section>

      {summary.orders > 0 && (
        <>
          <section className="card dash-block" aria-label="Most ordered dishes">
            <h3>Most ordered dishes</h3>
            <ul className="dishes">
              {data.dishes.map((d) => (
                <li key={`${d.restaurant_name}:${d.name}`} className="top-dish">
                  <div className="grow">
                    <div className="dish-name">{d.name}</div>
                    <div className="muted small">{d.restaurant_name}</div>
                    <div className="small">
                      {count(d.quantity, 'portion')}
                      {d.price != null && `, ${rupees(d.price)} now`}
                    </div>
                    {d.unavailable_reason && <div className="muted small">{d.unavailable_reason}</div>}
                  </div>
                  <ReorderButton dish={d} inCart={cartDishIds.has(d.dish_id)} onAdded={onAdded} />
                </li>
              ))}
            </ul>
          </section>

          <Ranking
            title="Favourite restaurants"
            rows={data.restaurants.map((r) => ({ key: r.restaurant_id, ...r }))}
          />
          <Ranking title="Cuisines" rows={data.cuisines.map((c) => ({ key: c.name, ...c }))} />

          <section className="card dash-block" aria-label="When you order">
            <h3>When you order</h3>
            <Shares rows={habits.meal_times.map((m) => [m.label, m.orders])} />
            <p className="small">
              {count(habits.weekday_orders, 'weekday order')}, {count(habits.weekend_orders, 'weekend order')}
            </p>
          </section>

          <section className="card dash-block" aria-label="What you eat">
            <h3>What you eat</h3>
            <Shares
              rows={[
                ['Veg', habits.veg_portions],
                ['Egg', habits.egg_portions],
                ['Non-veg', habits.nonveg_portions],
              ]}
            />
            {habits.average_spice != null && (
              <p className="small">Average spice {habits.average_spice} out of 5</p>
            )}
          </section>
        </>
      )}
    </>
  )
}

function Limit({ label, used, limit }: { label: string; used: number; limit: number | null }) {
  const over = limit != null && used > limit
  return (
    <div className="limit">
      <div className="small">
        {label}: {limit == null ? `${used}, no limit set` : `${used} of ${limit}`}
        {over && <strong className="error"> Over limit</strong>}
      </div>
      {limit != null && (
        <div className="meter" aria-hidden="true">
          <span
            className={over ? 'over' : ''}
            style={{ width: `${limit === 0 ? (used > 0 ? 100 : 0) : Math.min(100, (used / limit) * 100)}%` }}
          />
        </div>
      )}
    </div>
  )
}

function Ranking({
  title,
  rows,
}: {
  title: string
  rows: { key: string; name: string; orders: number; spend: number }[]
}) {
  return (
    <section className="card dash-block" aria-label={title}>
      <h3>{title}</h3>
      <ul className="ranking">
        {rows.map((r) => (
          <li key={r.key}>
            <span className="grow">{r.name}</span>
            <span className="muted small">{count(r.orders, 'order')}</span>
            <span className="price">{rupees(r.spend)}</span>
          </li>
        ))}
      </ul>
    </section>
  )
}

function Shares({ rows }: { rows: [string, number][] }) {
  const total = Math.max(1, rows.reduce((sum, [, n]) => sum + n, 0))
  return (
    <ul className="shares">
      {rows.map(([label, n]) => (
        <li key={label}>
          <span className="share-label">{label}</span>
          <span className="meter" aria-hidden="true">
            <span style={{ width: `${(n / total) * 100}%` }} />
          </span>
          <span className="share-n">{n}</span>
        </li>
      ))}
    </ul>
  )
}
