import type { CartView, OrderView } from '../types/api'
import type { ChatEvent } from '../types/events'

let seq = 0
export function ev<T extends ChatEvent['type']>(type: T, data: Extract<ChatEvent, { type: T }>['data'], o: { turn?: string; conv?: string; seq?: number } = {}): ChatEvent {
  seq += 1
  return { type, conversation_id: o.conv ?? 'c1', turn_id: o.turn ?? 't1', seq: o.seq ?? seq, ts: '2026-01-01T00:00:00Z', data } as ChatEvent
}

export const cartOf = (version: number, total = '343.00'): CartView => ({
  cart_id: 1, version, restaurant: { restaurant_id: 'R001', name: 'Dosa House', city: 'Bengaluru', is_open: true },
  items: [{ dish_id: 'D0001', name: 'Mysore Masala Dosa', veg_type: 'veg', unit_price: '343.00', quantity: 1, line_total: total, compatible: true, issue: null }],
  item_count: 1, total, budget: { default_budget: null, remaining: null, over_budget: null }, high_value: false, high_value_threshold: '2000.00', eta: null, issues: [], ready_for_checkout: true,
})

export const orderOf = (status: OrderView['status'] = 'PLACED', id = 7): OrderView => ({
  order_id: id, status, restaurant: { restaurant_id: 'R001', name: 'Dosa House' },
  items: [{ dish_id: 'D0001', name: 'Mysore Masala Dosa', unit_price: '343.00', quantity: 1, line_total: '343.00' }],
  total: '343.00', delivery_city: 'Bengaluru', delivery_address: '1 MG Road', eta_minutes: 30, estimated_delivery_at: '2026-01-01T01:00:00Z',
  created_at: '2026-01-01T00:00:00Z', updated_at: '2026-01-01T00:00:00Z', cancellable: status === 'PLACED' || status === 'ACCEPTED',
})

export const confirmation = (id = 'ap_1', total = '343.00') => ({
  approval_id: id, stage: 'initial' as const, total, currency: 'INR', expires_at: '2099-01-01T00:00:00Z',
  restaurant: { restaurant_id: 'R001', name: 'Dosa House', city: 'Bengaluru' },
  items: [{ dish_id: 'D0001', name: 'Mysore Masala Dosa', unit_price: '343.00', quantity: 1, line_total: total }],
  eta: null, high_value: false, high_value_threshold: null, warnings: [], delivery_city: 'Bengaluru', delivery_address: '1 MG Road',
})

export const bytes = (s: string): Uint8Array => new TextEncoder().encode(s)
export function streamOf(chunks: Uint8Array[]): ReadableStream<Uint8Array> {
  let i = 0
  return new ReadableStream({ pull(c) { const next = chunks[i++]; if (next) c.enqueue(next); else c.close() } })
}
