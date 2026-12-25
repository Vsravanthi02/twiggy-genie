/** One order with its real timeline. `onCancel` is only offered when the server says the order is still cancellable. */
import { MapPin, Receipt } from 'lucide-react'
import type { OrderView } from '../../types/api'
import { formatINR } from '../../utils/currency'
import { Badge, Button } from '../common/ui'
import { OrderTimeline, statusLabel } from './OrderTimeline'

const when = (iso: string): string => {
  const d = new Date(iso)
  return Number.isNaN(d.getTime()) ? '' : d.toLocaleString('en-IN', { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' })
}

export function OrderCard({ order, onCancel, cancelling = false, heading = 'h3' }: { order: OrderView; onCancel?: (order: OrderView) => void; cancelling?: boolean; heading?: 'h2' | 'h3' }) {
  const H = heading
  const tone = order.status === 'DELIVERED' ? 'success' : order.status === 'CANCELLED' ? 'neutral' : 'brand'
  return (
    <article aria-label={`Order ${order.order_id}`} className="rounded-2xl border border-line bg-white p-4">
      <header className="flex flex-wrap items-start justify-between gap-2">
        <div className="min-w-0">
          <H className="flex items-center gap-2 font-extrabold"><Receipt className="size-4 text-brand-700" aria-hidden="true" />Order #{order.order_id}</H>
          <p className="break-words text-sm">{order.restaurant.name}</p>
          <p className="text-xs text-muted">Placed {when(order.created_at)}</p>
        </div>
        <Badge tone={tone}>{statusLabel(order.status)}</Badge>
      </header>
      <ul className="mt-2 divide-y divide-line text-sm">
        {order.items.map((i) => (
          <li key={i.dish_id} className="flex justify-between gap-3 py-1"><span className="min-w-0 break-words">{i.quantity} × {i.name}</span><span className="shrink-0 tabular-nums">{formatINR(i.line_total)}</span></li>
        ))}
      </ul>
      <p className="mt-1 flex justify-between border-t border-line pt-1.5 font-bold"><span>Total</span><span className="tabular-nums">{formatINR(order.total)}</span></p>
      {order.delivery_address && <p className="mt-1.5 flex items-start gap-1.5 text-xs text-muted"><MapPin className="mt-0.5 size-3.5 shrink-0" aria-hidden="true" />{order.delivery_address}, {order.delivery_city}</p>}
      <div className="mt-3"><OrderTimeline status={order.status} /></div>
      {order.status !== 'CANCELLED' && order.status !== 'DELIVERED' && <p className="mt-2 text-xs text-muted">Estimated delivery about {when(order.estimated_delivery_at)}. Status updates automatically while this page is open.</p>}
      {onCancel && order.cancellable && (
        <div className="mt-3"><Button variant="danger" onClick={() => onCancel(order)} loading={cancelling}>Cancel order</Button></div>
      )}
    </article>
  )
}
