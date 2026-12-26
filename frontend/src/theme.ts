export const getTheme = () => localStorage.getItem('twiggy_theme') ?? 'light'
export function setTheme(t: string) {
  localStorage.setItem('twiggy_theme', t)
  document.documentElement.dataset.theme = t
}
