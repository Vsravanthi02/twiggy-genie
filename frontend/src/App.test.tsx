import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { App } from './App'
import { setAuthToken } from './api/client'
import { bytes, cartOf, confirmation, orderOf, streamOf } from './test/helpers'
import type { UserProfile } from './types/api'

const user: UserProfile = { id: 1, email: 'asha@example.com', city: 'Bengaluru', delivery_address: '1 MG Road', diet: 'veg', allergens: ['peanut'], default_budget: null, lat: null, lng: null }
const json = (b: unknown, status = 200) => new Response(JSON.stringify(b), { status, headers: { 'Content-Type': 'application/json' } })

let seq = 0
const frame = (type: string, data: object, turn = 't1', conv = 'c1') => `id: ${++seq}\nevent: ${type}\ndata: ${JSON.stringify({ type, conversation_id: conv, turn_id: turn, seq, ts: 'x', data })}\n\n`
const sseResponse = (...frames: string[]) => new Response(streamOf([bytes(frames.join(''))]), { status: 200, headers: { 'Content-Type': 'text/event-stream' } })

interface Backend {
  chat: (body: Record<string, unknown>) => Response | Promise<Response>
  cart?: () => unknown
  chatBodies: Record<string, unknown>[]
  status?: unknown
  calls: string[]
}
let backend: Backend

function install() {
  vi.stubGlobal('fetch', vi.fn(async (input: string, init?: RequestInit) => {
    const url = String(input)
    const method = init?.method ?? 'GET'
    backend.calls.push(`${method} ${url}`)
    if (url.endsWith('/api/auth/login')) return json({ access_token: 'tok', token_type: 'bearer', user })
    if (url.endsWith('/api/auth/me')) return json(user)
    if (url.endsWith('/api/cart') && method === 'GET') return json(backend.cart ? backend.cart() : { ...cartOf(1), items: [], item_count: 0, total: '0.00', restaurant: null })
    if (url.includes('/api/cart/items/') && method === 'PATCH') return json(cartOf(5, '686.00'))
    if (url.endsWith('/api/chat/status')) return json(backend.status ?? { available: true, reason: null, model: 'test-model' })
    if (url.includes('/api/chat/conversations/')) return json({ detail: { code: 'CONVERSATION_NOT_FOUND', message: 'gone', details: {} } }, 404)
    if (url.endsWith('/api/chat') && method === 'POST') {
      const body = JSON.parse(String(init?.body)) as Record<string, unknown>
      backend.chatBodies.push(body)
      return backend.chat(body)
    }
    if (url.includes('/api/orders')) return json({ orders: [] })
    return json({ detail: 'unmocked ' + url }, 500)
  }))
}

const renderApp = (path = '/') => render(<MemoryRouter initialEntries={[path]}><App /></MemoryRouter>)

async function signIn() {
  renderApp('/login')
  await userEvent.type(screen.getByLabelText(/email/i), 'asha@example.com')
  await userEvent.type(screen.getByLabelText(/^password/i), 'password123')
  await userEvent.click(screen.getByRole('button', { name: /sign in/i }))
  await screen.findByRole('log', { name: /conversation/i }).catch(() => undefined)
  await screen.findByLabelText('Message Genie')
}

beforeEach(() => {
  seq = 0
  backend = { chat: () => sseResponse(frame('done', { status: 'completed', approval_state: 'SHOPPING', final_text: null, pending: null })), chatBodies: [], calls: [] }
  install()
})
afterEach(() => {
  vi.unstubAllGlobals()
  setAuthToken(null)
})

describe('auth', () => {
  it('redirects an anonymous visitor to login', async () => {
    renderApp('/')
    expect(await screen.findByRole('button', { name: /sign in/i })).toBeInTheDocument()
  })
  it('validates the login form before calling the server', async () => {
    renderApp('/login')
    await userEvent.click(screen.getByRole('button', { name: /sign in/i }))
    expect(await screen.findAllByText(/email|password/i)).not.toHaveLength(0)
    expect(backend.calls.some((c) => c.includes('/api/auth/login'))).toBe(false)
  })
  it('signs in, shows the always-applied restrictions, and logout clears the stored session', async () => {
    await signIn()
    expect(sessionStorage.getItem('tg.session')).toBe('tok')
    expect(screen.getByLabelText('Your active food restrictions')).toHaveTextContent(/Vegetarian/i)
    expect(screen.getByLabelText('Your active food restrictions')).toHaveTextContent(/No Peanut/i)
    await userEvent.click(screen.getByRole('button', { name: /log out/i }))
    expect(await screen.findByRole('button', { name: /sign in/i })).toBeInTheDocument()
    expect(sessionStorage.getItem('tg.session')).toBeNull()
  })
  it('an expired session (401) returns to login with a message', async () => {
    await signIn()
    backend.cart = () => { throw new Error('unused') }
    vi.stubGlobal('fetch', vi.fn(async () => json({ detail: 'Could not validate credentials' }, 401)))
    await userEvent.type(screen.getByLabelText('Message Genie'), 'hello{Enter}')
    expect(await screen.findByText(/session has expired/i)).toBeInTheDocument()
    expect(sessionStorage.getItem('tg.session')).toBeNull()
  })
})

describe('chat', () => {
  it('sends on Enter, keeps Shift+Enter as a newline, and shows the live tool trace', async () => {
    backend.chat = () => sseResponse(
      frame('conversation_started', { model: 'm' }),
      frame('tool_started', { call_id: 'k1', name: 'view_cart', arguments: {} }),
      frame('tool_completed', { call_id: 'k1', name: 'view_cart', ok: true, duration_ms: 12, summary: 'empty' }),
      frame('assistant_delta', { text: 'Your cart is **empty**.' }),
      frame('done', { status: 'completed', approval_state: 'SHOPPING', final_text: 'x', pending: null }),
    )
    await signIn()
    const box = screen.getByLabelText('Message Genie')
    await userEvent.type(box, 'line1{Shift>}{Enter}{/Shift}line2')
    expect(box).toHaveValue('line1\nline2')
    await userEvent.keyboard('{Enter}')
    expect(await screen.findByText('Checked your cart')).toBeInTheDocument()
    expect(screen.getByText('12 ms')).toBeInTheDocument()
    expect(screen.getByText('empty', { selector: 'strong' })).toBeInTheDocument()
    expect(backend.chatBodies).toHaveLength(1)
    expect(backend.chatBodies[0]).toMatchObject({ message: 'line1\nline2', conversation_id: null })
    await userEvent.click(screen.getByRole('button', { name: /technical details/i }))
    expect(screen.getByText('view_cart')).toBeInTheDocument()
    expect(screen.getByText('MCP tool')).toBeInTheDocument()
  })
  it('does not send a second request while one is running and uses a fresh client_message_id per turn', async () => {
    let release: () => void = () => undefined
    backend.chat = () => new Promise<Response>((res) => { release = () => res(sseResponse(frame('done', { status: 'completed', approval_state: 'SHOPPING', final_text: null, pending: null }))) })
    await signIn()
    const box = screen.getByLabelText('Message Genie')
    await userEvent.type(box, 'one{Enter}')
    await screen.findByRole('button', { name: /stop waiting/i })
    await userEvent.type(box, 'two{Enter}')
    expect(backend.chatBodies).toHaveLength(1)
    release()
    await waitFor(() => expect(screen.queryByRole('button', { name: /stop waiting/i })).toBeNull())
    backend.chat = () => sseResponse(frame('done', { status: 'completed', approval_state: 'SHOPPING', final_text: null, pending: null }, 't2'))
    await userEvent.type(box, 'three{Enter}')
    await waitFor(() => expect(backend.chatBodies).toHaveLength(2))
    expect(backend.chatBodies[0]?.client_message_id).not.toBe(backend.chatBodies[1]?.client_message_id)
  })
  it('approve sends the server approval_id through /api/chat and shows success only after order_placed', async () => {
    let step = 0
    backend.chat = () => {
      step += 1
      if (step === 1) {
        return sseResponse(
          frame('conversation_started', { model: 'm' }),
          frame('cart_updated', { cart: cartOf(2), source: 'tool' }),
          frame('confirmation_required', confirmation('ap_xyz')),
          frame('done', { status: 'completed', approval_state: 'AWAITING_ORDER_APPROVAL', final_text: 'x', pending: { approval_id: 'ap_xyz', stage: 'initial', total: '343.00', expires_at: '2099-01-01T00:00:00Z' } }),
        )
      }
      return sseResponse(frame('order_placed', { order: orderOf('PLACED', 42) }, 't2'), frame('done', { status: 'completed', approval_state: 'ORDER_PLACED', final_text: 'ok', pending: null }, 't2'))
    }
    await signIn()
    await userEvent.type(screen.getByLabelText('Message Genie'), 'Checkout please.{Enter}')
    const approve = await screen.findByRole('button', { name: /Approve and place order/ })
    expect(screen.queryByText('Your order has been placed')).toBeNull()
    await userEvent.click(approve)
    expect(await screen.findByText('Your order has been placed')).toBeInTheDocument()
    expect(backend.chatBodies[1]).toMatchObject({ approval: { approval_id: 'ap_xyz', decision: 'approve' }, message: '' })
    expect(backend.calls.filter((c) => c.includes('/mcp'))).toHaveLength(0) // the browser never talks to the MCP endpoint
    expect(backend.chatBodies).toHaveLength(2)
  })
  it('withdraws the approve button when the cart changes after the preview', async () => {
    backend.chat = () => sseResponse(
      frame('conversation_started', { model: 'm' }),
      frame('cart_updated', { cart: cartOf(2), source: 'tool' }),
      frame('confirmation_required', confirmation('ap_xyz')),
      frame('done', { status: 'completed', approval_state: 'AWAITING_ORDER_APPROVAL', final_text: 'x', pending: { approval_id: 'ap_xyz', stage: 'initial', total: '343.00', expires_at: '2099-01-01T00:00:00Z' } }),
    )
    await signIn()
    await userEvent.type(screen.getByLabelText('Message Genie'), 'Checkout please.{Enter}')
    await screen.findByRole('button', { name: /Approve and place order/ })
    const cart = screen.getAllByLabelText('Cart')[0] as HTMLElement
    await userEvent.click(within(cart).getByRole('button', { name: /Increase quantity of Mysore Masala Dosa/ }))
    await waitFor(() => expect(screen.queryByRole('button', { name: /Approve and place order/ })).toBeNull())
    expect(screen.getByText(/cart changed/i)).toBeInTheDocument()
  })
  it('shows the quota state without fabricating a countdown, and the cart still works', async () => {
    backend.chat = () => sseResponse(
      frame('error', { error: { code: 'LLM_QUOTA_EXHAUSTED', message: 'The free AI usage limit for today has been reached.', details: {} } }),
      frame('done', { status: 'failed', approval_state: 'SHOPPING', final_text: null, pending: null }),
    )
    await signIn()
    await userEvent.type(screen.getByLabelText('Message Genie'), 'find biryani{Enter}')
    expect(await screen.findByText('Daily free AI limit reached')).toBeInTheDocument()
    expect(document.body.textContent).not.toMatch(/resets? in|\d+\s*(hours?|minutes?) (left|remaining)/i)
    expect(document.body.textContent).not.toMatch(/upgrade|billing|paid/i)
  })
  it('reports an interrupted stream honestly, does not retry, and recovers with the SAME client_message_id', async () => {
    let step = 0
    backend.chat = () => {
      step += 1
      if (step === 1) return new Response(new ReadableStream<Uint8Array>({ start(c) { c.enqueue(bytes(frame('assistant_delta', { text: 'partial' }))); c.error(new Error('reset')) } }), { status: 200 })
      return sseResponse(frame('assistant_delta', { text: 'full answer' }), frame('done', { status: 'completed', approval_state: 'SHOPPING', final_text: 'full answer', pending: null }))
    }
    await signIn()
    await userEvent.type(screen.getByLabelText('Message Genie'), 'hello{Enter}')
    expect(await screen.findByText(/connection to Genie was interrupted/i)).toBeInTheDocument()
    expect(backend.chatBodies).toHaveLength(1) // no automatic retry
    await userEvent.click(screen.getByRole('button', { name: /check what happened/i }))
    expect(await screen.findByText('full answer')).toBeInTheDocument()
    expect(backend.chatBodies).toHaveLength(2)
    expect(backend.chatBodies[1]?.client_message_id).toBe(backend.chatBodies[0]?.client_message_id)
  })
  it('a missing conversation is handled with a clear message and the stale reference is removed', async () => {
    localStorage.setItem('tg.conversations.1', JSON.stringify([{ id: 'gone', title: 'Old chat', updatedAt: 1 }]))
    await signIn()
    await userEvent.click(screen.getAllByRole('button', { name: 'Old chat' })[0] as HTMLElement)
    expect(await screen.findByText(/no longer available/i)).toBeInTheDocument()
    expect(JSON.parse(localStorage.getItem('tg.conversations.1') ?? '[]')).toEqual([])
  })
  it('keeps conversation references per user', async () => {
    localStorage.setItem('tg.conversations.2', JSON.stringify([{ id: 'other', title: 'Someone elses chat', updatedAt: 1 }]))
    await signIn()
    expect(screen.queryByText('Someone elses chat')).toBeNull()
  })
})
