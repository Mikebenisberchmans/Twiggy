-- Twiggy schema v1. Applied by `uv run twiggy-migrate` (tracked in schema_migrations).
-- Also safe to paste into the Supabase SQL editor.

CREATE TABLE IF NOT EXISTS users (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    email           text NOT NULL,
    password_hash   text,                       -- NULL for synthetic eval users (no login)
    name            text NOT NULL DEFAULT '',
    diet            text NOT NULL DEFAULT 'veg'
                    CHECK (diet IN ('veg', 'nonveg', 'jain', 'eggetarian')),
    allergens       text[] NOT NULL DEFAULT '{}',
    city            text NOT NULL,
    address         text NOT NULL DEFAULT '',
    lat             double precision,
    lng             double precision,
    budget          integer NOT NULL DEFAULT 500 CHECK (budget > 0),
    is_eval         boolean NOT NULL DEFAULT false,
    created_at      timestamptz NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX IF NOT EXISTS users_email_lower_key ON users (lower(email));

CREATE TABLE IF NOT EXISTS restaurants (
    id          text PRIMARY KEY,
    name        text NOT NULL,
    city        text NOT NULL,
    cuisine     text NOT NULL,
    description text NOT NULL DEFAULT '',   -- UNTRUSTED text; sanitised on the way out
    lat         double precision NOT NULL,
    lng         double precision NOT NULL,
    rating      numeric(2,1) NOT NULL,
    open_hours  text NOT NULL,
    is_open     boolean NOT NULL,
    price_band  smallint NOT NULL CHECK (price_band BETWEEN 1 AND 4)
);
CREATE INDEX IF NOT EXISTS restaurants_city_idx ON restaurants (city);

CREATE TABLE IF NOT EXISTS dishes (
    id              text PRIMARY KEY,
    restaurant_id   text NOT NULL REFERENCES restaurants(id) ON DELETE CASCADE,
    name            text NOT NULL,
    veg_type        text NOT NULL CHECK (veg_type IN ('veg', 'egg', 'nonveg')),
    jain_friendly   boolean NOT NULL,
    spice_level     smallint NOT NULL CHECK (spice_level BETWEEN 0 AND 5),
    allergens       text[] NOT NULL DEFAULT '{}',
    price           integer NOT NULL CHECK (price > 0),
    prep_minutes    smallint NOT NULL CHECK (prep_minutes > 0),
    rating          numeric(2,1) NOT NULL
);
CREATE INDEX IF NOT EXISTS dishes_restaurant_idx ON dishes (restaurant_id);
CREATE INDEX IF NOT EXISTS dishes_allergens_gin ON dishes USING gin (allergens);

-- One active cart per user; the cart's restaurant is derived from its items.
CREATE TABLE IF NOT EXISTS cart_items (
    user_id     uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    dish_id     text NOT NULL REFERENCES dishes(id),
    quantity    integer NOT NULL CHECK (quantity > 0),
    updated_at  timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (user_id, dish_id)
);

-- A confirmation is a server-side, single-use, expiring snapshot of a previewed cart.
CREATE TABLE IF NOT EXISTS confirmations (
    id                  text PRIMARY KEY,
    user_id             uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    restaurant_id       text NOT NULL REFERENCES restaurants(id),
    cart_hash           text NOT NULL,
    snapshot            jsonb NOT NULL,
    total               integer NOT NULL,
    requires_ack        boolean NOT NULL DEFAULT false,
    ack_reasons         text[] NOT NULL DEFAULT '{}',
    created_at          timestamptz NOT NULL DEFAULT now(),
    expires_at          timestamptz NOT NULL,
    consumed_at         timestamptz,
    superseded_at       timestamptz,
    order_id            text
);
CREATE INDEX IF NOT EXISTS confirmations_user_idx ON confirmations (user_id, created_at DESC);

CREATE TABLE IF NOT EXISTS orders (
    id                  text PRIMARY KEY,
    user_id             uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    restaurant_id       text NOT NULL REFERENCES restaurants(id),
    confirmation_id     text NOT NULL UNIQUE REFERENCES confirmations(id),
    status              text NOT NULL
                        CHECK (status IN ('PLACED','ACCEPTED','PREPARING','OUT_FOR_DELIVERY',
                                          'DELIVERED','CANCELLED')),
    items               jsonb NOT NULL,
    subtotal            integer NOT NULL,
    delivery_fee        integer NOT NULL,
    total               integer NOT NULL,
    eta_minutes         integer NOT NULL,
    prep_minutes        integer NOT NULL,
    travel_minutes      integer NOT NULL,
    delivery_address    text NOT NULL,
    delivery_lat        double precision NOT NULL,
    delivery_lng        double precision NOT NULL,
    placed_at           timestamptz NOT NULL DEFAULT now(),
    updated_at          timestamptz NOT NULL DEFAULT now(),
    next_transition_at  timestamptz,
    cancelled_at        timestamptz
);
CREATE INDEX IF NOT EXISTS orders_user_idx ON orders (user_id, placed_at DESC);
CREATE INDEX IF NOT EXISTS orders_due_idx ON orders (next_transition_at) WHERE next_transition_at IS NOT NULL;

CREATE TABLE IF NOT EXISTS order_events (
    id          bigserial PRIMARY KEY,
    order_id    text NOT NULL REFERENCES orders(id) ON DELETE CASCADE,
    status      text NOT NULL,
    at          timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS order_events_order_idx ON order_events (order_id, id);

-- Genie conversations (per user, so refresh/resume works and isolation is enforced in SQL).
CREATE TABLE IF NOT EXISTS chat_sessions (
    id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id     uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    messages    jsonb NOT NULL DEFAULT '[]',
    state       jsonb NOT NULL DEFAULT '{}',
    created_at  timestamptz NOT NULL DEFAULT now(),
    updated_at  timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS chat_sessions_user_idx ON chat_sessions (user_id, updated_at DESC);
