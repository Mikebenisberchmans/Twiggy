import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import type { GroupCart, GroupLine } from '../../types'
import { GroupCartTab } from './GroupCartTab'

const line = (member: string, yours: boolean, canRemove: boolean): GroupLine => ({
  dish_id: `D-${member}`, name: `${member}'s dish`, quantity: 1, unit_price: 100, line_total: 100,
  member_id: member, member_name: member, yours, can_remove: canRemove, your_allergens: [],
  spice_level: 1,
})

function cart(isAdmin: boolean): GroupCart {
  const me = isAdmin ? 'asha' : 'ravi'
  return {
    group_id: 'g', is_admin: isAdmin, restaurant_id: 'R1', restaurant_name: 'Dosa House',
    items: ['asha', 'ravi'].map((m) => line(m, m === me, isAdmin || m === me)),
    item_count: 2, total: 240, eta_minutes: 30, budget: null, over_budget: false,
    delivery_address: '12 MG Road', your_estimated_share: 120, warnings: [], pending_shares: [],
    members: ['asha', 'ravi'].map((m) => ({ member_id: m, name: m, is_admin: m === 'asha', is_you: m === me })),
  }
}

function serve(data: GroupCart) {
  const fetch = vi.fn(async (url: string, init?: RequestInit) => {
    if (url.endsWith('/menu')) return new Response(JSON.stringify({ restaurant: { id: 'R1', name: 'Dosa House' }, dishes: [] }))
    if (init?.method === 'POST' && url.endsWith('/preview'))
      return new Response(JSON.stringify({ confirmation_id: 'c', total: 240, warnings: [], shares: [] }))
    return new Response(JSON.stringify(data))
  })
  vi.stubGlobal('fetch', fetch)
  return fetch
}

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
})

describe('GroupCartTab', () => {
  it('gives a member no control over other people or checkout', async () => {
    serve(cart(false))
    render(<GroupCartTab base="/api/groups/g" version={1} />)
    expect(await screen.findByText('₹120')).toBeTruthy()
    expect(screen.queryByRole('button', { name: /^Remove/ })).toBeNull()
    expect(screen.queryByRole('button', { name: 'Review group order' })).toBeNull()
  })

  it('lets the admin remove any item and choose who splits', async () => {
    const fetch = serve(cart(true))
    render(<GroupCartTab base="/api/groups/g" version={1} />)
    expect(await screen.findByRole('button', { name: "Remove ravi's ravi's dish" })).toBeTruthy()
    fireEvent.click(screen.getByRole('checkbox', { name: 'ravi' }))
    fireEvent.click(screen.getByRole('button', { name: 'Review group order' }))
    await waitFor(() => expect(screen.getByRole('button', { name: /Confirm group order/ })).toBeTruthy())
    const sent = fetch.mock.calls.find(([url]) => url.endsWith('/preview'))
    expect(JSON.parse(sent?.[1]?.body as string)).toEqual({ split_member_ids: ['asha'] })
  })
})
