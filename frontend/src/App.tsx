import { lazy, Suspense } from 'react'
import { Icon } from './components/Icon'
import { useCallback, useEffect, useState } from 'react'
import { api, tokenStore } from './api'
import { GUEST_MODE, startGuest } from './guest'
import { AuthPage } from './components/AuthPage'
import { CartPanel } from './components/CartPanel'
import { ChatPanel } from './components/ChatPanel'
import { Dashboard } from './components/Dashboard'
import { GroupsView } from './components/groups/GroupsView'
import { JoinDialog } from './components/groups/JoinDialog'
import logo from './assets/logo.png'
import { OrdersPanel } from './components/OrdersPanel'
import { ProfileDialog } from './components/ProfileDialog'
import { SuggestionsPanel } from './components/SuggestionsPanel'
import { VoiceOnboarding } from './components/VoiceOnboarding'
import { voicePrefs } from './speech/prefs'
import type { Cart, Profile } from './types'

// three.js is large, so the pot loads after the rest of the app.
const Pot = lazy(() => import('./components/Pot').then((m) => ({ default: m.Pot })))

export default function App() {
  const [profile, setProfile] = useState<Profile | null>(null)
  const [booting, setBooting] = useState(GUEST_MODE || !!tokenStore.get())
  const [signedOut, setSignedOut] = useState(false) // a guest who pressed Log out sees the login page
  const [cart, setCart] = useState<Cart | null>(null)
  const [showProfile, setShowProfile] = useState(false)
  const [ordersVersion, setOrdersVersion] = useState(0)
  const [chatSession, setChatSession] = useState(() => localStorage.getItem('twiggy_session'))
  const [chatTurn, setChatTurn] = useState(0)
  const [panelAdds, setPanelAdds] = useState(0)
  const [showDashboard, setShowDashboard] = useState(false)
  const [showGroups, setShowGroups] = useState(false)
  const [openGroup, setOpenGroup] = useState<string | null>(null)
  const [chatKey, setChatKey] = useState(0) // a new key is a freshly mounted chat
  const [live, setLive] = useState(false)
  const [sheet, setSheet] = useState(false)
  const [basket, setBasket] = useState(false) // phones only
  const [fresh, setFresh] = useState(false)
  const onFresh = useCallback(() => setFresh(true), [])
  // Kept in the address bar until dealt with, so it survives logging in or signing up.
  const [invite, setInvite] = useState(() => new URLSearchParams(window.location.search).get('invite'))

  const closeInvite = () => {
    window.history.replaceState(null, '', window.location.pathname)
    setInvite(null)
  }
  const closeGroups = () => {
    setShowGroups(false)
    setOrdersVersion((v) => v + 1) // a group order may have been placed meanwhile
  }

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

  /** Show one saved chat, or a brand-new one for null. */
  const openChat = (sessionId: string | null, voice: boolean) => {
    if (sessionId) localStorage.setItem('twiggy_session', sessionId)
    else localStorage.removeItem('twiggy_session')
    setChatSession(sessionId)
    setLive(voice)
    setChatKey((k) => k + 1)
    setShowDashboard(false)
    setShowGroups(false)
    void refreshCart()
  }

  // Restores a saved login. In guest mode, a visitor without one (or whose token expired) gets a new guest.
  useEffect(() => {
    if (profile || signedOut || (!tokenStore.get() && !GUEST_MODE)) return
    let stale = false
    const load = async () => {
      if (tokenStore.get()) {
        try {
          return await api<Profile>('/api/me')
        } catch {
          tokenStore.clear()
        }
      }
      return GUEST_MODE ? startGuest() : null
    }
    load()
      .then((p) => {
        if (stale || !p) return
        setProfile(p)
        void refreshCart()
      })
      .catch(() => undefined) // the login page is the fallback
      .finally(() => {
        if (!stale) setBooting(false)
      })
    return () => {
      stale = true
    }
  }, [profile, signedOut, refreshCart])

  useEffect(() => {
    const onLogout = () => {
      localStorage.removeItem('twiggy_session')
      setChatSession(null)
      if (GUEST_MODE) setBooting(true)
      setProfile(null)
      setShowDashboard(false)
      setShowGroups(false)
      setLive(false)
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
          setSignedOut(false)
          setProfile(p)
          void refreshCart()
        }}
      />
    )

  return (
    <div className="app">
      <header className="topbar">
        <div className="brand">
          <img src={logo} alt="" /> Twiggy · <span className="genie-name">Genie</span>
        </div>
        <div className="topbar-right">
          <button
            className="btn ghost"
            onClick={() => {
              setSignedOut(true)
              tokenStore.clear()
              localStorage.removeItem('twiggy_session')
              setProfile(null)
              setCart(null)
              setChatSession(null)
              setShowDashboard(false)
              setShowGroups(false)
              setOpenGroup(null)
              setLive(false)
            }}
          >
            Log out
          </button>
        </div>
      </header>
      <div className="shell">
        <nav className="rail">
          <button className="rail-me" onClick={() => setShowProfile(true)} title="Profile and diet">
            <b>{(profile.name || profile.email)[0].toUpperCase()}</b>
            <span>{profile.name || 'Profile'}</span>
          </button>
          <button
            className={showDashboard ? 'on' : ''}
            aria-pressed={showDashboard}
            onClick={() => {
              setShowGroups(false)
              setShowDashboard((v) => !v)
            }}
          >
            <i><Icon name="bars" /></i>Dashboard
          </button>
          <button
            className={showGroups ? 'on' : ''}
            aria-pressed={showGroups}
            onClick={() => {
              setShowDashboard(false)
              if (showGroups) closeGroups()
              else setShowGroups(true)
            }}
          >
            <i><Icon name="group" /></i>Groups
          </button>
          <button className="basket-tab" aria-pressed={basket} onClick={() => { setShowDashboard(false); setShowGroups(false); setBasket(!basket) }}>
            <i><Icon name="basket" /></i>{basket ? 'Chat' : 'Bucket'}
          </button>
          <Suspense fallback={null}>
          <Pot
            fresh={fresh}
            onOpen={() => {
              setFresh(false)
              setSheet(true)
            }}
          />
          </Suspense>
        </nav>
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
      {showGroups && <GroupsView initialGroup={openGroup} onClose={closeGroups} />}
      {/* Hidden, not removed: a reply that is still streaming must survive a visit to the dashboard. */}
      <main className={`layout ${basket ? 'basket' : ''}`} hidden={showDashboard || showGroups}>
        <ChatPanel
          key={chatKey}
          prefs={voicePrefs(profile)}
          live={live}
          onVoice={() => openChat(null, true)}
          onSuggestions={() => {
            setFresh(false)
            setSheet(true)
          }}
          onExitLive={() => setLive(false)}
          onOpenSession={(id) => openChat(id, false)}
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
      </div>
      {/* Always mounted, so the pot knows when a search brings new dishes. */}
      <div
        className={`sheet ${sheet ? 'open' : ''}`}
        inert={!sheet}
        onClick={(e) => e.target === e.currentTarget && setSheet(false)}
        onKeyDown={(e) => e.key === 'Escape' && setSheet(false)}
      >
        <div className="sheet-box" role="dialog" aria-label="Suggestions for you">
          <button className="btn ghost" onClick={() => setSheet(false)}>Close</button>
        <SuggestionsPanel
          city={profile.city}
          onFresh={onFresh}
          sessionId={chatSession}
          turn={chatTurn}
          refreshKey={`${JSON.stringify(profile)}:${ordersVersion}`}
          cartDishIds={new Set(cart?.items.map((i) => i.dish_id))}
          onAdded={() => {
            setPanelAdds((n) => n + 1)
            void refreshCart()
          }}
        />
        </div>
      </div>
      {profile.voice_onboarded === false && <VoiceOnboarding profile={profile} onDone={setProfile} />}
      {invite && (
        <JoinDialog
          token={invite}
          onClose={closeInvite}
          onOpen={(groupId) => {
            closeInvite()
            setOpenGroup(groupId)
            setShowDashboard(false)
            setShowGroups(true)
          }}
        />
      )}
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
