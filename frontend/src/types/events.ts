/** The exact Server-Sent Events of POST /api/chat (backend/app/agent/streaming.py and orchestrator.py). */
import type { CartView, ErrorBody, Eta, OrderView, ResultSnapshot, SearchOutcome } from './api'

export interface Envelope<T extends string, D> {
  type: T
  conversation_id: string
  turn_id: string
  seq: number
  ts: string
  data: D
}

export interface PreviewItem {
  dish_id: string
  name: string
  unit_price: string
  quantity: number
  line_total: string
}

export interface PendingSummary {
  approval_id: string
  stage: 'initial' | 'challenge'
  total: string
  expires_at: string
}

export interface UsageData {
  model: string
  llm_requests: number
  tool_calls: number
  tools: { name: string; ok: boolean; ms: number; rejected?: string }[]
  tokens: { prompt: number; output: number; thoughts: number; total: number; available: boolean }
  latency_ms: { total: number; llm: number }
  cost: { billed: string; estimated_equivalent: null }
  confirmation_gate_rejections: number
}

export type ChatEvent =
  | Envelope<'conversation_started', { model: string | null }>
  | Envelope<'assistant_delta', { text: string }>
  | Envelope<'tool_started', { call_id: string; name: string; arguments: Record<string, unknown>; initiated_by?: string }>
  | Envelope<'tool_completed', { call_id: string; name: string; ok: boolean; duration_ms: number; summary: string; outcome?: SearchOutcome; snapshot?: ResultSnapshot }>
  | Envelope<'tool_error', { call_id?: string; name: string; error: ErrorBody; executed: boolean; uncertain?: boolean; expected?: boolean }>
  | Envelope<'cart_updated', { cart: CartView; source: string }>
  | Envelope<'confirmation_required', {
      approval_id: string; stage: 'initial'; total: string; currency: string; expires_at: string
      restaurant: { restaurant_id: string; name: string; city: string }; items: PreviewItem[]; eta: Eta | null
      high_value: boolean; high_value_threshold: string | null; warnings: { code: string; message: string }[]
      delivery_city: string | null; delivery_address: string | null
    }>
  | Envelope<'high_value_confirmation_required', { approval_id: string; stage: 'challenge'; total: string; threshold: string | null; expires_at: string | null; currency: string }>
  | Envelope<'order_placed', { order: OrderView }>
  | Envelope<'approval_invalidated', { reason: string }>
  | Envelope<'constraint_recorded', { kind: 'allergy' | 'budget' | 'diet'; diet?: string | null; added?: string[]; session_allergens?: string[]; amount_inr?: string | null; scope?: string }>
  | Envelope<'usage', UsageData>
  | Envelope<'error', { error: ErrorBody }>
  | Envelope<'done', { status: 'completed' | 'failed' | 'cancelled'; approval_state: string; final_text: string | null; pending: PendingSummary | null }>

export type ChatEventType = ChatEvent['type']

export const KNOWN_EVENT_TYPES: readonly ChatEventType[] = [
  'conversation_started', 'assistant_delta', 'tool_started', 'tool_completed', 'tool_error', 'cart_updated', 'confirmation_required',
  'high_value_confirmation_required', 'order_placed', 'approval_invalidated', 'constraint_recorded', 'usage', 'error', 'done',
]

export type ConfirmationEventData = Extract<ChatEvent, { type: 'confirmation_required' }>['data']
export type HighValueEventData = Extract<ChatEvent, { type: 'high_value_confirmation_required' }>['data']
