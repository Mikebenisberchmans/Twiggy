-- Weekly / monthly junk-food limits and the junk order history.
-- Applied by `uv run twiggy-migrate`; also safe to paste into the Supabase SQL editor.

-- NULL means no limit.
ALTER TABLE users ADD COLUMN IF NOT EXISTS junk_weekly_limit integer CHECK (junk_weekly_limit >= 0);
ALTER TABLE users ADD COLUMN IF NOT EXISTS junk_monthly_limit integer CHECK (junk_monthly_limit >= 0);

-- Junk portions in this order.
ALTER TABLE orders ADD COLUMN IF NOT EXISTS junk_count integer NOT NULL DEFAULT 0;

-- One row per junk dish per order: the source for limits and for analytics.
-- Whether an order was cancelled is read from orders.status.
CREATE TABLE IF NOT EXISTS junk_items (
    order_id        text NOT NULL REFERENCES orders(id) ON DELETE CASCADE,
    dish_id         text NOT NULL,
    user_id         uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    restaurant_id   text NOT NULL,
    dish_name       text NOT NULL,
    quantity        integer NOT NULL CHECK (quantity > 0),
    unit_price      integer NOT NULL,
    ordered_at      timestamptz NOT NULL,
    PRIMARY KEY (order_id, dish_id)
);
CREATE INDEX IF NOT EXISTS junk_items_user_idx ON junk_items (user_id, ordered_at);
