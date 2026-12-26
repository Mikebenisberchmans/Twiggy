/** Microphone capture, WAV encoding, gapless 24 kHz playback and the browser recogniser. */
import { ApiError, streamSSE } from '../api'

export const STT_RATE = 16_000
export const MAX_RECORD_SECONDS = 30
export const AUTO_STOP_SECONDS = 29

export function encodeWav(samples: Float32Array, rate = STT_RATE): Blob {
  const view = new DataView(new ArrayBuffer(44 + samples.length * 2))
  const text = (at: number, s: string) => [...s].forEach((c, i) => view.setUint8(at + i, c.charCodeAt(0)))
  text(0, 'RIFF')
  view.setUint32(4, 36 + samples.length * 2, true)
  text(8, 'WAVEfmt ')
  view.setUint32(16, 16, true)
  view.setUint16(20, 1, true) // PCM
  view.setUint16(22, 1, true) // mono
  view.setUint32(24, rate, true)
  view.setUint32(28, rate * 2, true)
  view.setUint16(32, 2, true)
  view.setUint16(34, 16, true)
  text(36, 'data')
  view.setUint32(40, samples.length * 2, true)
  samples.forEach((s, i) => view.setInt16(44 + i * 2, Math.max(-1, Math.min(1, s)) * 0x7fff, true))
  return new Blob([view], { type: 'audio/wav' })
}

async function toWav16k(blob: Blob): Promise<Blob> {
  const ctx = new AudioContext()
  try {
    const decoded = await ctx.decodeAudioData(await blob.arrayBuffer())
    const seconds = Math.min(decoded.duration, MAX_RECORD_SECONDS)
    const offline = new OfflineAudioContext(1, Math.max(1, Math.floor(seconds * STT_RATE)), STT_RATE)
    const source = offline.createBufferSource()
    source.buffer = decoded
    source.connect(offline.destination)
    source.start()
    return encodeWav((await offline.startRendering()).getChannelData(0))
  } finally {
    void ctx.close()
  }
}

export interface Capture {
  /** Finish and return what was heard: a WAV to upload, or text from the browser recogniser. */
  stop: () => void
  cancel: () => void
  result: Promise<{ wav?: Blob; text?: string }>
}

export async function recordWav(): Promise<Capture> {
  const stream = await navigator.mediaDevices.getUserMedia({ audio: true })
  const recorder = new MediaRecorder(stream)
  const parts: Blob[] = []
  let cancelled = false
  const result = new Promise<{ wav?: Blob }>((resolve, reject) => {
    recorder.ondataavailable = (e) => parts.push(e.data)
    recorder.onstop = () => {
      stream.getTracks().forEach((t) => t.stop())
      if (cancelled) resolve({})
      else toWav16k(new Blob(parts, { type: recorder.mimeType })).then((wav) => resolve({ wav }), reject)
    }
  })
  recorder.start()
  const stop = () => {
    if (recorder.state !== 'inactive') recorder.stop()
  }
  return {
    result,
    stop,
    cancel: () => {
      cancelled = true
      stop()
    },
  }
}

/* The Web Speech API is not in TypeScript's DOM types. */
interface Recognition {
  lang: string
  continuous: boolean
  interimResults: boolean
  onresult: ((e: { results: ArrayLike<ArrayLike<{ transcript: string }>> }) => void) | null
  onerror: ((e: { error: string }) => void) | null
  onend: (() => void) | null
  start: () => void
  stop: () => void
  abort: () => void
}
type RecognitionCtor = new () => Recognition

export function recogniserCtor(): RecognitionCtor | undefined {
  const w = window as unknown as { SpeechRecognition?: RecognitionCtor; webkitSpeechRecognition?: RecognitionCtor }
  return w.SpeechRecognition ?? w.webkitSpeechRecognition
}

export function recogniseEnglish(Ctor: RecognitionCtor, onInterim: (text: string) => void): Capture {
  const rec = new Ctor()
  rec.lang = 'en-IN'
  rec.continuous = true
  rec.interimResults = true
  let text = ''
  let failure = ''
  const result = new Promise<{ text: string }>((resolve, reject) => {
    rec.onresult = (e) => {
      text = Array.from(e.results, (r) => r[0].transcript).join(' ')
      onInterim(text)
    }
    rec.onerror = (e) => {
      if (e.error !== 'no-speech' && e.error !== 'aborted') failure = e.error
    }
    rec.onend = () => (failure ? reject(new Error(failure)) : resolve({ text: text.trim() }))
  })
  rec.start()
  return { result, stop: () => rec.stop(), cancel: () => rec.abort() }
}

export class PcmPlayer {
  private ctx: AudioContext | null = null
  private sources = new Set<AudioBufferSourceNode>()
  private next = 0
  private drained: (() => void) | null = null

  /** Call from a click: browsers only allow audio that the user started. */
  unlock() {
    this.ctx ??= new AudioContext()
    void this.ctx.resume()
  }

  push(base64: string, rate = 24_000) {
    this.unlock()
    const ctx = this.ctx!
    const bytes = Uint8Array.from(atob(base64), (c) => c.charCodeAt(0))
    const view = new DataView(bytes.buffer)
    const length = bytes.length >> 1
    if (!length) return
    const buffer = ctx.createBuffer(1, length, rate)
    const channel = buffer.getChannelData(0)
    for (let i = 0; i < length; i++) channel[i] = view.getInt16(i * 2, true) / 0x8000
    const source = ctx.createBufferSource()
    source.buffer = buffer
    source.connect(ctx.destination)
    this.next = Math.max(this.next, ctx.currentTime + 0.08)
    source.start(this.next)
    this.next += buffer.duration
    this.sources.add(source)
    source.onended = () => {
      this.sources.delete(source)
      if (!this.sources.size) this.drained?.()
    }
  }

  finished(): Promise<void> {
    return this.sources.size ? new Promise((r) => (this.drained = r)) : Promise.resolve()
  }

  stop() {
    this.sources.forEach((s) => {
      s.onended = null
      s.stop()
    })
    this.sources.clear()
    this.next = 0
    this.drained?.()
  }
}

/** Stream speech from the backend into the player; resolves when playback has finished. */
export async function play(path: string, json: unknown, player: PcmPlayer, signal: AbortSignal) {
  let failure: ApiError | null = null
  await streamSSE(
    path,
    { method: 'POST', json },
    (e) => {
      if (signal.aborted) return
      if (e.type === 'audio') player.push(e.audio as string, e.sample_rate as number)
      if (e.type === 'error') failure = new ApiError(503, e.code as string, e.message as string)
    },
    signal,
  )
  if (failure) throw failure
  await player.finished()
}
