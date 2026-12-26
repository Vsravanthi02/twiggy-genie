/** Saved conversation history: the server is the source of truth for the sidebar and for restoring a chat. */
import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { App } from './App'
import { setAuthToken } from './api/client'
import { bytes, cartOf, confirmation, streamOf } from './test/helpers'
import type { ConversationView, UserProfile } from './types/api'

const users: Record<string, UserProfile> = {
  'asha@example.com': { id: 1, email: 'asha@example.com', city: 'Bengaluru', delivery_address: '1 MG Road', diet: 'veg', allergens: [], default_budget: null, lat: null, lng: null },
  'ravi@example.com': { id: 2, email: 'ravi@example.com', city: 'Pune', delivery_address: '2 FC Road', diet: 'nonveg', allergens: [], default_budget: null, lat: null, lng: null },
}
const json = (b: unknown, status = 200) => new Response(JSON.stringify(b), { status, headers: { 'Content-Type': 'application/json' } })
const summary = (id: string, title: string, minutesAgo = 5) => ({ conversation_id: id, title, created_at: new Date(Date.now() - 3600_000).toISOString(), updated_at: new Date(Date.now() - minutesAgo * 60_000).toISOString(), message_count: 2 })
const view = (id: string, over: Partial<ConversationView> = {}): ConversationView => ({
  conversation_id: id, title: 'Dosa chat', updated_at: null, approval_state: 'SHOPPING', pending: null, explicit_budget_inr: null, session_allergens: [], restore_notice: null,
  messages: [
    { role: 'user', text: 'show me a dosa', turn_id: 't1', ts: '2026-01-01T00:00:00Z', kind: 'message', status: 'done', tools: null },
    { role: 'assistant', text: 'Here are some dosas from Chaat Hub 1.', turn_id: 't1', ts: '2026-01-01T00:00:01Z', kind: 'message', status: 'done',
      tools: [{ name: 'search_restaurants', status: 'ok', arguments: { dish: 'dosa' }, duration_ms: 41, summary: '2 matching restaurants', error_code: null, message: null, initiated_by: null }] },
  ], ...over,
})

interface Server {
  lists: Record<string, ReturnType<typeof summary>[]>  // per user email
  views: Record<string, ConversationView>
  listStatus: number
  openStatus: number
  deleteStatus: number
  deleted: string[]
  chatBodies: Record<string, unknown>[]
  token: string
}
let server: Server

function install() {
  vi.stubGlobal('fetch', vi.fn(async (input: string, init?: RequestInit) => {
    const url = String(input)
    const method = init?.method ?? 'GET'
    const auth = (init?.headers as Record<string, string> | undefined)?.Authorization ?? ''
    const email = auth.replace('Bearer tok-', '')
    if (url.endsWith('/api/auth/login')) {
      const body = JSON.parse(String(init?.body)) as { email: string }
      server.token = body.email
      return json({ access_token: `tok-${body.email}`, token_type: 'bearer', user: users[body.email] })
    }
    if (url.endsWith('/api/auth/me')) return json(users[email])
    if (url.endsWith('/api/cart')) return json({ ...cartOf(1), items: [], item_count: 0, total: '0.00', restaurant: null })
    if (url.endsWith('/api/chat/status')) return json({ available: true, reason: null, model: 'm' })
    if (url.includes('/api/chat/conversations?') || url.endsWith('/api/chat/conversations')) {
      if (server.listStatus !== 200) return server.listStatus === 0 ? Promise.reject(new TypeError('offline')) : json({ detail: 'boom' }, server.listStatus)
      return json({ conversations: server.lists[email] ?? [], total: (server.lists[email] ?? []).length, limit: 50, offset: 0 })
    }
    const m = /\/api\/chat\/conversations\/([^/?]+)$/.exec(url)
    if (m) {
      const id = decodeURIComponent(m[1] ?? '')
      if (method === 'DELETE') {
        if (server.deleteStatus !== 204) return json({ detail: 'boom' }, server.deleteStatus)
        server.deleted.push(id)
        server.lists[email] = (server.lists[email] ?? []).filter((c) => c.conversation_id !== id)
        return new Response(null, { status: 204 })
      }
      if (server.openStatus === 0) return Promise.reject(new TypeError('offline'))
      if (server.openStatus !== 200) return json(server.openStatus === 404 ? { detail: { code: 'CONVERSATION_NOT_FOUND', message: 'gone', details: {} } } : { detail: 'boom' }, server.openStatus)
      const v = server.views[id]
      return v ? json(v) : json({ detail: { code: 'CONVERSATION_NOT_FOUND', message: 'gone', details: {} } }, 404)
    }
    if (url.endsWith('/api/chat') && method === 'POST') {
      server.chatBodies.push(JSON.parse(String(init?.body)) as Record<string, unknown>)
      const ev = (type: string, data: object) => `id: 1\nevent: ${type}\ndata: ${JSON.stringify({ type, conversation_id: 'c_saved', turn_id: 't9', seq: Math.floor(Math.random() * 1e6), ts: 'x', data })}\n\n`
      return new Response(streamOf([bytes(ev('assistant_delta', { text: 'Continuing.' }) + ev('done', { status: 'completed', approval_state: 'SHOPPING', final_text: 'Continuing.', pending: null }))]), { status: 200, headers: { 'Content-Type': 'text/event-stream' } })
    }
    if (url.includes('/api/orders')) return json({ orders: [] })
    return json({ detail: 'unmocked ' + url }, 500)
  }))
}

async function signIn(email = 'asha@example.com') {
  render(<MemoryRouter initialEntries={['/login']}><App /></MemoryRouter>)
  await userEvent.type(screen.getByLabelText(/email/i), email)
  await userEvent.type(screen.getByLabelText(/^password/i), 'password123')
  await userEvent.click(screen.getByRole('button', { name: /sign in/i }))
  await screen.findByLabelText('Message Genie')
}

beforeEach(() => {
  server = { lists: { 'asha@example.com': [summary('c_saved', 'Dosa chat'), summary('c_other', 'Biryani hunt', 60 * 30)], 'ravi@example.com': [summary('c_ravi', "Ravi's private chat")] },
    views: { c_saved: view('c_saved'), c_other: view('c_other', { title: 'Biryani hunt' }) }, listStatus: 200, openStatus: 200, deleteStatus: 204, deleted: [], chatBodies: [], token: '' }
  install()
})
afterEach(() => {
  vi.unstubAllGlobals()
  setAuthToken(null)
})

describe('saved conversation history', () => {
  it('loads the saved conversations from the server after sign-in, newest first, with no "server memory" warning', async () => {
    await signIn()
    const saved = within(await screen.findByRole('list', { name: 'Saved chats' }))
    expect(saved.getAllByRole('listitem').map((li) => li.textContent)).toEqual([expect.stringContaining('Dosa chat'), expect.stringContaining('Biryani hunt')])
    expect(document.body.textContent).not.toMatch(/server memory|disappear if the server restarts/i)
    expect(document.body.textContent).toMatch(/saved to your account/i)
    expect(document.body.textContent).toMatch(/oldest chats are deleted automatically/i) // the retention limit is disclosed
  })

  it('opens a saved chat with its messages and its tool trace, and the chat can be continued in the same conversation', async () => {
    await signIn()
    await userEvent.click(await screen.findByRole('button', { name: /^Dosa chat/ }))
    expect(await screen.findByText('show me a dosa')).toBeInTheDocument()
    expect(screen.getByText('Here are some dosas from Chaat Hub 1.')).toBeInTheDocument()
    expect(screen.getByText('Searched restaurants')).toBeInTheDocument() // the restored tool trace
    await userEvent.type(screen.getByLabelText('Message Genie'), 'and one more{Enter}')
    await screen.findByText('Continuing.')
    expect(server.chatBodies[0]).toMatchObject({ conversation_id: 'c_saved', message: 'and one more' })
  })

  it('never rebuilds an approval button from history: an old preview is only text, and the server\'s notice is shown', async () => {
    server.views.c_saved = view('c_saved', {
      approval_state: 'APPROVAL_INVALIDATED', restore_notice: 'This chat was reopened after a restart, so the order preview that was open in it is no longer valid and nothing was placed.',
      messages: [
        { role: 'user', text: 'checkout', turn_id: 't2', ts: 'x', kind: 'message', status: 'done', tools: null },
        { role: 'assistant', text: 'Here is your order preview. Reply "yes" to place this order.', turn_id: 't2', ts: 'x', kind: 'message', status: 'done', tools: null },
      ] })
    await signIn()
    await userEvent.click(await screen.findByRole('button', { name: /^Dosa chat/ }))
    expect(await screen.findByText(/Reply "yes" to place this order/)).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /Approve and place order|Yes, place/ })).toBeNull()
    expect(screen.getByText(/no longer valid and nothing was placed/)).toBeInTheDocument()
  })

  it('shows an interrupted turn honestly instead of pretending it completed', async () => {
    server.views.c_saved = view('c_saved', { messages: [{ role: 'user', text: 'add a dosa', turn_id: 't3', ts: 'x', kind: 'message', status: 'interrupted', tools: null }] })
    await signIn()
    await userEvent.click(await screen.findByRole('button', { name: /^Dosa chat/ }))
    expect(await screen.findByText(/interrupted when the server restarted, and it was not repeated/)).toBeInTheDocument()
  })

  it('keeps every saved conversation when the list cannot be refreshed or a chat cannot be opened (network, 500)', async () => {
    await signIn()
    await screen.findByRole('button', { name: /^Dosa chat/ })
    server.openStatus = 0 // offline
    await userEvent.click(screen.getByRole('button', { name: /^Dosa chat/ }))
    expect(await screen.findByText(/Could not reach the server, so this chat could not be opened/)).toBeInTheDocument()
    server.openStatus = 500
    await userEvent.click(screen.getByRole('button', { name: /^Dosa chat/ }))
    expect(await screen.findByText(/The server had a problem opening that chat/)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /^Dosa chat/ })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /^Biryani hunt/ })).toBeInTheDocument()
  })

  it('a failed list load offers a retry and a later success shows the chats', async () => {
    server.listStatus = 500
    await signIn()
    expect(await screen.findByText(/The server had a problem loading your chats/)).toBeInTheDocument()
    server.listStatus = 200
    await userEvent.click(screen.getByRole('button', { name: 'Retry' }))
    expect(await screen.findByRole('button', { name: /^Dosa chat/ })).toBeInTheDocument()
  })

  it('removes an entry only when the server says it genuinely does not exist (404)', async () => {
    await signIn()
    server.openStatus = 404
    server.lists['asha@example.com'] = server.lists['asha@example.com']!.filter((c) => c.conversation_id !== 'c_other') // the server really has no such chat
    await userEvent.click(await screen.findByRole('button', { name: /^Biryani hunt/ }))
    expect(await screen.findByText(/no longer exists/)).toBeInTheDocument()
    await waitFor(() => expect(screen.queryByRole('button', { name: /^Biryani hunt/ })).toBeNull())
  })

  it('deletes through the backend and updates the sidebar; a failed delete removes nothing', async () => {
    await signIn()
    server.deleteStatus = 500
    await userEvent.click(await screen.findByRole('button', { name: 'Delete conversation Dosa chat' }))
    expect(await screen.findByText(/could not be deleted right now/)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /^Dosa chat/ })).toBeInTheDocument()
    server.deleteStatus = 204
    await userEvent.click(screen.getByRole('button', { name: 'Delete conversation Dosa chat' }))
    await waitFor(() => expect(screen.queryByRole('button', { name: /^Dosa chat/ })).toBeNull())
    expect(server.deleted).toEqual(['c_saved'])
  })

  it('shows old browser-only titles as "messages unavailable" and lets the user dismiss them, without inventing messages', async () => {
    localStorage.setItem('tg.conversations.1', JSON.stringify([{ id: 'lost_one', title: 'Lost chat from before', updatedAt: 1 }, { id: 'c_saved', title: 'Dosa chat', updatedAt: 2 }]))
    await signIn()
    const section = await screen.findByRole('region', { name: 'Chats whose messages are unavailable' })
    expect(within(section).getByText('Lost chat from before')).toBeInTheDocument()
    expect(within(section).queryByText('Dosa chat')).toBeNull() // the server has that one: it is a real saved chat, not a stale entry
    expect(section).toHaveTextContent(/cannot be recovered/)
    await userEvent.click(within(section).getByRole('button', { name: /Dismiss unavailable chat Lost chat/ }))
    await waitFor(() => expect(screen.queryByRole('region', { name: 'Chats whose messages are unavailable' })).toBeNull())
    expect(localStorage.getItem('tg.conversations.1')).toContain('c_saved')
  })

  it('logging out and signing in as someone else never shows the previous user\'s chats', async () => {
    await signIn('asha@example.com')
    await screen.findByRole('button', { name: /^Dosa chat/ })
    await userEvent.click(screen.getByRole('button', { name: /log out/i }))
    await screen.findByRole('button', { name: /sign in/i })
    await userEvent.type(screen.getByLabelText(/email/i), 'ravi@example.com')
    await userEvent.type(screen.getByLabelText(/^password/i), 'password123')
    await userEvent.click(screen.getByRole('button', { name: /sign in/i }))
    expect(await screen.findByRole('button', { name: /^Ravi's private chat/ })).toBeInTheDocument()
    expect(screen.queryByText('Dosa chat')).toBeNull()
    expect(screen.queryByText('Biryani hunt')).toBeNull()
  })

  it('a refresh keeps the history: the list is simply loaded again from the server', async () => {
    await signIn()
    await screen.findByRole('button', { name: /^Dosa chat/ })
    await userEvent.click(screen.getByRole('button', { name: /log out/i })) // the same load path runs on any new session or reload
    expect(sessionStorage.getItem('tg.session')).toBeNull()
    await userEvent.type(screen.getByLabelText(/email/i), 'asha@example.com')
    await userEvent.type(screen.getByLabelText(/^password/i), 'password123')
    await userEvent.click(screen.getByRole('button', { name: /sign in/i }))
    expect(await screen.findByRole('button', { name: /^Dosa chat/ })).toBeInTheDocument()
    void confirmation
  })
})
