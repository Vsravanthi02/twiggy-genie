import { render, screen } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import { chatReducer, initialChatState, type ChatState, type ToolCall } from '../../hooks/chatState'
import { conversationToItems } from '../../hooks/useChat'
import { ev } from '../../test/helpers'
import type { ConversationView, ResultSnapshot, SearchOutcome } from '../../types/api'
import type { ChatEvent } from '../../types/events'
import { MessageList } from './MessageList'
import { planResults } from './TurnResults'

// The cards fetch current dish status and need the cart: replace them with plain markers, since THIS file is about order, labels and which
// saved snapshot is drawn. The snapshot's first restaurant name is echoed so a test can check WHICH saved result was used.
vi.mock('../restaurants/SnapshotCards', () => ({
  SnapshotSearchResults: ({ snapshot, kind }: { snapshot: ResultSnapshot; kind?: string }) => <div data-testid="cards" data-kind={kind ?? 'exact'}>cards: {snapshot.results?.[0]?.name}</div>,
  SnapshotMenuResults: () => <div data-testid="menu-cards" />,
  SnapshotUnavailable: () => <p data-testid="snapshot-unavailable">original cards not saved</p>,
}))

const snap = (name: string, total = 1): ResultSnapshot => ({ kind: 'search', total, results: [{ restaurant_id: `r-${name}`, name, cuisine: 'Chinese', city: 'Bengaluru', rating: 4.2, is_open: true, eta_minutes: 30, matching_dishes: [] }] } as unknown as ResultSnapshot)

const call = (id: string, outcome?: SearchOutcome, dish = 'egg fried rice', status: ToolCall['status'] = 'ok'): ToolCall => ({
  id, name: 'search_restaurants', args: { dish }, status, origin: outcome?.role === 'alternative' ? 'fallback' : 'public_mcp', outcome,
})
const primaryEmpty: SearchOutcome = { role: 'primary', total: 0, requested: 'Egg fried rice', diagnosis: { cause: 'restriction' } }
const alternative: SearchOutcome = { role: 'alternative', total: 3, requested: 'Egg fried rice', relaxed_to: 'fried rice', label: 'Fried rice without listed egg allergens' }

describe('planResults', () => {
  it('shows the failed exact search AND the alternatives, never the alternatives as exact matches', () => {
    expect(planResults([call('a', primaryEmpty), call('b', alternative, 'fried rice')]).map((b) => b.kind)).toEqual(['none', 'alternative'])
  })
  it('shows exact matches under "matches" and nothing else when there was no fallback', () => {
    expect(planResults([call('a', { role: 'primary', total: 2, requested: 'biryani' })]).map((b) => b.kind)).toEqual(['matches'])
  })
  it('keeps related (user-accepted broadening) apart from the system alternatives', () => {
    expect(planResults([call('a', primaryEmpty), call('b', alternative, 'fried rice'), call('c', { role: 'related', total: 2 }, 'noodles')]).map((b) => b.kind)).toEqual(['none', 'alternative', 'related'])
  })
  it('draws nothing for an empty exact search with no alternative except the no-match note', () => {
    expect(planResults([call('a', primaryEmpty), call('b', { ...alternative, total: 0 }, 'fried rice')]).map((b) => b.kind)).toEqual(['none'])
  })
  it('falls back to the last search, unlabelled, for a chat saved before this metadata existed', () => {
    expect(planResults([call('a'), call('b', undefined, 'dessert')]).map((b) => b.kind)).toEqual(['legacy'])
    expect((planResults([call('a'), call('b', undefined, 'dessert')])[0] as { call: ToolCall }).call.id).toBe('b')
  })
  it('ignores failed searches', () => {
    expect(planResults([call('a', undefined, 'x', 'error')])).toEqual([])
  })
})

const run = (events: ChatEvent[], start: ChatState = initialChatState) => events.reduce((s, e) => chatReducer(s, { type: 'event', event: e, cartVersion: 1 }), start)

function liveTurn(finish = true): ChatState {
  const events: ChatEvent[] = [
    ev('tool_started', { call_id: 'k1', name: 'search_restaurants', arguments: { dish: 'Egg fried rice' } }),
    ev('tool_completed', { call_id: 'k1', name: 'search_restaurants', ok: true, duration_ms: 5, summary: '0 matching restaurants', outcome: primaryEmpty }),
    ev('tool_started', { call_id: 'k2', name: 'search_restaurants', arguments: { dish: 'fried rice' }, initiated_by: 'fallback' }),
    ev('tool_completed', { call_id: 'k2', name: 'search_restaurants', ok: true, duration_ms: 6, summary: '3 matching restaurants', outcome: alternative, snapshot: snap('Wok Express', 3) }),
    ev('assistant_delta', { text: 'I won’t recommend Egg fried rice: it lists egg.' }),
  ]
  if (finish) events.push(ev('done', { status: 'completed', approval_state: 'SHOPPING', final_text: 'x', pending: null }))
  return run(events)
}

const renderList = (state: ChatState) => render(<MessageList state={state} onDecide={() => {}} busy={false} />)
const positionOf = (el: HTMLElement) => Array.from(document.body.querySelectorAll('*')).indexOf(el)

describe('MessageList presentation order', () => {
  it('shows the trace, then the explanation, then the labelled alternatives (never the cards first)', () => {
    renderList(liveTurn())
    const trace = screen.getByLabelText('What Genie did')
    const explanation = screen.getByText(/I won’t recommend Egg fried rice/)
    const note = screen.getByText('No exact matches found')
    const heading = screen.getByRole('heading', { name: /Alternative recommendations — Fried rice without listed egg allergens/ })
    const cards = screen.getByTestId('cards')
    expect(positionOf(trace)).toBeLessThan(positionOf(explanation))
    expect(positionOf(explanation)).toBeLessThan(positionOf(note))
    expect(positionOf(note)).toBeLessThan(positionOf(heading))
    expect(positionOf(heading)).toBeLessThan(positionOf(cards))
    expect(cards).toHaveAttribute('data-kind', 'alternative')
    expect(screen.getByText(/Not exact matches for “Egg fried rice”/)).toBeInTheDocument()
    expect(screen.queryByRole('heading', { name: 'Matching dishes' })).toBeNull()
  })
  it('keeps the live tool trace visible, including the related search the system ran', () => {
    renderList(liveTurn())
    expect(screen.getByText('Looked for related dishes')).toBeInTheDocument()
  })
  it('draws no result cards while the reply is still streaming, and none for a turn that did not complete', () => {
    renderList(liveTurn(false))
    expect(screen.queryByTestId('cards')).toBeNull()
    const failed = run([
      ev('tool_started', { call_id: 'k1', name: 'search_restaurants', arguments: { dish: 'x' } }),
      ev('tool_completed', { call_id: 'k1', name: 'search_restaurants', ok: true, duration_ms: 5, summary: '', outcome: { role: 'primary', total: 2 }, snapshot: snap('X', 2) }),
      ev('assistant_delta', { text: '[That request could not be completed: INTERNAL_ERROR]' }),
      ev('done', { status: 'failed', approval_state: 'SHOPPING', final_text: null, pending: null }),
    ])
    renderList(failed)
    expect(screen.queryByTestId('cards')).toBeNull()
  })
  it('labels exact matches as matching dishes, not as alternatives', () => {
    const s = run([
      ev('tool_started', { call_id: 'k1', name: 'search_restaurants', arguments: { dish: 'biryani' } }),
      ev('tool_completed', { call_id: 'k1', name: 'search_restaurants', ok: true, duration_ms: 5, summary: '', outcome: { role: 'primary', total: 2, requested: 'biryani' }, snapshot: snap('Biryani House', 2) }),
      ev('assistant_delta', { text: 'Here you go.' }),
      ev('done', { status: 'completed', approval_state: 'SHOPPING', final_text: 'x', pending: null }),
    ])
    renderList(s)
    expect(screen.getByRole('heading', { name: 'Matching dishes' })).toBeInTheDocument()
    expect(screen.queryByText(/Alternative recommendations/)).toBeNull()
    expect(screen.getByTestId('cards')).toHaveAttribute('data-kind', 'exact')
  })
})

describe('a restored conversation keeps the same presentation', () => {
  const view = (withOutcome: boolean): ConversationView => ({
    conversation_id: 'c1', title: 't', updated_at: null, approval_state: 'SHOPPING', pending: null, explicit_budget_inr: null, session_allergens: [], restore_notice: null,
    messages: [
      { role: 'user', text: 'I need Egg fried rice under 500', turn_id: 't1', ts: '', kind: 'message', status: 'done', tools: null },
      {
        role: 'assistant', text: 'I won’t recommend Egg fried rice: it lists egg.', turn_id: 't1', ts: '', kind: 'message', status: 'done',
        tools: [
          { name: 'search_restaurants', status: 'ok', arguments: { dish: 'Egg fried rice' }, duration_ms: 5, summary: null, error_code: null, message: null, initiated_by: null, outcome: withOutcome ? primaryEmpty : null, snapshot: withOutcome ? { kind: 'search', total: 0, results: [] } as ResultSnapshot : null },
          { name: 'search_restaurants', status: 'ok', arguments: { dish: 'fried rice' }, duration_ms: 6, summary: null, error_code: null, message: null, initiated_by: 'fallback', outcome: withOutcome ? alternative : null, snapshot: withOutcome ? snap('Wok Express', 3) : null },
        ],
      },
    ],
  })
  it('after a refresh: explanation first, labelled alternatives after', () => {
    renderList({ ...initialChatState, conversationId: 'c1', items: conversationToItems(view(true)) })
    expect(positionOf(screen.getByText(/I won’t recommend/))).toBeLessThan(positionOf(screen.getByRole('heading', { name: /Alternative recommendations/ })))
    expect(screen.getByTestId('cards')).toHaveAttribute('data-kind', 'alternative')
    expect(screen.getByTestId('cards')).toHaveTextContent('cards: Wok Express')
  })
  it('an older saved chat without snapshots stays readable: text first, then a short notice, never cards rebuilt from today\'s data', () => {
    renderList({ ...initialChatState, conversationId: 'c1', items: conversationToItems(view(false)) })
    expect(positionOf(screen.getByText(/I won’t recommend/))).toBeLessThan(positionOf(screen.getByTestId('snapshot-unavailable')))
    expect(screen.queryByText(/Alternative recommendations/)).toBeNull()
    expect(screen.queryByTestId('cards')).toBeNull()
    expect(screen.getAllByTestId('snapshot-unavailable')).toHaveLength(1)
  })
  it('a live turn draws the snapshot it received, not a re-fetch', () => {
    renderList(liveTurn())
    expect(screen.getByTestId('cards')).toHaveTextContent('cards: Wok Express')
  })
  it('an interrupted saved turn shows no cards', () => {
    const v = view(true)
    v.messages[1]!.status = 'failed'
    renderList({ ...initialChatState, conversationId: 'c1', items: conversationToItems(v) })
    expect(screen.queryByTestId('cards')).toBeNull()
  })
})
