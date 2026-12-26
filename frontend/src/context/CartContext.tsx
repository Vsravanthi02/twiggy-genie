/**
 * The live cart. The server's CartView is the only source of truth: this context stores it, applies each newer version that arrives
 * (from Genie's `cart_updated` events, from direct controls, or from a refresh) and ignores older ones. Controls call the existing cart
 * REST endpoints; nothing is applied optimistically and no amount is computed here.
 */
import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import { ApiError } from '../api/client'
import { cartApi } from '../api/resources'
import type { CartView } from '../types/api'

interface CartContextValue {
  cart: CartView | null
  loaded: boolean
  /** A direct cart control is running: other cart controls wait. */
  busy: boolean
  error: string | null
  refresh: () => Promise<void>
  /** Apply a cart that arrived from the server (an SSE event). Older versions are ignored. */
  applyServerCart: (cart: CartView) => void
  /** Each control resolves to null on success, or the backend's own error message (for example the diet or allergen rejection). */
  add: (dishId: string, quantity: number, conversationId?: string) => Promise<string | null>
  setQuantity: (dishId: string, quantity: number) => Promise<string | null>
  remove: (dishId: string) => Promise<string | null>
  clear: () => Promise<string | null>
  clearError: () => void
}

const CartContext = createContext<CartContextValue | null>(null)

/** True if `incoming` must NOT replace `current` (it is an older snapshot). */
export function isStaleCart(current: CartView | null, incoming: CartView): boolean {
  return !!current && current.version !== null && incoming.version !== null && incoming.version < current.version
}

export function CartProvider({ children }: { children: ReactNode }) {
  const [cart, setCart] = useState<CartView | null>(null)
  const [loaded, setLoaded] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const ref = useRef<CartView | null>(null)
  const busyRef = useRef(false)

  const apply = useCallback((incoming: CartView) => {
    if (isStaleCart(ref.current, incoming)) return
    ref.current = incoming
    setCart(incoming)
  }, [])

  const refresh = useCallback(async () => {
    try {
      apply(await cartApi.get())
      setError(null)
    } catch (e) {
      if (!(e instanceof DOMException)) setError(e instanceof ApiError ? e.message : 'Could not load your cart.')
    } finally {
      setLoaded(true)
    }
  }, [apply])

  useEffect(() => {
    void refresh()
  }, [refresh])

  const mutate = useCallback(async (fn: () => Promise<CartView>): Promise<string | null> => {
    if (busyRef.current) return 'Another cart change is still in progress.'
    busyRef.current = true
    setBusy(true)
    setError(null)
    try {
      apply(await fn())
      return null
    } catch (e) {
      const message = e instanceof ApiError ? e.message : 'The cart could not be updated.'
      setError(message)
      await refresh() // reconcile: show what the server really has after a failure
      return message
    } finally {
      busyRef.current = false
      setBusy(false)
    }
  }, [apply, refresh])

  const value = useMemo<CartContextValue>(() => ({
    cart, loaded, busy, error, refresh, applyServerCart: apply,
    add: (dishId, quantity, conversationId) => mutate(() => cartApi.add(dishId, quantity, conversationId)),
    setQuantity: (dishId, quantity) => mutate(() => cartApi.setQuantity(dishId, quantity)),
    remove: (dishId) => mutate(() => cartApi.remove(dishId)),
    clear: () => mutate(() => cartApi.clear()),
    clearError: () => setError(null),
  }), [cart, loaded, busy, error, refresh, apply, mutate])
  return <CartContext.Provider value={value}>{children}</CartContext.Provider>
}

export function useCart(): CartContextValue {
  const ctx = useContext(CartContext)
  if (!ctx) throw new Error('useCart must be used inside <CartProvider>')
  return ctx
}
