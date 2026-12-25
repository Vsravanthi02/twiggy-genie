/**
 * Order data and tracking. The backend has NO order-status stream (no SSE or WebSocket), so tracking is bounded polling:
 * only while at least one order is still in progress, only while the tab is visible, every 3 seconds. Terminal orders are never polled.
 * This is a functional fallback, not the live-stream tracking the competition mentions as an enhancement.
 */
import { useCallback, useEffect, useRef, useState } from 'react'
import { ApiError } from '../api/client'
import { ordersApi } from '../api/resources'
import type { OrderStatus, OrderView } from '../types/api'

export const POLL_MS = 3000
export const TERMINAL: readonly OrderStatus[] = ['DELIVERED', 'CANCELLED']
export const isTerminal = (s: OrderStatus): boolean => TERMINAL.includes(s)

function usePolling(active: boolean, tick: () => void): void {
  const tickRef = useRef(tick)
  useEffect(() => {
    tickRef.current = tick
  })
  useEffect(() => {
    if (!active) return
    let timer: ReturnType<typeof setInterval> | null = null
    const start = () => {
      if (timer === null) timer = setInterval(() => tickRef.current(), POLL_MS)
    }
    const stop = () => {
      if (timer !== null) {
        clearInterval(timer)
        timer = null
      }
    }
    const onVisibility = () => {
      if (document.hidden) stop()
      else {
        tickRef.current() // catch up immediately when the tab comes back
        start()
      }
    }
    if (!document.hidden) start()
    document.addEventListener('visibilitychange', onVisibility)
    return () => {
      stop()
      document.removeEventListener('visibilitychange', onVisibility)
    }
  }, [active])
}

export function useOrders() {
  const [orders, setOrders] = useState<OrderView[]>([])
  const [loaded, setLoaded] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [cancelling, setCancelling] = useState<number | null>(null)
  const [actionError, setActionError] = useState<string | null>(null)

  const refresh = useCallback(async () => {
    try {
      setOrders((await ordersApi.list(20)).orders)
      setError(null)
    } catch (e) {
      if (!(e instanceof DOMException)) setError(e instanceof ApiError ? e.message : 'Could not load your orders.')
    } finally {
      setLoaded(true)
    }
  }, [])

  useEffect(() => {
    void refresh()
  }, [refresh])

  usePolling(orders.some((o) => !isTerminal(o.status)), () => void refresh())

  const cancel = useCallback(async (orderId: number): Promise<boolean> => {
    setCancelling(orderId)
    setActionError(null)
    try {
      const result = await ordersApi.cancel(orderId)
      setOrders((cur) => cur.map((o) => (o.order_id === orderId ? result.order : o)))
      return true
    } catch (e) {
      setActionError(e instanceof ApiError ? e.message : 'The order could not be cancelled.')
      await refresh() // the order may have moved on (for example to PREPARING) before the cancel arrived: show the truth
      return false
    } finally {
      setCancelling(null)
    }
  }, [refresh])

  return { orders, loaded, error, refresh, cancel, cancelling, actionError, clearActionError: () => setActionError(null) }
}

/** Follow ONE order (the success card in the chat) until it reaches a terminal state. */
export function usePolledOrder(initial: OrderView): OrderView {
  const [order, setOrder] = useState(initial)
  usePolling(!isTerminal(order.status), () => {
    ordersApi.get(order.order_id).then(setOrder).catch(() => undefined)
  })
  return order
}
