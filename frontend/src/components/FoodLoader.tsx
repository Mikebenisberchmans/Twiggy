import { FOODS, foodSrc } from './Food'

/** Text-sized dishes taking turns beside a running tool's name. */
export const FoodLoader = () => (
  <span className="food-loader" aria-hidden="true">
    {FOODS.map((name, i) => <img key={name} src={foodSrc(name)} alt="" style={{ animationDelay: `${i * 0.5}s` }} />)}
  </span>
)
