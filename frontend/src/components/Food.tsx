/** The dishes that orbit the mic. Photos live in public/foods/<name>.webp. */
export const FOODS = ['pizza', 'burger', 'biryani', 'veg-salad', 'gulab-jamun', 'curd-rice', 'dal-tadka', 'masala-dosa']
export const foodSrc = (name: string) => `/foods/${name}.svg`
// Preload, so the orbit never pops in half drawn.
for (const name of FOODS) new Image().src = foodSrc(name)
