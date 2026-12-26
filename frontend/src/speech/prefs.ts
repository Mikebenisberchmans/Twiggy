import type { Profile, VoicePrefs } from '../types'

export const voicePrefs = (p: Profile): VoicePrefs => ({
  language: p.language ?? 'hinglish',
  tts_voice: p.tts_voice ?? 'Ahana',
  tts_normalize: p.tts_normalize ?? true,
  english_stt: p.english_stt ?? 'browser',
})
