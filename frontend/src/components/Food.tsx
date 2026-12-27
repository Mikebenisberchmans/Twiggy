const C = '#ff6308', B = '#38bdf8', Y = '#fbbf24', D = '#92400e', G = '#22c55e'
export const FOODS = [
  { name: 'Pizza', art: <><path d="M3 6q9-5 18 0L12 22z" fill={Y} /><path d="M3 6q9-5 18 0" stroke={D} strokeWidth="2.500" fill="none" /><circle cx="9" cy="9" r="2" fill={C} /><circle cx="14" cy="11" r="2" fill={C} /><circle cx="11.500" cy="15" r="1.500" fill={C} /></> },
  { name: 'Burger', art: <><path d="M3 10c0-9 18-9 18 0z" fill={Y} /><rect x="2" y="11" width="20" height="2.500" rx="1.200" fill={G} /><rect x="3" y="14" width="18" height="3.500" rx="1.700" fill={D} /><path d="M3 18.500h18c0 4-18 4-18 0z" fill={Y} /></> },
  { name: 'Biryani', art: <><path d="M4 12c1-9 15-9 16 0z" fill={Y} /><circle cx="9" cy="9" r="1.200" fill={C} /><circle cx="14" cy="8" r="1.200" fill={G} /><path d="M2 12h20c-1 13-19 13-20 0z" fill={C} /></> },
  { name: 'Veg salad', art: <><circle cx="8" cy="9" r="4.500" fill={G} /><circle cx="15" cy="8" r="4.500" fill="#84cc16" /><circle cx="12" cy="10" r="2.500" fill="#ef4444" /><path d="M2 12h20c-1 13-19 13-20 0z" fill={B} /></> },
  { name: 'Cupcake', art: <><path d="M5 13h14l-2 9H7z" fill={B} /><path d="M4 13c-1-4 3-5 4-4 0-6 8-6 8 0 1-1 5 0 4 4z" fill="#f9a8d4" /><circle cx="12" cy="4" r="2" fill="#ef4444" /></> },
]
export const Food = ({ i }: { i: number }) => <svg viewBox="0 0 24 24" aria-hidden="true">{FOODS[i].art}</svg>
/** The five dishes taking turns, zooming in and out. */
export const FoodLoader = () => (
  <span className="food-loader" aria-hidden="true">
    {FOODS.map((f, i) => <span key={f.name} style={{ animationDelay: `${i * 0.7}s` }}><Food i={i} /></span>)}
  </span>
)
