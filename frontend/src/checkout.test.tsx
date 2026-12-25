/** The Checkout button: one click is one request, with immediate feedback, and it can only ever produce a preview. */
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { App } from './App'
import { setAuthToken } from './api/client'
import { bytes, cartOf, confirmation, orderOf, streamOf } from './test/helpers'
import type { CartView, UserProfile } from './types/api'

const user: UserProfile = { id: 1, email: 'asha@example.com', city: 'Bengaluru', delivery_address: '1 MG Road', diet: 'veg', allergens: [], default_budget: null, lat: null, lng: null }
const json = (b: unknown, status = 200) => new Response(JSON.stringify(b), { status, headers: { 'Content-Type': 'application/json' } })
let seq = 0
const frame = (type: string, data: object, turn = 't1') => `id: ${++seq}\nevent: ${type}\ndata: ${JSON.stringify({ type, conversation_id: 'c1', turn_id: turn, seq, ts: 'x', data })}\n\n`
const sse = (...f: string[]) => new Response(streamOf([bytes(f.join(''))]), { status: 200, headers: { 'Content-Type': 'text/event-stream' } })
const done = (pending: object | null = null, state = 'SHOPPING', turn = 't1') => frame('done', { status: 'completed', approval_state: state, final_text: null, pending }, turn)
const preview = (turn = 't1', id = 'ap_1', total = '343.00') => sse(
  frame('conversation_started', { model: 'm' }, turn), frame('confirmation_required', confirmation(id, total), turn),
  done({ approval_id: id, stage: 'initial', total, expires_at: '2099-01-01T00:00:00Z' }, 'AWAITING_ORDER_APPROVAL', turn))

let cart: CartView | null
let chatBodies: Record<string, unknown>[]
let calls: string[]
let chat: (body: Record<string, unknown>) => Response | Promise<Response>

beforeEach(() => {
  seq = 0
  cart = cartOf(1)
  chatBodies = []
  calls = []
  chat = () => preview()
  vi.stubGlobal('fetch', vi.fn(async (input: string, init?: RequestInit) => {
    const url = String(input)
    const method = init?.method ?? 'GET'
    calls.push(`${method} ${url}`)
    if (url.endsWith('/api/auth/login')) return json({ access_token: 'tok', token_type: 'bearer', user })
    if (url.endsWith('/api/auth/me')) return json(user)
    if (url.endsWith('/api/cart') && method === 'GET') return json(cart ?? { ...cartOf(1), items: [], item_count: 0, total: '0.00', restaurant: null })
    if (url.endsWith('/api/chat/status')) return json({ available: true, reason: null, model: 'm' })
    if (url.endsWith('/api/chat') && method === 'POST') {
      const body = JSON.parse(String(init?.body)) as Record<string, unknown>
      chatBodies.push(body)
      return chat(body)
    }
    if (url.includes('/api/orders')) return json({ orders: [] })
    return json({ detail: 'unmocked ' + url }, 500)
  }))
})
afterEach(() => {
  vi.unstubAllGlobals()
  setAuthToken(null)
})

async function signIn() {
  render(<MemoryRouter initialEntries={['/login']}><App /></MemoryRouter>)
  await userEvent.type(screen.getByLabelText(/email/i), 'asha@example.com')
  await userEvent.type(screen.getByLabelText(/^password/i), 'password123')
  await userEvent.click(screen.getByRole('button', { name: /sign in/i }))
  await screen.findByLabelText('Message Genie')
}
const checkoutButton = () => screen.findByRole('button', { name: /Proceed to checkout/ })
const checkoutRequests = () => chatBodies.filter((b) => b.message === 'Checkout please.')

describe('checkout button', () => {
  it('shows the cart total on the button and starts checkout on the FIRST click with no conversation yet', async () => {
    await signIn()
    const button = await checkoutButton()
    expect(button).toHaveTextContent('Proceed to checkout · ₹343.00')
    await userEvent.click(button)
    expect(await screen.findByRole('button', { name: /Approve and place order/ })).toBeInTheDocument()
    expect(checkoutRequests()).toHaveLength(1)
    expect(chatBodies[0]).toMatchObject({ conversation_id: null, message: 'Checkout please.' })
    expect(chatBodies[0]?.approval).toBeUndefined()
    expect(await screen.findByRole('button', { name: /Proceed to checkout/ })).toBeEnabled() // restored afterwards
  })

  it('uses the open conversation when there is one', async () => {
    let n = 0
    chat = () => (++n === 1 ? sse(frame('conversation_started', { model: 'm' }), frame('assistant_delta', { text: 'hi' }), done()) : preview('t2'))
    await signIn()
    await userEvent.type(screen.getByLabelText('Message Genie'), 'hello{Enter}')
    await screen.findByText('hi')
    await userEvent.click(await checkoutButton())
    await screen.findByRole('button', { name: /Approve and place order/ })
    expect(chatBodies[1]).toMatchObject({ conversation_id: 'c1', message: 'Checkout please.' })
  })

  it('acknowledges the click at once and sends exactly one request even if clicked repeatedly', async () => {
    let release: () => void = () => undefined
    chat = () => new Promise<Response>((res) => { release = () => res(preview()) })
    await signIn()
    const button = await checkoutButton()
    await userEvent.tripleClick(button)
    const busy = await screen.findByRole('button', { name: /Preparing your order preview/ })
    expect(busy).toBeDisabled()
    expect(busy).toHaveAttribute('aria-busy', 'true')
    expect(checkoutRequests()).toHaveLength(1)
    release()
    await screen.findByRole('button', { name: /Approve and place order/ })
    expect(checkoutRequests()).toHaveLength(1)
  })

  it('a click while Genie is still finishing a reply is queued and sent once, automatically, afterwards', async () => {
    let release: () => void = () => undefined
    let n = 0
    chat = () => {
      n += 1
      if (n === 1) return new Promise<Response>((res) => { release = () => res(sse(frame('conversation_started', { model: 'm' }), frame('cart_updated', { cart: cartOf(2), source: 'add_to_cart' }), frame('assistant_delta', { text: 'Added.' }), done())) })
      return preview('t2')
    }
    await signIn()
    await userEvent.type(screen.getByLabelText('Message Genie'), 'add a dosa{Enter}')
    await screen.findByRole('button', { name: /stop waiting/i }) // the first turn is still running
    await userEvent.click(await checkoutButton())
    expect(await screen.findByRole('button', { name: /Preparing your order preview/ })).toBeDisabled()
    expect(chatBodies).toHaveLength(1) // not sent while the other turn runs (the server allows one turn at a time)
    release()
    await screen.findByRole('button', { name: /Approve and place order/ })
    expect(chatBodies.map((b) => b.message)).toEqual(['add a dosa', 'Checkout please.'])
    expect(chatBodies[1]?.conversation_id).toBe('c1')
  })

  it('works from the mobile cart sheet and closes it once the request is sent', async () => {
    await signIn()
    await userEvent.click(screen.getByRole('button', { name: /^Cart/ }))
    await screen.findByRole('dialog', { name: 'Your cart' })
    await userEvent.click((await screen.findAllByRole('button', { name: /Proceed to checkout/ })).at(-1) as HTMLElement) // the one inside the sheet
    await screen.findByRole('button', { name: /Approve and place order/ })
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
    expect(checkoutRequests()).toHaveLength(1)
  })

  it('restores the button and keeps the cart when the request fails, without retrying or creating anything', async () => {
    chat = () => { throw new TypeError('network down') }
    await signIn()
    await userEvent.click(await checkoutButton())
    expect(await screen.findByText(/Could not reach the server/)).toBeInTheDocument()
    expect(await screen.findByRole('button', { name: /Proceed to checkout/ })).toBeEnabled()
    expect(checkoutRequests()).toHaveLength(1) // no automatic retry
    expect(screen.queryByRole('button', { name: /Approve and place order/ })).toBeNull()
    expect(calls.some((c) => /orders\/(place|preview)/.test(c))).toBe(false)
  })

  it('an empty cart has no checkout button and sends nothing', async () => {
    cart = null
    await signIn()
    expect(await screen.findByText('Your cart is empty')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /Proceed to checkout/ })).toBeNull()
    expect(chatBodies).toHaveLength(0)
  })

  it('says why checkout cannot start instead of ignoring the click', async () => {
    cart = { ...cartOf(1), ready_for_checkout: false, issues: [{ code: 'RESTAURANT_CLOSED', message: 'Dosa House is closed right now.', dish_id: null, conflicting_allergens: [], blocking: true }] }
    await signIn()
    await userEvent.click(await checkoutButton())
    expect(await screen.findByText('Dosa House is closed right now.', { selector: 'p[role="status"]' })).toBeInTheDocument()
    expect(chatBodies).toHaveLength(0)
  })

  it('a checkout click only shows a preview: no order exists until the approval button is pressed, and it uses the server approval id', async () => {
    let n = 0
    chat = () => (++n === 1 ? preview('t1', 'ap_9') : sse(frame('order_placed', { order: orderOf('PLACED', 5) }, 't2'), done(null, 'ORDER_PLACED', 't2')))
    await signIn()
    await userEvent.click(await checkoutButton())
    const approve = await screen.findByRole('button', { name: /Approve and place order/ })
    expect(screen.queryByText('Your order has been placed')).toBeNull()
    expect(chatBodies).toHaveLength(1)
    expect(chatBodies[0]?.approval).toBeUndefined()
    await userEvent.click(approve)
    await waitFor(() => expect(chatBodies).toHaveLength(2))
    expect(chatBodies[1]).toMatchObject({ approval: { approval_id: 'ap_9', decision: 'approve' }, message: '' })
  })

  it('a high-value checkout still shows a distinct second card with a new approval id', async () => {
    let n = 0
    chat = () => (++n === 1
      ? preview('t1', 'ap_1', '2454.00')
      : sse(frame('high_value_confirmation_required', { approval_id: 'ap_2', stage: 'challenge', total: '2454.00', threshold: '2000.00', expires_at: '2099-01-01T00:00:00Z', currency: 'INR' }, 't2'),
          done({ approval_id: 'ap_2', stage: 'challenge', total: '2454.00', expires_at: '2099-01-01T00:00:00Z' }, 'AWAITING_HIGH_VALUE_APPROVAL', 't2')))
    cart = cartOf(1, '2454.00')
    await signIn()
    await userEvent.click(await checkoutButton())
    await userEvent.click(await screen.findByRole('button', { name: /Approve and place order/ }))
    expect(await screen.findByText('Second confirmation')).toBeInTheDocument()
    expect(chatBodies[1]).toMatchObject({ approval: { approval_id: 'ap_1', decision: 'approve' } })
    await userEvent.click(screen.getByRole('button', { name: /Yes, place this ₹2,454.00 order/ }))
    await waitFor(() => expect(chatBodies).toHaveLength(3))
    expect(chatBodies[2]).toMatchObject({ approval: { approval_id: 'ap_2', decision: 'approve' } })
  })
})
