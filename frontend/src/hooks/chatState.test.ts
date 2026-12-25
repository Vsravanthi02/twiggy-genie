import { describe, expect, it } from 'vitest'
import { confirmation, ev, orderOf } from '../test/helpers'
import { activeApproval, chatReducer, initialChatState, type ChatState } from './chatState'
import type { ChatEvent } from '../types/events'

const run = (events: ChatEvent[], start: ChatState = initialChatState, version: number | null = 1) =>
  events.reduce((s, e) => chatReducer(s, { type: 'event', event: e, cartVersion: version }), start)

describe('chatReducer', () => {
  it('concatenates deltas into one assistant message and closes it on done', () => {
    const s = run([ev('assistant_delta', { text: 'Hel' }), ev('assistant_delta', { text: 'lo' }), ev('done', { status: 'completed', approval_state: 'SHOPPING', final_text: 'Hello', pending: null })])
    const a = s.items.filter((i) => i.kind === 'assistant')
    expect(a).toHaveLength(1)
    expect(a[0]).toMatchObject({ text: 'Hello', streaming: false })
  })
  it('ignores a replayed event and events from another conversation', () => {
    const e = ev('assistant_delta', { text: 'x' }, { seq: 5 })
    const s = run([e, e, ev('assistant_delta', { text: 'y' }, { conv: 'other', seq: 6 })])
    expect(s.items).toHaveLength(1)
  })
  it('tracks a tool call from start to completion with its real duration and origin', () => {
    const s = run([
      ev('tool_started', { call_id: 'k1', name: 'search_restaurants', arguments: { q: 'biryani' } }),
      ev('tool_completed', { call_id: 'k1', name: 'search_restaurants', ok: true, duration_ms: 42, summary: '3 results' }),
      ev('tool_started', { call_id: 'k2', name: 'set_item_quantity', arguments: {} }),
    ])
    const t = s.items[0]
    expect(t?.kind === 'tools' && t.calls.map((c) => [c.name, c.status, c.durationMs, c.origin])).toEqual([
      ['search_restaurants', 'ok', 42, 'public_mcp'],
      ['set_item_quantity', 'running', undefined, 'internal'],
    ])
  })
  it('marks a refused call as refused, not failed', () => {
    const s = run([ev('tool_error', { name: 'add_to_cart', error: { code: 'ALLERGEN_CONFLICT', message: 'Contains peanut', details: {} }, executed: false })])
    const t = s.items[0]
    expect(t?.kind === 'tools' && t.calls[0]?.status).toBe('refused')
  })
  it('shows an expected protocol step (second confirmation) as waiting, not as a failure', () => {
    const s = run([ev('tool_error', { call_id: 'place-1', name: 'place_order', error: { code: 'HIGH_VALUE_CONFIRMATION_REQUIRED', message: 'needs more', details: {} }, executed: true, expected: true })])
    const t = s.items[0]
    expect(t?.kind === 'tools' && t.calls[0]?.status).toBe('waiting')
  })
  it('creates an approval bound to the server id and shows order success only after order_placed', () => {
    let s = run([ev('confirmation_required', confirmation('ap_a'))])
    expect(activeApproval(s)?.approvalId).toBe('ap_a')
    expect(s.items.some((i) => i.kind === 'order')).toBe(false)
    s = run([ev('order_placed', { order: orderOf() })], s)
    expect(s.items.some((i) => i.kind === 'order')).toBe(true)
    expect(activeApproval(s)).toBeNull()
  })
  it('high-value flow shows a NEW second card with a new approval id and settles the first', () => {
    let s = run([ev('confirmation_required', confirmation('ap_1', '2454.00'))])
    s = chatReducer(s, { type: 'approval_submitting', approvalId: 'ap_1', decision: 'approve' })
    s = run([ev('high_value_confirmation_required', { approval_id: 'ap_2', stage: 'challenge', total: '2454.00', threshold: '2000.00', expires_at: '2099-01-01T00:00:00Z', currency: 'INR' })], s)
    const cards = s.items.filter((i) => i.kind === 'approval')
    expect(cards.map((c) => [c.approvalId, c.stage, c.status])).toEqual([['ap_1', 'initial', 'confirmed'], ['ap_2', 'challenge', 'active']])
    expect(activeApproval(s)?.approvalId).toBe('ap_2')
  })
  it('a new preview replaces the previous approval', () => {
    const s = run([ev('confirmation_required', confirmation('ap_1')), ev('confirmation_required', confirmation('ap_2'))])
    expect(s.items.filter((i) => i.kind === 'approval').map((c) => c.status)).toEqual(['replaced', 'active'])
  })
  it('withdraws an approval when the cart version changes (stale cart)', () => {
    let s = run([ev('confirmation_required', confirmation('ap_1'))], initialChatState, 3)
    s = chatReducer(s, { type: 'cart_version_changed', version: 3 })
    expect(activeApproval(s)).not.toBeNull()
    s = chatReducer(s, { type: 'cart_version_changed', version: 4 })
    expect(activeApproval(s)).toBeNull()
    expect(s.items.find((i) => i.kind === 'approval')).toMatchObject({ status: 'invalidated', reason: 'CART_CHANGED' })
  })
  it('expires an approval only once its server time has passed', () => {
    const s = run([ev('confirmation_required', { ...confirmation('ap_1'), expires_at: '2026-01-01T00:00:10Z' })])
    expect(activeApproval(chatReducer(s, { type: 'expire', now: Date.parse('2026-01-01T00:00:05Z') }))).not.toBeNull()
    expect(activeApproval(chatReducer(s, { type: 'expire', now: Date.parse('2026-01-01T00:00:11Z') }))).toBeNull()
  })
  it('approval_invalidated withdraws the active card', () => {
    const s = run([ev('confirmation_required', confirmation('ap_1')), ev('approval_invalidated', { reason: 'CONFIRMATION_EXPIRED' })])
    expect(s.items.find((i) => i.kind === 'approval')).toMatchObject({ status: 'invalidated', reason: 'CONFIRMATION_EXPIRED' })
  })
  it('a rejected approval ends as declined, never confirmed', () => {
    let s = run([ev('confirmation_required', confirmation('ap_1'))])
    s = chatReducer(s, { type: 'approval_submitting', approvalId: 'ap_1', decision: 'reject' })
    s = run([ev('done', { status: 'completed', approval_state: 'SHOPPING', final_text: null, pending: null })], s)
    expect(s.items.find((i) => i.kind === 'approval')).toMatchObject({ status: 'declined' })
  })
  it('an unknown outcome is never shown as success', () => {
    let s = run([ev('confirmation_required', confirmation('ap_1'))])
    s = chatReducer(s, { type: 'approval_submitting', approvalId: 'ap_1', decision: 'approve' })
    s = chatReducer(s, { type: 'approval_unknown', approvalId: 'ap_1' })
    expect(s.items.some((i) => i.kind === 'order')).toBe(false)
    expect(s.items.find((i) => i.kind === 'approval')).toMatchObject({ status: 'invalidated', reason: 'OUTCOME_UNKNOWN' })
  })
  it('a quota error becomes a visible notice with its code', () => {
    const s = run([ev('error', { error: { code: 'LLM_QUOTA_EXHAUSTED', message: 'limit', details: {} } })])
    expect(s.items[0]).toMatchObject({ kind: 'notice', level: 'error', code: 'LLM_QUOTA_EXHAUSTED' })
  })
  it('discard_turn removes a turn so a replay can rebuild it', () => {
    let s = run([ev('assistant_delta', { text: 'a' }, { turn: 'tx', seq: 1 })])
    s = chatReducer(s, { type: 'discard_turn', turnId: 'tx' })
    expect(s.items).toHaveLength(0)
    s = run([ev('assistant_delta', { text: 'a' }, { turn: 'tx', seq: 1 })], s)
    expect(s.items).toHaveLength(1)
  })
})
