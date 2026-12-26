import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, expect, test, vi } from 'vitest'
import App from '../App'
import { encodeWav } from './audio'

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
  localStorage.clear()
})

test('encodes 16 kHz mono PCM WAV', async () => {
  const blob = encodeWav(new Float32Array([0, 1, -1]))
  const buffer = await new Promise<ArrayBuffer>((resolve) => {
    const reader = new FileReader()
    reader.onload = () => resolve(reader.result as ArrayBuffer)
    reader.readAsArrayBuffer(blob)
  })
  const view = new DataView(buffer)
  expect([view.getUint32(24, true), view.getUint16(22, true), view.getUint32(40, true)]).toEqual([16000, 1, 6])
})

test('Live Speech Mode always opens a new chat and only then warms the voice engine', async () => {
  localStorage.setItem('twiggy_token', 't')
  localStorage.setItem('twiggy_session', 'old')
  Element.prototype.scrollIntoView = () => {}
  const calls: string[] = []
  const profile = { id: 'u', email: 'a@b.c', name: 'A', diet: 'veg', allergens: [], city: 'Pune', address: '', budget: 500, voice_onboarded: true }
  vi.stubGlobal('fetch', async (url: string) => {
    calls.push(url)
    const body =
      url === '/api/me' ? profile
      : url === '/api/chat/sessions/old' ? { messages: [{ role: 'user', content: 'an older message' }], gate: {} }
      : url === '/api/cart' ? { items: [], total: 0 }
      : url === '/api/voice/warmup' ? { warm: true }
      : []
    if (url.startsWith('/api/suggestions')) return new Response('{}', { status: 500 })
    return new Response(JSON.stringify(body))
  })

  render(<App />)
  await screen.findByText('an older message')
  expect(calls).not.toContain('/api/voice/warmup')

  fireEvent.click(screen.getByRole('button', { name: /Live Speech Mode/ }))

  await waitFor(() => expect(screen.queryByText('an older message')).toBeNull())
  expect(localStorage.getItem('twiggy_session')).toBeNull()
  await screen.findByText('Tap the mic to talk')
  expect(calls).toContain('/api/voice/warmup')
})
