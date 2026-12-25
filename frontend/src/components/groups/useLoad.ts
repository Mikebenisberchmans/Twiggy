import { useCallback, useEffect, useState } from 'react'
import { api, ApiError } from '../../api'

/** GET `path`, again whenever `version` changes. A slow old answer never replaces a newer one. */
export function useLoad<T>(path: string, version: unknown = 0) {
  const [state, setState] = useState<{ path: string; data: T | null; error: string }>({ path, data: null, error: '' })
  const [attempt, setAttempt] = useState(0)
  useEffect(() => {
    let stale = false
    api<T>(path)
      .then((data) => !stale && setState({ path, data, error: '' }))
      .catch((e) => !stale && setState((s) => ({ ...s, path, error: errorText(e) })))
    return () => {
      stale = true
    }
  }, [path, version, attempt])
  const reload = useCallback(() => setAttempt((n) => n + 1), [])
  const current = state.path === path
  return { data: current ? state.data : null, error: current ? state.error : '', reload }
}

export const errorText = (e: unknown) => (e instanceof ApiError ? e.message : 'Something went wrong')

/** Runs one action at a time and keeps its error message. */
export function useAction() {
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const run = useCallback(async (action: () => Promise<unknown>) => {
    setBusy(true)
    setError('')
    try {
      await action()
      return true
    } catch (e) {
      setError(errorText(e))
      return false
    } finally {
      setBusy(false)
    }
  }, [])
  return { busy, error, run }
}
