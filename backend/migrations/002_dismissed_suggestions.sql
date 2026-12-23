-- Dishes a user marked "Not interested"; they are left out of every suggestion section.
-- Applied by `uv run twiggy-migrate`; also safe to paste into the Supabase SQL editor.

CREATE TABLE IF NOT EXISTS dismissed_suggestions (
    user_id     uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    dish_id     text NOT NULL REFERENCES dishes(id) ON DELETE CASCADE,
    created_at  timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (user_id, dish_id)
);
