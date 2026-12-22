import type { Favourites } from '../types'

export function FavouriteList({ favourites }: { favourites: Favourites }) {
  const all = [
    ...favourites.restaurants.map((r) => ({ key: r.restaurant_id, name: r.name, count: r.order_count })),
    ...favourites.dishes.map((d) => ({ key: d.name, name: d.name, count: d.order_count })),
  ]
  return (
    <ul className="favs small">
      {all.map((f) => (
        <li key={f.key}>
          {f.name} <span className="muted">ordered {f.count}×</span>
        </li>
      ))}
    </ul>
  )
}
