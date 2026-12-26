-- Reply language and voice preferences.
ALTER TABLE users ADD COLUMN IF NOT EXISTS language text NOT NULL DEFAULT 'hinglish'
    CHECK (language IN ('english', 'hinglish'));
ALTER TABLE users ADD COLUMN IF NOT EXISTS tts_voice text NOT NULL DEFAULT 'Ahana';
ALTER TABLE users ADD COLUMN IF NOT EXISTS tts_normalize boolean NOT NULL DEFAULT true;
ALTER TABLE users ADD COLUMN IF NOT EXISTS english_stt text NOT NULL DEFAULT 'browser'
    CHECK (english_stt IN ('browser', 'server'));
ALTER TABLE users ADD COLUMN IF NOT EXISTS voice_onboarded boolean NOT NULL DEFAULT false;
