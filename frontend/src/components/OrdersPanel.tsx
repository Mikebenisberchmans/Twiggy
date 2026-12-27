import { Icon } from './Icon'
import { useEffect, useState } from 'react'
import { api } from '../api'
import type { Order } from '../types'
import { OrderTracker } from './OrderTracker'

export function OrdersPanel({ version }: { version: number }) {
  const [orders, setOrders] = useState<Order[]>([])
  useEffect(() => {
    api<Order[]>('/api/orders?limit=5').then(setOrders).catch(() => undefined)
  }, [version])
  return (
    <section className="card panel">
      <h3><Icon name="box" /> Orders</h3>
      {orders.length === 0 ? (
        <p className="muted">No orders yet.</p>
      ) : (
        orders.map((o) => <OrderTracker key={o.order_id} orderId={o.order_id} initial={o} compact />)
      )}
    </section>
  )
}
