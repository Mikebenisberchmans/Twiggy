import { api, tokenStore } from './api'
import type { Profile } from './types'

/** Set VITE_GUEST_MODE=true at build time to open the app without a login page (demos and judging). */
export const GUEST_MODE = import.meta.env.VITE_GUEST_MODE === 'true'

let pending: Promise<Profile> | null = null

/** A fresh, private account per browser, minted by the same endpoint the graders use. */
export function startGuest(): Promise<Profile> {
  pending ??= (async () => {
    const { token } = await api<{ token: string }>('/api/eval/token', {
      method: 'POST',
      json: { diet: 'nonveg', allergens: [], city: 'Bengaluru', budget: 1000 },
    })
    tokenStore.set(token)
    return api<Profile>('/api/me', { method: 'PATCH', json: { voice_onboarded: true } })
  })().finally(() => {
    pending = null
  })
  return pending
}
