import { useEffect } from 'react'
import { LogOut, MessageCircle, Receipt, UserRound } from 'lucide-react'
import { NavLink, Outlet } from 'react-router-dom'
import { useAuth } from '../../context/AuthContext'
import { Logo } from './ui'

const link = ({ isActive }: { isActive: boolean }) => `inline-flex min-h-10 items-center gap-1.5 rounded-lg px-2.5 text-sm font-semibold ${isActive ? 'bg-brand-100 text-ink' : 'text-muted hover:bg-brand-50'}`

export function AppShell() {
  const { logout } = useAuth()
  // The app shell fills the viewport exactly and every region inside it (chat, sidebar, cart, orders, profile) scrolls on its own, so the
  // PAGE must never scroll: anything extra in <body> (a browser-extension widget, a portal, sub-pixel rounding at some zoom levels) would
  // otherwise add an outer scrollbar and a blank area under the composer. Scoped to the shell: login and register still scroll normally.
  useEffect(() => {
    const root = document.documentElement
    root.classList.add('overflow-hidden')
    return () => root.classList.remove('overflow-hidden')
  }, [])
  return (
    <div className="fixed inset-0 flex flex-col overflow-hidden">
      <a href="#main" className="sr-only focus:not-sr-only focus:absolute focus:left-2 focus:top-2 focus:z-50 focus:rounded focus:bg-white focus:px-3 focus:py-2">Skip to content</a>
      <header className="flex items-center justify-between gap-2 border-b border-line bg-white px-3 py-2">
        <Logo size={28} />
        <nav aria-label="Main" className="flex items-center gap-1">
          <NavLink to="/" end className={link}><MessageCircle className="size-4" aria-hidden="true" /><span className="hidden sm:inline">Genie</span><span className="sr-only sm:hidden">Genie</span></NavLink>
          <NavLink to="/orders" className={link}><Receipt className="size-4" aria-hidden="true" /><span className="hidden sm:inline">Orders</span><span className="sr-only sm:hidden">Orders</span></NavLink>
          <NavLink to="/profile" className={link}><UserRound className="size-4" aria-hidden="true" /><span className="hidden sm:inline">Profile</span><span className="sr-only sm:hidden">Profile</span></NavLink>
          <button type="button" onClick={logout} className="inline-flex min-h-10 items-center gap-1.5 rounded-lg px-2.5 text-sm font-semibold text-muted hover:bg-brand-50"><LogOut className="size-4" aria-hidden="true" /><span className="hidden sm:inline">Log out</span><span className="sr-only sm:hidden">Log out</span></button>
        </nav>
      </header>
      <main id="main" className="flex min-h-0 flex-1 flex-col"><Outlet /></main>
    </div>
  )
}
