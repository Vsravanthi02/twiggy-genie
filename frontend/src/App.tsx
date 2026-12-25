import { Navigate, Route, Routes } from 'react-router-dom'
import { AppShell } from './components/common/AppShell'
import { Spinner } from './components/common/ui'
import { AuthProvider, useAuth } from './context/AuthContext'
import { CartProvider } from './context/CartContext'
import { LoginPage, RegisterPage } from './pages/AuthPages'
import { GeniePage } from './pages/GeniePage'
import { OrdersPage } from './pages/OrdersPage'
import { ProfilePage } from './pages/ProfilePage'

/** Everything inside is keyed by the auth session: login/logout remounts it, so no per-user state can leak between accounts. */
function Protected() {
  const { status, sessionKey } = useAuth()
  if (status === 'loading') return <div className="flex h-dvh items-center justify-center"><Spinner label="Checking your session" /></div>
  if (status === 'anonymous') return <Navigate to="/login" replace />
  return (
    <CartProvider key={sessionKey}>
      <Routes>
        <Route element={<AppShell />}>
          <Route index element={<GeniePage />} />
          <Route path="orders" element={<OrdersPage />} />
          <Route path="profile" element={<ProfilePage />} />
          <Route path="*" element={<Navigate to="/" replace />} />
        </Route>
      </Routes>
    </CartProvider>
  )
}

function Public({ children }: { children: React.ReactNode }) {
  const { status } = useAuth()
  if (status === 'loading') return <div className="flex h-dvh items-center justify-center"><Spinner label="Checking your session" /></div>
  if (status === 'authenticated') return <Navigate to="/" replace />
  return <>{children}</>
}

export function App() {
  return (
    <AuthProvider>
      <Routes>
        <Route path="/login" element={<Public><LoginPage /></Public>} />
        <Route path="/register" element={<Public><RegisterPage /></Public>} />
        <Route path="/*" element={<Protected />} />
      </Routes>
    </AuthProvider>
  )
}
