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
  language?: Language
  tts_voice?: string
  tts_normalize?: boolean
  english_stt?: EnglishStt
  voice_onboarded?: boolean
  share_mode: ShareMode
}

export type ShareMode = 'off' | 'on' | 'limited'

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
  /** Group orders only. */
  group_name?: string
  shares?: Share[]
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
  group_name?: string | null
  your_share?: number | null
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

export interface GroupSummary {
  group_id: string
  name: string
  is_admin: boolean
  member_count: number
  unread: number
  share_here: boolean
}

export interface GroupMember {
  member_id: string
  name: string
  is_admin: boolean
  is_you: boolean
}

export interface GroupInfo {
  group_id: string
  name: string
  is_admin: boolean
  city: string | null
  address: string
  budget: number | null
  members: GroupMember[]
  join_requests: GroupMember[]
  share_here: boolean
}

export interface GroupLine extends CartLine {
  member_id: string
  member_name: string
  yours: boolean
  can_remove: boolean
  your_allergens: string[]
}

export interface Share {
  member_id: string
  name: string
  amount: number
  in_split: boolean
  is_you: boolean
}

export interface GroupCart {
  group_id: string
  is_admin: boolean
  restaurant_id: string | null
  restaurant_name: string | null
  items: GroupLine[]
  item_count: number
  total: number
  eta_minutes: number | null
  budget: number | null
  over_budget: boolean
  delivery_address: string | null
  your_estimated_share: number
  warnings: { code: string; message: string }[]
  pending_shares: Share[]
  members: GroupMember[]
}

export interface GroupPreview {
  confirmation_id: string
  group_name: string
  restaurant_name: string
  items: CartLine[]
  total: number
  eta_minutes: number
  delivery_address: string
  shares: Share[]
  warnings: { code: string; message: string }[]
}

export interface GroupMessage {
  id: number
  kind: 'text' | 'activity' | 'share'
  name: string
  body: string
  deleted: boolean
  can_delete: boolean
  is_you: boolean
  created_at: string
}

export interface MenuSearch {
  restaurants: { id: string; name: string; cuisine: string; rating: number }[]
  note: string | null
}

export interface Menu {
  restaurant: { id: string; name: string }
  dishes: { id: string; name: string; price: number; spice_level: number; allergens: string[] }[]
}

export type Language = 'english' | 'hinglish'
export type EnglishStt = 'browser' | 'server'
export interface VoicePrefs {
  language: Language
  tts_voice: string
  tts_normalize: boolean
  english_stt: EnglishStt
}
