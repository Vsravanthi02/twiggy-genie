/** Shown only after the server's `order_placed` event. It then follows that one order by (bounded) polling until it is delivered or cancelled. */
import { PartyPopper } from 'lucide-react'
import { usePolledOrder } from '../../hooks/useOrders'
import type { OrderView } from '../../types/api'
import { OrderCard } from '../orders/OrderCard'

export function OrderPlacedCard({ order }: { order: OrderView }) {
  const live = usePolledOrder(order)
  return (
    <section aria-label="Order placed" className="tg-pop space-y-2">
      <p className="flex items-center gap-2 font-extrabold text-success"><PartyPopper className="size-5" aria-hidden="true" />Your order has been placed</p>
      <OrderCard order={live} />
    </section>
  )
}
