export type Diet = 'veg' | 'nonveg' | 'jain' | 'eggetarian'

export interface Profile {
  id: string
  email: string
  name: string
  diet: Diet
  allergens: string[]
  city: string
  address: string
  budget: number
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
