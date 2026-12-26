/**
 * Authentication state. The Bearer token lives in memory and in sessionStorage (so a page reload keeps you signed in, and closing the tab
 * ends the session). That trade-off is deliberate and documented: sessionStorage is readable by any script running on this origin, so
 * the app renders no untrusted HTML and the token is never put in a URL, a log line or an event. Logout clears everything.
 */
import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import { ApiError, setAuthToken, setUnauthorizedHandler } from '../api/client'
import { authApi } from '../api/resources'
import type { ProfileUpdateBody, RegisterBody, UserProfile } from '../types/api'

const STORAGE_KEY = 'tg.session'

export type AuthStatus = 'loading' | 'authenticated' | 'anonymous'

interface AuthContextValue {
  status: AuthStatus
  user: UserProfile | null
  /** Changes on every login and logout; used to remount (and so reset) everything that holds per-user state. */
  sessionKey: string
  /** A one-time message for the login page, for example "Your session expired." */
  notice: string | null
  login: (email: string, password: string) => Promise<void>
  register: (body: RegisterBody) => Promise<void>
  logout: () => void
  updateProfile: (body: ProfileUpdateBody) => Promise<UserProfile>
  clearNotice: () => void
}

const AuthContext = createContext<AuthContextValue | null>(null)

function readStoredToken(): string | null {
  try {
    return sessionStorage.getItem(STORAGE_KEY)
  } catch {
    return null
  }
}
function storeToken(token: string | null): void {
  try {
    if (token) sessionStorage.setItem(STORAGE_KEY, token)
    else sessionStorage.removeItem(STORAGE_KEY)
  } catch {
    /* storage unavailable (private mode): the session simply lives in memory */
  }
}

export function AuthProvider({ children }: { children: ReactNode }) {
  const [status, setStatus] = useState<AuthStatus>(() => (readStoredToken() ? 'loading' : 'anonymous'))
  const [user, setUser] = useState<UserProfile | null>(null)
  const [sessionKey, setSessionKey] = useState('anonymous')
  const [notice, setNotice] = useState<string | null>(null)
  const nonce = useRef(0)

  const end = useCallback((message: string | null) => {
    setAuthToken(null)
    storeToken(null)
    setUser(null)
    nonce.current += 1
    setSessionKey(`anonymous-${nonce.current}`)
    setStatus('anonymous')
    setNotice(message)
  }, [])

  const begin = useCallback((token: string, profile: UserProfile) => {
    setAuthToken(token)
    storeToken(token)
    setUser(profile)
    nonce.current += 1
    setSessionKey(`user-${profile.id}-${nonce.current}`)
    setStatus('authenticated')
    setNotice(null)
  }, [])

  useEffect(() => {
    setUnauthorizedHandler(() => end('Your session has expired. Please sign in again.'))
    return () => setUnauthorizedHandler(null)
  }, [end])

  useEffect(() => {
    const token = readStoredToken()
    if (!token) return
    const controller = new AbortController()
    setAuthToken(token)
    authApi
      .me(controller.signal)
      .then((profile) => begin(token, profile))
      .catch((error: unknown) => {
        if (error instanceof DOMException && error.name === 'AbortError') return
        end(error instanceof ApiError && error.status === 401 ? 'Your session has expired. Please sign in again.' : null)
      })
    return () => controller.abort()
  }, [begin, end])

  const login = useCallback(async (email: string, password: string) => {
    const res = await authApi.login(email, password)
    begin(res.access_token, res.user)
  }, [begin])

  const register = useCallback(async (body: RegisterBody) => {
    const res = await authApi.register(body)
    begin(res.access_token, res.user)
  }, [begin])

  const updateProfile = useCallback(async (body: ProfileUpdateBody) => {
    const profile = await authApi.updateProfile(body)
    setUser(profile)
    return profile
  }, [])

  const value = useMemo<AuthContextValue>(
    () => ({ status, user, sessionKey, notice, login, register, logout: () => end(null), updateProfile, clearNotice: () => setNotice(null) }),
    [status, user, sessionKey, notice, login, register, end, updateProfile],
  )
  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>
}

/** The signed-in user, or null (also outside an AuthProvider): for components that only need to know WHOSE view they are drawing. */
export function useAuthUser(): UserProfile | null {
  return useContext(AuthContext)?.user ?? null
}

export function useAuth(): AuthContextValue {
  const ctx = useContext(AuthContext)
  if (!ctx) throw new Error('useAuth must be used inside <AuthProvider>')
  return ctx
}
