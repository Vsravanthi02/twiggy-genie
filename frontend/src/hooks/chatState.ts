/**
 * Pure state machine for one Genie conversation, driven by the backend's real SSE events (types/events.ts).
 *
 * Rules worth knowing:
 *  - An event for another conversation, or one already applied (same turn_id + seq), is ignored: replays and stale streams are harmless.
 *  - Order success exists in the UI only after an `order_placed` event. Nothing here ever invents a placement.
 *  - At most one approval card is active. A newer one replaces older ones; any cart change or `approval_invalidated` withdraws it.
 */
import type { OrderView, ResultSnapshot, SearchOutcome } from '../types/api'
import type { ChatEvent, ConfirmationEventData, HighValueEventData, UsageData } from '../types/events'

export const PUBLIC_TOOLS = ['search_restaurants', 'get_menu', 'add_to_cart', 'view_cart', 'preview_order', 'place_order', 'track_order', 'cancel_order'] as const
export type ToolOrigin = 'public_mcp' | 'internal' | 'checkout' | 'fallback'

export function toolOrigin(name: string, initiatedBy?: string): ToolOrigin {
  if (name === 'place_order' && initiatedBy === 'user_approval') return 'checkout'
  if (initiatedBy === 'fallback') return 'fallback'
  return (PUBLIC_TOOLS as readonly string[]).includes(name) ? 'public_mcp' : 'internal'
}

export interface ToolCall {
  id: string
  name: string
  args: Record<string, unknown>
  status: 'running' | 'ok' | 'error' | 'refused' | 'waiting'
  origin: ToolOrigin
  durationMs?: number
  summary?: string
  error?: { code: string; message: string }
  uncertain?: boolean
  /** What kind of search result this was (exact request, same-family alternative, related broadening, or nothing). Absent for older chats. */
  outcome?: SearchOutcome
  /** The result cards exactly as shown when this call ran (saved with the chat). Absent for older chats. */
  snapshot?: ResultSnapshot
}

export type ApprovalStatus = 'active' | 'submitting' | 'confirmed' | 'declined' | 'invalidated' | 'expired' | 'replaced'

export type ChatItem =
  | { kind: 'user'; id: string; text: string }
  /** `complete`: the turn finished normally, so its result cards may be shown after this text (never for an interrupted or failed turn). */
  | { kind: 'assistant'; id: string; turnId: string; text: string; streaming: boolean; complete?: boolean }
  | { kind: 'tools'; id: string; turnId: string; calls: ToolCall[] }
  | {
      kind: 'approval'; id: string; turnId: string; stage: 'initial' | 'challenge'; approvalId: string; total: string; currency: string
      expiresAt: string | null; status: ApprovalStatus; reason?: string; cartVersion: number | null; submittedDecision?: 'approve' | 'reject'
      confirmation?: ConfirmationEventData; challenge?: HighValueEventData
    }
  | { kind: 'order'; id: string; turnId: string; order: OrderView }
  | { kind: 'notice'; id: string; level: 'info' | 'warning' | 'error'; text: string; code?: string }

export interface ChatState {
  conversationId: string | null
  items: ChatItem[]
  seen: Record<string, true>
  usageByTurn: Record<string, UsageData>
  /** The turn whose events are being received right now (null when idle). */
  activeTurn: string | null
}

export const initialChatState: ChatState = { conversationId: null, items: [], seen: {}, usageByTurn: {}, activeTurn: null }

export type ChatAction =
  | { type: 'reset' }
  | { type: 'loaded'; conversationId: string; items: ChatItem[] }
  | { type: 'user_sent'; id: string; text: string }
  | { type: 'event'; event: ChatEvent; cartVersion: number | null }
  | { type: 'approval_submitting'; approvalId: string; decision: 'approve' | 'reject' }
  | { type: 'approval_restored'; approvalId: string }
  | { type: 'approval_unknown'; approvalId: string }
  | { type: 'cart_version_changed'; version: number | null }
  | { type: 'expire'; now: number }
  | { type: 'notice'; id: string; level: 'info' | 'warning' | 'error'; text: string; code?: string }
  | { type: 'discard_turn'; turnId: string }

const isLive = (s: ApprovalStatus): boolean => s === 'active' || s === 'submitting'

function withApprovals(items: ChatItem[], fn: (item: Extract<ChatItem, { kind: 'approval' }>) => ChatItem): ChatItem[] {
  return items.map((it) => (it.kind === 'approval' && isLive(it.status) ? fn(it) : it))
}

export const INVALIDATION_TEXT: Record<string, string> = {
  CART_CHANGED: 'Your cart changed, so this approval was withdrawn.',
  SUPERSEDED_BY_NEW_REQUEST: 'You asked for something new, so this approval was withdrawn.',
  USER_DECLINED: 'You declined this order.',
  CONFIRMATION_EXPIRED: 'This approval expired.',
  CONFIRMATION_STALE: 'Your cart or profile changed after the preview.',
  PRICE_CHANGED: 'A price changed after the preview.',
  OUTCOME_UNKNOWN: 'The connection dropped before the result arrived. Check your orders to see whether this order was placed.',
}

export function chatReducer(state: ChatState, action: ChatAction): ChatState {
  switch (action.type) {
    case 'reset':
      return initialChatState
    case 'loaded':
      return { ...initialChatState, conversationId: action.conversationId, items: action.items }
    case 'user_sent':
      return { ...state, items: [...state.items, { kind: 'user', id: action.id, text: action.text }] }
    case 'notice':
      return { ...state, items: [...state.items, { kind: 'notice', id: action.id, level: action.level, text: action.text, code: action.code }] }
    case 'discard_turn': {
      const prefix = `${action.turnId}:`
      const seen = Object.fromEntries(Object.entries(state.seen).filter(([k]) => !k.startsWith(prefix))) as Record<string, true>
      return { ...state, seen, items: state.items.filter((it) => !('turnId' in it) || it.turnId !== action.turnId), activeTurn: null }
    }
    case 'approval_submitting':
      return {
        ...state,
        items: state.items.map((it) => (it.kind === 'approval' && it.approvalId === action.approvalId && it.status === 'active' ? { ...it, status: 'submitting' as const, submittedDecision: action.decision } : it)),
      }
    case 'approval_restored':
      return { ...state, items: state.items.map((it) => (it.kind === 'approval' && it.approvalId === action.approvalId && it.status === 'submitting' ? { ...it, status: 'active' as const, submittedDecision: undefined } : it)) }
    case 'approval_unknown':
      return { ...state, items: state.items.map((it) => (it.kind === 'approval' && it.approvalId === action.approvalId && isLive(it.status) ? { ...it, status: 'invalidated' as const, reason: 'OUTCOME_UNKNOWN' } : it)) }
    case 'cart_version_changed':
      // Any cart change after a preview makes that preview's approval stale (the backend would refuse it): withdraw the button now.
      return {
        ...state,
        items: withApprovals(state.items, (it) => (it.status === 'active' && it.cartVersion !== null && action.version !== null && action.version !== it.cartVersion
          ? { ...it, status: 'invalidated', reason: 'CART_CHANGED' } : it)),
      }
    case 'expire':
      return { ...state, items: withApprovals(state.items, (it) => (it.status === 'active' && it.expiresAt && Date.parse(it.expiresAt) <= action.now ? { ...it, status: 'expired' } : it)) }
    case 'event':
      return applyEvent(state, action.event, action.cartVersion)
  }
}

function applyEvent(state: ChatState, event: ChatEvent, cartVersion: number | null): ChatState {
  if (state.conversationId && event.conversation_id !== state.conversationId) return state // an event from some other conversation
  const key = `${event.turn_id}:${event.seq}`
  if (state.seen[key]) return state // already applied (a replay)
  const next: ChatState = { ...state, conversationId: state.conversationId ?? event.conversation_id, seen: { ...state.seen, [key]: true }, activeTurn: event.turn_id }
  const turnId = event.turn_id
  const push = (item: ChatItem): ChatState => ({ ...next, items: [...next.items, item] })

  switch (event.type) {
    case 'conversation_started':
      return next
    case 'assistant_delta': {
      const last = next.items[next.items.length - 1]
      if (last && last.kind === 'assistant' && last.turnId === turnId && last.streaming) {
        return { ...next, items: [...next.items.slice(0, -1), { ...last, text: last.text + event.data.text }] }
      }
      return push({ kind: 'assistant', id: `a-${turnId}-${event.seq}`, turnId, text: event.data.text, streaming: true })
    }
    case 'tool_started': {
      const call: ToolCall = { id: event.data.call_id, name: event.data.name, args: event.data.arguments, status: 'running', origin: toolOrigin(event.data.name, event.data.initiated_by) }
      return upsertCall(next, turnId, call)
    }
    case 'tool_completed':
      return updateCall(next, turnId, event.data.call_id, (c) => ({ ...c, status: 'ok', durationMs: event.data.duration_ms, summary: event.data.summary, outcome: event.data.outcome, snapshot: event.data.snapshot }))
    case 'tool_error': {
      // `expected` marks a normal protocol step, not a failure (the high-value order asking for its second confirmation).
      const err = { code: event.data.error.code, message: event.data.error.message }
      const status = event.data.expected ? 'waiting' : 'error'
      if (event.data.call_id && findCall(next, turnId, event.data.call_id)) {
        return updateCall(next, turnId, event.data.call_id, (c) => ({ ...c, status, error: err, uncertain: event.data.uncertain }))
      }
      const refused: ToolCall = { id: `refused-${event.seq}`, name: event.data.name, args: {}, status: event.data.expected ? 'waiting' : event.data.executed ? 'error' : 'refused', origin: toolOrigin(event.data.name), error: err, uncertain: event.data.uncertain }
      return upsertCall(next, turnId, refused)
    }
    case 'cart_updated':
    case 'usage':
      return event.type === 'usage' ? { ...next, usageByTurn: { ...next.usageByTurn, [turnId]: event.data } } : next
    case 'confirmation_required': {
      const replaced = withApprovals(next.items, (it) => ({ ...it, status: 'replaced' }))
      const d = event.data
      return { ...next, items: [...replaced, { kind: 'approval', id: `ap-${d.approval_id}`, turnId, stage: 'initial', approvalId: d.approval_id, total: d.total, currency: d.currency, expiresAt: d.expires_at, status: 'active', cartVersion, confirmation: d }] }
    }
    case 'high_value_confirmation_required': {
      // The user's first approval has been accepted by the server (it asked for a second one): mark it done and show a NEW card.
      const settled = next.items.map((it): ChatItem => (it.kind === 'approval' && it.status === 'submitting' ? { ...it, status: 'confirmed' } : it))
      const d = event.data
      return { ...next, items: [...withApprovals(settled, (it) => ({ ...it, status: 'replaced' })), { kind: 'approval', id: `ap-${d.approval_id}`, turnId, stage: 'challenge', approvalId: d.approval_id, total: d.total, currency: d.currency, expiresAt: d.expires_at, status: 'active', cartVersion, challenge: d }] }
    }
    case 'order_placed': {
      const settled = next.items.map((it): ChatItem => (it.kind === 'approval' && isLive(it.status) ? { ...it, status: 'confirmed' } : it))
      return { ...next, items: [...settled, { kind: 'order', id: `o-${event.data.order.order_id}-${event.seq}`, turnId, order: event.data.order }] }
    }
    case 'approval_invalidated':
      return { ...next, items: withApprovals(next.items, (it) => ({ ...it, status: 'invalidated', reason: event.data.reason })) }
    case 'constraint_recorded': {
      const d = event.data
      const DIET_NOTE: Record<string, string> = { veg: 'vegetarian dishes only', jain: 'Jain dishes only', eggetarian: 'vegetarian or egg dishes' }
      const text = d.kind === 'diet'
        ? d.diet ? `Noted for this conversation: showing ${DIET_NOTE[d.diet] ?? d.diet}.` : 'Diet narrowing removed for this conversation (your saved diet still applies).'
        : d.kind === 'allergy'
        ? `Noted for this conversation: avoid ${(d.added ?? []).join(', ').replace('_', ' ')}.`
        : d.amount_inr ? `Noted for this conversation: keep the order total under ₹${d.amount_inr}.` : 'Order budget limit removed for this conversation.'
      return push({ kind: 'notice', id: `n-${turnId}-${event.seq}`, level: 'info', text })
    }
    case 'error':
      return push({ kind: 'notice', id: `e-${turnId}-${event.seq}`, level: 'error', text: event.data.error.message, code: event.data.error.code })
    case 'done': {
      const pendingId = event.data.pending?.approval_id
      const finished = next.items.map((it): ChatItem => {
        if (it.kind === 'assistant' && it.turnId === turnId) return { ...it, streaming: false, complete: event.data.status === 'completed' }
        if (it.kind === 'approval' && it.status === 'submitting') {
          if (pendingId === it.approvalId) return { ...it, status: 'active', submittedDecision: undefined }
          return { ...it, status: it.submittedDecision === 'reject' ? 'declined' : 'invalidated', reason: it.reason ?? 'APPROVAL_NOT_PLACED' }
        }
        return it
      })
      return { ...next, items: finished, activeTurn: null }
    }
  }
}

function findCall(state: ChatState, turnId: string, callId: string): ToolCall | undefined {
  for (const it of state.items) if (it.kind === 'tools' && it.turnId === turnId) { const c = it.calls.find((x) => x.id === callId); if (c) return c }
  return undefined
}

function upsertCall(state: ChatState, turnId: string, call: ToolCall): ChatState {
  const idx = state.items.findIndex((it) => it.kind === 'tools' && it.turnId === turnId)
  if (idx === -1) return { ...state, items: [...state.items, { kind: 'tools', id: `t-${turnId}`, turnId, calls: [call] }] }
  const group = state.items[idx] as Extract<ChatItem, { kind: 'tools' }>
  const items = [...state.items]
  items[idx] = { ...group, calls: [...group.calls.filter((c) => c.id !== call.id), call] }
  return { ...state, items }
}

function updateCall(state: ChatState, turnId: string, callId: string, fn: (c: ToolCall) => ToolCall): ChatState {
  return {
    ...state,
    items: state.items.map((it) => (it.kind === 'tools' && it.turnId === turnId ? { ...it, calls: it.calls.map((c) => (c.id === callId ? fn(c) : c)) } : it)),
  }
}

/** The one approval the user can act on right now (or null). */
export function activeApproval(state: ChatState): Extract<ChatItem, { kind: 'approval' }> | null {
  for (let i = state.items.length - 1; i >= 0; i--) {
    const it = state.items[i]
    if (it && it.kind === 'approval' && it.status === 'active') return it
  }
  return null
}
