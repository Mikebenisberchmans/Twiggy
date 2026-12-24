export type Diet = 'veg' | 'nonveg' | 'jain' | 'eggetarian'

export interface JunkUsage {
  this_order: number
  week_used: number
  week_limit: number | null
  month_used: number
  month_limit: number | null
}

export interface Profile {
  id: string
  email: string
  name: string
  diet: Diet
  allergens: string[]
  city: string
  address: string
  budget: number
  junk_weekly_limit: number | null
  junk_monthly_limit: number | null
}

export interface CartLine {
  dish_id: string
  name: string
  quantity: number
  unit_price: number
  line_total: number
  spice_level: number
}

export interface Cart {
  restaurant_id: string | null
  restaurant_name: string | null
  items: CartLine[]
  item_count: number
  subtotal: number
  delivery_fee: number
  total: number
  eta_minutes: number | null
  warnings: { code: string; message: string }[]
  junk: JunkUsage | null
}

export interface Preview {
  confirmation_id: string
  restaurant_name: string
  items: CartLine[]
  total: number
  eta_minutes: number
  delivery_address: string
  requires_acknowledgement: boolean
  acknowledgement_reasons: string[]
  warnings: { code: string; message: string }[]
  junk?: JunkUsage
  expires_in_seconds: number
}

export interface Order {
  order_id: string
  status: OrderStatus
  restaurant_name: string
  items: CartLine[]
  total: number
  eta_minutes: number
  delivery_address: string
  timeline: { status: OrderStatus; at: string }[]
  cancellable: boolean
}

export type OrderStatus =
  | 'PLACED'
  | 'ACCEPTED'
  | 'PREPARING'
  | 'OUT_FOR_DELIVERY'
  | 'DELIVERED'
  | 'CANCELLED'

export interface ToolTrace {
  id: string
  name: string
  args: Record<string, unknown>
  status: 'running' | 'ok' | 'error'
  data?: Record<string, unknown>
}

/** A chat item: user text, assistant text (streamed), a tool call, or a rich card. */
export type ChatItem =
  | { kind: 'user'; text: string }
  | { kind: 'assistant'; text: string; streaming?: boolean }
  | { kind: 'tool'; trace: ToolTrace }
  | { kind: 'preview'; preview: Preview; resolved: boolean }
  | { kind: 'order'; orderId: string }
  | { kind: 'error'; text: string }

export type DayType = 'weekday' | 'weekend'

export interface SuggestedDish {
  dish_id: string
  name: string
  restaurant_id: string
  restaurant_name: string
  cuisine: string
  veg_type: string
  spice_level: number
  price: number
  rating: number
  eta_minutes: number
  times_ordered: number
  reason: string
}

export interface Favourites {
  restaurants: { restaurant_id: string; name: string; order_count: number }[]
  dishes: { name: string; order_count: number }[]
}

export interface OverallSuggestions {
  day_type: DayType
  today: DayType
  preferences: Record<DayType, { order_count: number; top_cuisines: string[]; average_total: number | null }>
  usuals: SuggestedDish[]
  favourites: Favourites
  from_favourites: SuggestedDish[]
  top_rated: SuggestedDish[]
}

export interface QuerySuggestions {
  key: string | null
  query_text: string | null
  picked: string[]
  groups: { label: string; total_matches: number; dishes: SuggestedDish[] }[]
}

export type Period = 'week' | 'month' | 'year' | 'overall'

export interface RankedDish {
  dish_id: string
  name: string
  restaurant_name: string
  quantity: number
  orders: number
  price: number | null
  unavailable_reason: string | null
}

export interface Analytics {
  period: Period
  start: string | null
  has_orders: boolean
  summary: {
    spend: number
    orders: number
    average_order: number
    portions: number
    cancelled: number
  }
  previous: { spend: number; orders: number } | null
  trend: { label: string; start: string; spend: number; orders: number }[]
  restaurants: { restaurant_id: string; name: string; orders: number; spend: number }[]
  cuisines: { name: string; orders: number; spend: number }[]
  dishes: RankedDish[]
  habits: {
    meal_times: { window: string; label: string; orders: number }[]
    weekday_orders: number
    weekend_orders: number
    veg_portions: number
    egg_portions: number
    nonveg_portions: number
    average_spice: number | null
  }
  junk: { period_portions: number; usage: JunkUsage }
  over_budget_orders: number
  insights: string[]
}
