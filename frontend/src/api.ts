const BASE = import.meta.env.VITE_API_URL ?? ''

export class ApiError extends Error {
  code: string
  status: number
  constructor(status: number, code: string, message: string) {
    super(message)
    this.status = status
    this.code = code
  }
}

export const tokenStore = {
  get: () => localStorage.getItem('twiggy_token'),
  set: (t: string) => localStorage.setItem('twiggy_token', t),
  clear: () => localStorage.removeItem('twiggy_token'),
}

async function toError(res: Response): Promise<ApiError> {
  try {
    const body = await res.json()
    const e = body.error ?? {}
    return new ApiError(res.status, e.code ?? 'ERROR', e.message ?? res.statusText)
  } catch {
    return new ApiError(res.status, 'ERROR', res.statusText)
  }
}

/** JSON request with a small exponential-backoff retry for network blips and 502/503/504. */
export async function api<T>(path: string, init: RequestInit & { json?: unknown } = {}): Promise<T> {
  const headers = new Headers(init.headers)
  const token = tokenStore.get()
  if (token) headers.set('Authorization', `Bearer ${token}`)
  if (init.json !== undefined) headers.set('Content-Type', 'application/json')
  const idempotent = !init.method || init.method === 'GET'
  const attempts = idempotent ? 3 : 1
  for (let i = 0; ; i++) {
    try {
      const res = await fetch(BASE + path, {
        ...init,
        headers,
        body: init.json !== undefined ? JSON.stringify(init.json) : init.body,
      })
      if (res.ok) return (await res.json()) as T
      if ([502, 503, 504].includes(res.status) && i + 1 < attempts) {
        await sleep(300 * 2 ** i + Math.random() * 200)
        continue
      }
      const err = await toError(res)
      if (err.status === 401 && token) {
        tokenStore.clear()
        window.dispatchEvent(new Event('twiggy:logout'))
      }
      throw err
    } catch (e) {
      if (e instanceof ApiError || i + 1 >= attempts) throw e
      await sleep(300 * 2 ** i + Math.random() * 200)
    }
  }
}

const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms))

export interface SseEvent {
  type: string
  [key: string]: unknown
}

/** POST/GET an SSE endpoint with fetch (EventSource cannot send Authorization headers). */
export async function streamSSE(
  path: string,
  init: RequestInit & { json?: unknown },
  onEvent: (e: SseEvent) => void,
  signal?: AbortSignal,
): Promise<void> {
  const headers = new Headers(init.headers)
  const token = tokenStore.get()
  if (token) headers.set('Authorization', `Bearer ${token}`)
  if (init.json !== undefined) headers.set('Content-Type', 'application/json')
  const res = await fetch(BASE + path, {
    ...init,
    headers,
    signal,
    body: init.json !== undefined ? JSON.stringify(init.json) : init.body,
  })
  if (!res.ok || !res.body) throw await toError(res)
  const reader = res.body.getReader()
  const decoder = new TextDecoder()
  let buf = ''
  for (;;) {
    const { done, value } = await reader.read()
    if (done) break
    buf += decoder.decode(value, { stream: true })
    let idx: number
    while ((idx = buf.indexOf('\n\n')) >= 0) {
      const block = buf.slice(0, idx)
      buf = buf.slice(idx + 2)
      const line = block.split('\n').find((l) => l.startsWith('data: '))
      if (line) {
        try {
          onEvent(JSON.parse(line.slice(6)) as SseEvent)
        } catch {
          /* ignore malformed keep-alive frames */
        }
      }
    }
  }
}
