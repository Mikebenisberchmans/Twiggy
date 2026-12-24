import { useCallback, useEffect, useState } from 'react'
import { api, tokenStore } from './api'
import { AuthPage } from './components/AuthPage'
import { CartPanel } from './components/CartPanel'
import { ChatPanel } from './components/ChatPanel'
import { Dashboard } from './components/Dashboard'
import { OrdersPanel } from './components/OrdersPanel'
import { ProfileDialog } from './components/ProfileDialog'
import { SuggestionsPanel } from './components/SuggestionsPanel'
import type { Cart, Profile } from './types'

export default function App() {
  const [profile, setProfile] = useState<Profile | null>(null)
  const [booting, setBooting] = useState(!!tokenStore.get())
  const [cart, setCart] = useState<Cart | null>(null)
  const [showProfile, setShowProfile] = useState(false)
  const [ordersVersion, setOrdersVersion] = useState(0)
  const [chatSession, setChatSession] = useState(() => localStorage.getItem('twiggy_session'))
  const [chatTurn, setChatTurn] = useState(0)
  const [panelAdds, setPanelAdds] = useState(0)
  const [showDashboard, setShowDashboard] = useState(false)

  const onTurnDone = useCallback((sessionId: string | null) => {
    setChatSession(sessionId)
    setChatTurn((n) => n + 1)
  }, [])

  const refreshCart = useCallback(async () => {
    try {
      setCart(await api<Cart>('/api/cart'))
    } catch {
      /* the logout handler deals with 401 */
    }
  }, [])

  const refreshProfile = useCallback(async () => {
    try {
      setProfile(await api<Profile>('/api/me'))
    } catch {
      /* the logout handler deals with 401 */
    }
  }, [])

  useEffect(() => {
    if (!tokenStore.get()) return
    api<Profile>('/api/me')
      .then((p) => {
        setProfile(p)
        void refreshCart()
      })
      .catch(() => tokenStore.clear())
      .finally(() => setBooting(false))
  }, [refreshCart])

  useEffect(() => {
    const onLogout = () => {
      setProfile(null)
      setShowDashboard(false)
    }
    window.addEventListener('twiggy:logout', onLogout)
    return () => window.removeEventListener('twiggy:logout', onLogout)
  }, [])

  if (booting) return <div className="center muted">Loading…</div>
  if (!profile)
    return (
      <AuthPage
        onAuthed={(token, p) => {
          tokenStore.set(token)
          setProfile(p)
          void refreshCart()
        }}
      />
    )

  return (
    <div className="app">
      <header className="topbar">
        <div className="brand">
          <span className="logo">🌿</span> Twiggy <span className="muted">· Genie</span>
        </div>
        <div className="topbar-right">
          <button
            className={`chip ${showDashboard ? 'on' : ''}`}
            aria-pressed={showDashboard}
            onClick={() => setShowDashboard((v) => !v)}
          >
            Dashboard
          </button>
          <button className="chip" onClick={() => setShowProfile(true)} title="Profile and diet">
            {profile.name || profile.email} · {profile.diet} · {profile.city}
            {profile.allergens.length > 0 && ` · no ${profile.allergens.join(', ')}`}
          </button>
          <button
            className="btn ghost"
            onClick={() => {
              tokenStore.clear()
              localStorage.removeItem('twiggy_session')
              setProfile(null)
              setCart(null)
              setChatSession(null)
              setShowDashboard(false)
            }}
          >
            Log out
          </button>
        </div>
      </header>
      {showDashboard && (
        <Dashboard
          refreshKey={`${JSON.stringify(profile)}:${ordersVersion}`}
          cartDishIds={new Set(cart?.items.map((i) => i.dish_id))}
          onAdded={() => {
            setPanelAdds((n) => n + 1) // any open order preview is now out of date
            void refreshCart()
          }}
          onClose={() => setShowDashboard(false)}
        />
      )}
      {/* Hidden, not removed: a reply that is still streaming must survive a visit to the dashboard. */}
      <main className="layout" hidden={showDashboard}>
        <SuggestionsPanel
          sessionId={chatSession}
          turn={chatTurn}
          refreshKey={`${JSON.stringify(profile)}:${ordersVersion}`}
          cartDishIds={new Set(cart?.items.map((i) => i.dish_id))}
          onAdded={() => {
            setPanelAdds((n) => n + 1)
            void refreshCart()
          }}
        />
        <ChatPanel
          cartEdits={panelAdds}
          onTurnDone={onTurnDone}
          onCartMayHaveChanged={refreshCart}
          onOrderPlaced={() => setOrdersVersion((v) => v + 1)}
          onProfileMayHaveChanged={refreshProfile}
        />
        <aside className="side">
          <CartPanel cart={cart} onChanged={refreshCart} />
          <OrdersPanel version={ordersVersion} />
        </aside>
      </main>
      {showProfile && (
        <ProfileDialog
          profile={profile}
          onClose={() => setShowProfile(false)}
          onSaved={(p) => {
            setProfile(p)
            setShowProfile(false)
            void refreshCart()
          }}
        />
      )}
    </div>
  )
}
