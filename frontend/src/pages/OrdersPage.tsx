import { useState } from 'react'
import { Dialog } from '../components/common/Dialog'
import { Banner, Button, Spinner } from '../components/common/ui'
import { OrderCard } from '../components/orders/OrderCard'
import { useOrders } from '../hooks/useOrders'
import type { OrderView } from '../types/api'
import { formatINR } from '../utils/currency'

export function OrdersPage() {
  const o = useOrders()
  const [target, setTarget] = useState<OrderView | null>(null)

  async function confirmCancel() {
    if (!target) return
    const id = target.order_id
    setTarget(null)
    await o.cancel(id)
  }

  return (
    <div className="mx-auto w-full max-w-2xl flex-1 overflow-y-auto px-4 py-6">
      <h1 className="text-2xl font-extrabold">Your orders</h1>
      <p className="mb-4 text-sm text-muted">Status refreshes about every 3 seconds while an order is in progress and this tab is visible.</p>
      {o.error && <Banner tone="error" className="mb-3">{o.error}</Banner>}
      {o.actionError && <Banner tone="error" className="mb-3">{o.actionError}</Banner>}
      {!o.loaded ? <Spinner label="Loading orders" /> : o.orders.length === 0 ? (
        <p className="rounded-xl border border-line bg-white p-6 text-center text-muted">You have not placed any orders yet.</p>
      ) : (
        <ul className="space-y-3">{o.orders.map((order) => <li key={order.order_id}><OrderCard order={order} onCancel={setTarget} cancelling={o.cancelling === order.order_id} /></li>)}</ul>
      )}
      <Dialog open={target !== null} onClose={() => setTarget(null)} title={target ? `Cancel order #${target.order_id}?` : 'Cancel order'}>
        {target && <p className="text-sm">{target.restaurant.name}, {formatINR(target.total)}. This can only be done while the restaurant has not started preparing it.</p>}
        <div className="mt-4 flex justify-end gap-2">
          <Button variant="secondary" onClick={() => setTarget(null)}>Keep order</Button>
          <Button variant="danger" onClick={() => void confirmCancel()}>Yes, cancel it</Button>
        </div>
      </Dialog>
    </div>
  )
}
