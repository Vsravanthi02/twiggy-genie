import { act, render, renderHook, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { OrdersPage } from '../../pages/OrdersPage'
import { orderOf } from '../../test/helpers'
import { POLL_MS, useOrders } from '../../hooks/useOrders'
import { OrderCard } from './OrderCard'
import { OrderTimeline } from './OrderTimeline'

const json = (b: unknown, status = 200) => new Response(JSON.stringify(b), { status, headers: { 'Content-Type': 'application/json' } })

describe('OrderTimeline', () => {
  it('marks earlier steps done and the current step as current', () => {
    render(<OrderTimeline status="PREPARING" />)
    const items = screen.getAllByRole('listitem')
    expect(items).toHaveLength(5)
    expect(items[2]).toHaveAttribute('aria-current', 'step')
    expect(items[0]).toHaveTextContent('(done)')
    expect(items[4]).toHaveTextContent('(not reached yet)')
  })
  it('shows a cancelled order as cancelled, not as a progress bar', () => {
    render(<OrderTimeline status="CANCELLED" />)
    expect(screen.getByText(/cancelled/i)).toBeInTheDocument()
    expect(screen.queryByRole('list')).toBeNull()
  })
})

describe('OrderCard', () => {
  it('offers cancel only when the server says the order is cancellable', () => {
    const { rerender } = render(<OrderCard order={orderOf('PLACED')} onCancel={vi.fn()} />)
    expect(screen.getByRole('button', { name: 'Cancel order' })).toBeInTheDocument()
    rerender(<OrderCard order={orderOf('OUT_FOR_DELIVERY')} onCancel={vi.fn()} />)
    expect(screen.queryByRole('button', { name: 'Cancel order' })).toBeNull()
  })
})

describe('order polling', () => {
  beforeEach(() => vi.useFakeTimers({ shouldAdvanceTime: true }))
  afterEach(() => vi.unstubAllGlobals())

  it('polls only while an order is in progress and stops at a terminal state', async () => {
    const f = vi.fn()
      .mockResolvedValueOnce(json({ orders: [orderOf('PLACED')] }))
      .mockResolvedValueOnce(json({ orders: [orderOf('DELIVERED')] }))
      .mockResolvedValue(json({ orders: [orderOf('DELIVERED')] }))
    vi.stubGlobal('fetch', f)
    const { result } = renderHook(() => useOrders())
    await waitFor(() => expect(result.current.orders[0]?.status).toBe('PLACED'))
    expect(f).toHaveBeenCalledTimes(1)
    await act(async () => { await vi.advanceTimersByTimeAsync(POLL_MS + 50) })
    await waitFor(() => expect(result.current.orders[0]?.status).toBe('DELIVERED'))
    const calls = f.mock.calls.length
    await act(async () => { await vi.advanceTimersByTimeAsync(POLL_MS * 5) })
    expect(f.mock.calls.length).toBe(calls)
  })
  it('does not poll while the tab is hidden', async () => {
    const f = vi.fn().mockResolvedValue(json({ orders: [orderOf('PLACED')] }))
    vi.stubGlobal('fetch', f)
    Object.defineProperty(document, 'hidden', { configurable: true, get: () => true })
    renderHook(() => useOrders())
    await waitFor(() => expect(f).toHaveBeenCalledTimes(1))
    await act(async () => { await vi.advanceTimersByTimeAsync(POLL_MS * 4) })
    expect(f).toHaveBeenCalledTimes(1)
    Object.defineProperty(document, 'hidden', { configurable: true, get: () => false })
  })
})

describe('OrdersPage cancellation', () => {
  afterEach(() => vi.unstubAllGlobals())
  it('asks for explicit confirmation before cancelling and then calls the cancel endpoint once', async () => {
    vi.useRealTimers()
    const f = vi.fn().mockImplementation((url: string, init?: RequestInit) => {
      if (url.includes('/cancel')) return Promise.resolve(json({ order: orderOf('CANCELLED') }))
      expect(init?.method ?? 'GET').toBe('GET')
      return Promise.resolve(json({ orders: [orderOf('PLACED')] }))
    })
    vi.stubGlobal('fetch', f)
    render(<OrdersPage />)
    await userEvent.click(await screen.findByRole('button', { name: 'Cancel order' }))
    expect(f.mock.calls.some((c) => String(c[0]).includes('/cancel'))).toBe(false) // nothing cancelled until confirmed
    await userEvent.click(screen.getByRole('button', { name: 'Yes, cancel it' }))
    await waitFor(() => expect(screen.getByText(/This order was cancelled/)).toBeInTheDocument())
    expect(f.mock.calls.filter((c) => String(c[0]).includes('/cancel'))).toHaveLength(1)
  })
})
