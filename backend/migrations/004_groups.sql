-- Group orders: groups, shared carts, group chat, and each person's share of a group order.
-- Applied by `uv run twiggy-migrate`; also safe to paste into the Supabase SQL editor.

-- Whether this user's *personal* orders are announced in their group chats.
-- 'limited' announces only in the groups flagged group_members.share_here.
ALTER TABLE users ADD COLUMN IF NOT EXISTS share_mode text NOT NULL DEFAULT 'off'
    CHECK (share_mode IN ('off', 'on', 'limited'));

CREATE TABLE IF NOT EXISTS groups (
    id                  uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    name                text NOT NULL,
    admin_id            uuid REFERENCES users(id) ON DELETE SET NULL,
    city                text,                       -- NULL until the admin sets the address
    address             text NOT NULL DEFAULT '',
    lat                 double precision,
    lng                 double precision,
    budget              integer CHECK (budget > 0), -- per checkout; NULL means none
    invite_token        text UNIQUE,
    invite_expires_at   timestamptz,
    rev                 bigint NOT NULL DEFAULT 1,  -- bumped on every change; drives live updates
    created_at          timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS group_members (
    group_id            uuid NOT NULL REFERENCES groups(id) ON DELETE CASCADE,
    user_id             uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    joined_at           timestamptz NOT NULL DEFAULT now(),
    last_read_id        bigint NOT NULL DEFAULT 0,
    share_here          boolean NOT NULL DEFAULT false,
    PRIMARY KEY (group_id, user_id)
);
CREATE INDEX IF NOT EXISTS group_members_user_idx ON group_members (user_id);

CREATE TABLE IF NOT EXISTS group_join_requests (
    group_id            uuid NOT NULL REFERENCES groups(id) ON DELETE CASCADE,
    user_id             uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    created_at          timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (group_id, user_id)
);

CREATE TABLE IF NOT EXISTS group_cart_items (
    group_id            uuid NOT NULL REFERENCES groups(id) ON DELETE CASCADE,
    user_id             uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    dish_id             text NOT NULL REFERENCES dishes(id),
    quantity            integer NOT NULL CHECK (quantity > 0),
    is_junk             boolean NOT NULL DEFAULT false,
    updated_at          timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (group_id, user_id, dish_id)
);

CREATE TABLE IF NOT EXISTS group_messages (
    id                  bigserial PRIMARY KEY,
    group_id            uuid NOT NULL REFERENCES groups(id) ON DELETE CASCADE,
    user_id             uuid REFERENCES users(id) ON DELETE CASCADE,
    kind                text NOT NULL CHECK (kind IN ('text', 'activity', 'share')),
    body                text NOT NULL,
    order_id            text,                       -- set on 'share' announcements
    created_at          timestamptz NOT NULL DEFAULT now(),
    deleted_at          timestamptz
);
CREATE INDEX IF NOT EXISTS group_messages_group_idx ON group_messages (group_id, id);

-- group_id has no foreign key on purpose: deleting a group must neither delete past orders nor
-- turn a group confirmation into a personal one.
ALTER TABLE confirmations ADD COLUMN IF NOT EXISTS group_id uuid;
ALTER TABLE orders ADD COLUMN IF NOT EXISTS group_id uuid;
ALTER TABLE orders ADD COLUMN IF NOT EXISTS group_name text;

-- One row per person in a group order. `amount` is what they pay (0 when treated);
-- `items` is what they added.
CREATE TABLE IF NOT EXISTS order_shares (
    order_id            text NOT NULL REFERENCES orders(id) ON DELETE CASCADE,
    user_id             uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    amount              integer NOT NULL CHECK (amount >= 0),
    items               jsonb NOT NULL DEFAULT '[]',
    junk_count          integer NOT NULL DEFAULT 0,
    PRIMARY KEY (order_id, user_id)
);
CREATE INDEX IF NOT EXISTS order_shares_user_idx ON order_shares (user_id);

-- Two members of one group order may each have the same junk dish.
ALTER TABLE junk_items DROP CONSTRAINT IF EXISTS junk_items_pkey;
ALTER TABLE junk_items ADD PRIMARY KEY (order_id, user_id, dish_id);
