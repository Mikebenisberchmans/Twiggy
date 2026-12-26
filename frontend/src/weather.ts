import { useEffect, useState } from 'react'

const CITY: Record<string, [number, number]> = {
  Bengaluru: [12.97, 77.59], Chennai: [13.08, 80.27], Delhi: [28.61, 77.21],
  Hyderabad: [17.39, 78.49], Mumbai: [19.08, 72.88], Pune: [18.52, 73.86],
}
export type Climate = 'hot' | 'chill' | 'mild'
/** Dish-name hints: the menu has no weather tag of its own. */
export const SUITS: Record<Climate, RegExp> = {
  hot: /lassi|juice|curd|salad|shake|cold|ice|raita|buttermilk|chaat/i,
  chill: /soup|tea|coffee|biryani|tikka|kebab|pepper|chettinad|momo|masala/i,
  mild: /dosa|idli|thali|rice|paneer|roll|sandwich|khichdi/i,
}
export function useWeather(city: string) {
  const [w, setW] = useState<{ temp: number; climate: Climate } | null>(null)
  useEffect(() => {
    const at = CITY[city]
    if (!at) return
    let stale = false
    fetch(`https://api.open-meteo.com/v1/forecast?latitude=${at[0]}&longitude=${at[1]}&current=temperature_2m`)
      .then((r) => r.json())
      .then((r) => {
        const temp = Math.round(r.current.temperature_2m)
        if (!stale) setW({ temp, climate: temp >= 30 ? 'hot' : temp <= 22 ? 'chill' : 'mild' })
      })
      .catch(() => {}) // no weather: the panel simply stays neutral
    return () => { stale = true }
  }, [city])
  return w
}
