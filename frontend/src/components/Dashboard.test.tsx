import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import App from '../App'
import type { Analytics, Period } from '../types'
import { Dashboard } from './Dashboard'

function report(period: Period = 'month', over: Partial<Analytics> = {}): Analytics {
  return {
    period,
    start: '2026-12-01',
    has_orders: true,
    summary: { spend: 1234, orders: 2, average_order: 617, portions: 3, cancelled: 1 },
    previous: { spend: 500, orders: 1 },
    trend: [{ label: '1', start: '2026-12-01', spend: 1234, orders: 2 }],
    restaurants: [{ restaurant_id: 'R1', name: 'Dosa House', orders: 2, spend: 1234 }],
    cuisines: [{ name: 'South Indian', orders: 2, spend: 1234 }],
    dishes: [
      {
        dish_id: 'D1', name: 'Masala Dosa', restaurant_name: 'Dosa House',
        quantity: 3, orders: 2, price: 120, unavailable_reason: null,
      },
    ],
    habits: {
      meal_times: [{ window: 'dinner', label: 'dinner', orders: 2 }],
      weekday_orders: 2, weekend_orders: 0,
      veg_portions: 3, egg_portions: 0, nonveg_portions: 0, average_spice: 2.5,
    },
    junk: {
      period_portions: 1,
      usage: { this_order: 0, week_used: 3, week_limit: 2, month_used: 3, month_limit: null },
    },
    over_budget_orders: 0,
    insights: ['Most of your orders are dinner orders.'],
    ...over,
  }
}

const reply = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status })
const periodOf = (url: string) => new URL(url, 'http://x').searchParams.get('period') as Period

type Handler = (url: string, init?: RequestInit) => Response | Promise<Response>

function serve(handler: Handler) {
  const fetch = vi.fn(async (url: string, init?: RequestInit) => handler(url, init))
  vi.stubGlobal('fetch', fetch)
  return fetch
}

function show(props: Partial<Parameters<typeof Dashboard>[0]> = {}) {
  const onAdded = vi.fn()
  render(
    <Dashboard refreshKey="1" cartDishIds={new Set()} onAdded={onAdded} onClose={() => {}} {...props} />,
  )
  return { onAdded }
}

const reorder = () => screen.findByRole<HTMLButtonElement>('button', { name: /^Reorder Masala Dosa/ })

beforeEach(() => localStorage.clear())
afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
})

describe('Dashboard', () => {
  it('opens on the month and shows the figures', async () => {
    const fetch = serve(() => reply(report()))
    show()
    expect(await screen.findByText('₹1,234', { selector: '.spend' })).toBeTruthy()
    expect(fetch.mock.calls[0][0]).toBe('/api/analytics?period=month')
    expect(screen.getByRole('button', { name: 'Month' }).getAttribute('aria-pressed')).toBe('true')
    expect(screen.getByText('Most of your orders are dinner orders.')).toBeTruthy()
    expect(screen.getByRole('listitem', { name: '1: ₹1,234, 2 orders' })).toBeTruthy()
    expect(screen.getByText('Over limit')).toBeTruthy()
    expect(screen.getByText(/This month: 3, no limit set/)).toBeTruthy()
  })

  it.each([
    ['Week', 'week'],
    ['Year', 'year'],
    ['Overall', 'overall'],
  ])('the %s filter asks for that period', async (label, period) => {
    const fetch = serve((url) => reply(report(periodOf(url))))
    show()
    await reorder()
    fireEvent.click(screen.getByRole('button', { name: label }))
    await waitFor(() => expect(fetch).toHaveBeenLastCalledWith(`/api/analytics?period=${period}`, expect.anything()))
    await reorder()
  })

  it('ignores a slow answer for an earlier filter', async () => {
    let late: (r: Response) => void = () => {}
    serve((url) =>
      periodOf(url) === 'month'
        ? new Promise<Response>((resolve) => (late = resolve))
        : reply(report('week', { insights: ['week answer'] })),
    )
    show()
    fireEvent.click(screen.getByRole('button', { name: 'Week' }))
    await screen.findByText('week answer')
    late(reply(report('month', { insights: ['month answer'] })))
    await new Promise((r) => setTimeout(r, 20))
    expect(screen.queryByText('month answer')).toBeNull()
    expect(screen.getByText('week answer')).toBeTruthy()
  })

  it('invites a first order when there is no history', async () => {
    serve(() => reply(report('month', { has_orders: false })))
    show()
    expect(await screen.findByText(/No orders yet/)).toBeTruthy()
  })

  it('says so when only this period is empty', async () => {
    const empty = { spend: 0, orders: 0, average_order: 0, portions: 0, cancelled: 0 }
    serve(() => reply(report('month', { summary: empty, trend: [], dishes: [] })))
    show()
    expect(await screen.findByText(/No orders in this period/)).toBeTruthy()
    expect(screen.queryByText('Most ordered dishes')).toBeNull()
  })

  it('offers a retry after a failure', async () => {
    let fail = true
    serve(() => (fail ? reply({ error: { message: 'boom' } }, 500) : reply(report())))
    show()
    const retry = await screen.findByRole('button', { name: 'Try again' })
    fail = false
    fireEvent.click(retry)
    expect(await reorder()).toBeTruthy()
  })
})

describe('Reorder', () => {
  it('adds the dish to the bucket', async () => {
    const fetch = serve((url) => reply(url.startsWith('/api/analytics') ? report() : {}))
    const { onAdded } = show()
    fireEvent.click(await reorder())
    await waitFor(() => expect(onAdded).toHaveBeenCalledOnce())
    const [url, init] = fetch.mock.calls[1]
    expect(url).toBe('/api/cart/items')
    expect(JSON.parse(init?.body as string)).toEqual({ dish_id: 'D1', replace_cart: false })
  })

  it("asks before replacing another restaurant's bucket", async () => {
    const bodies: { replace_cart: boolean }[] = []
    serve((url, init) => {
      if (url.startsWith('/api/analytics')) return reply(report())
      const body = JSON.parse(init?.body as string)
      bodies.push(body)
      return body.replace_cart
        ? reply({})
        : reply({ error: { code: 'CART_RESTAURANT_CONFLICT', message: 'conflict' } }, 409)
    })
    const { onAdded } = show()
    fireEvent.click(await reorder())
    const replace = await screen.findByRole('button', { name: 'Replace bucket' })
    expect(onAdded).not.toHaveBeenCalled()
    fireEvent.click(replace)
    await waitFor(() => expect(onAdded).toHaveBeenCalledOnce())
    expect(bodies.map((b) => b.replace_cart)).toEqual([false, true])
  })

  it('shows why the server refused', async () => {
    serve((url) =>
      url.startsWith('/api/analytics')
        ? reply(report())
        : reply({ error: { code: 'RESTAURANT_CLOSED', message: 'Dosa House is closed' } }, 422),
    )
    show()
    fireEvent.click(await reorder())
    expect((await screen.findByRole('alert')).textContent).toBe('Dosa House is closed')
  })

  it('is disabled for a dish in the bucket or one that cannot be ordered', async () => {
    serve(() => reply(report()))
    show({ cartDishIds: new Set(['D1']) })
    expect((await reorder()).disabled).toBe(true)
    cleanup()
    const blocked = { ...report().dishes[0], unavailable_reason: 'Restaurant is closed' }
    serve(() => reply(report('month', { dishes: [blocked] })))
    show()
    expect((await reorder()).disabled).toBe(true)
    expect(screen.getByText('Restaurant is closed')).toBeTruthy()
  })
})

describe('App', () => {
  it('keeps the chat mounted while the dashboard is open', async () => {
    Element.prototype.scrollIntoView = () => {}
    localStorage.setItem('twiggy_token', 't')
    const profile = { name: 'Asha', email: 'a@b.c', diet: 'veg', city: 'Chennai', allergens: [] }
    serve((url) => {
      if (url === '/api/me') return reply(profile)
      if (url.startsWith('/api/analytics')) return reply(report())
      if (url === '/api/cart') return reply({ items: [], warnings: [], junk: null })
      if (url.startsWith('/api/orders')) return reply([])
      return reply({}, 404)
    })
    const { container } = render(<App />)
    fireEvent.click(await screen.findByRole('button', { name: 'Dashboard' }))
    const layout = container.querySelector<HTMLElement>('main.layout')!
    const input = layout.querySelector<HTMLInputElement | HTMLTextAreaElement>('.composer input, .composer textarea')!
    fireEvent.change(input, { target: { value: 'half typed' } })
    expect(layout.hidden).toBe(true)
    const dash = await screen.findByRole('main', { name: 'Your dashboard' })
    fireEvent.click(within(dash).getByRole('button', { name: 'Back to chat' }))
    expect(layout.hidden).toBe(false)
    expect(input.isConnected && input.value).toBe('half typed')
  })
})
