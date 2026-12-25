/**
 * The live cart. Everything shown is the server's CartView (amounts are server-computed decimal strings; this component never adds or
 * multiplies money). Checkout does NOT place an order: it asks Genie for a preview, which then needs the user's approval in the chat.
 */
import { AlertTriangle, Minus, Plus, ShoppingBag, Trash2 } from 'lucide-react'
import { useState } from 'react'
import { useCart } from '../../context/CartContext'
import { MAX_CART_QUANTITY } from '../../utils/constants'
import { formatINR } from '../../utils/currency'
import { Banner, Button } from '../common/ui'
import { Dialog } from '../common/Dialog'
import { VegMark } from '../restaurants/Cards'

export function CartPanel({ onCheckout, checkoutState }: { onCheckout: () => void; checkoutState: 'idle' | 'queued' | 'running' }) {
  const cartCtx = useCart()
  const { cart, loaded } = cartCtx
  const [confirmClear, setConfirmClear] = useState(false)
  const [lineError, setLineError] = useState<string | null>(null)
  const [blockedReason, setBlockedReason] = useState<string | null>(null)

  if (!loaded) return <p role="status" className="p-4 text-sm text-muted">Loading your cart…</p>
  if (!cart || cart.items.length === 0) {
    return (
      <div className="flex flex-col items-center px-4 py-10 text-center">
        <ShoppingBag className="size-10 text-stone-300" aria-hidden="true" />
        <p className="mt-2 font-semibold">Your cart is empty</p>
        <p className="text-sm text-muted">Ask Genie for something to eat, or tap Add on a dish.</p>
        {cartCtx.error && <Banner tone="error" className="mt-3 text-left">{cartCtx.error}</Banner>}
      </div>
    )
  }

  const run = async (p: Promise<string | null>) => setLineError(await p)
  const blocking = cart.issues.filter((i) => i.blocking)
  const preparing = checkoutState !== 'idle'
  // Why checkout cannot start right now (never a silent no-op): shown when the button is pressed.
  const blocker = preparing ? null
    : blocking[0] ? blocking[0].message
    : !cart.ready_for_checkout ? (cart.issues[0]?.message ?? 'Your cart is not ready for checkout yet. Check the notes above.')
    : cartCtx.busy ? 'Your cart is being updated. Try again in a moment.'
    : null

  return (
    <div className="flex flex-col gap-3 p-4">
      <header className="flex items-start justify-between gap-2">
        <div className="min-w-0">
          <h2 className="font-extrabold">Your cart</h2>
          {cart.restaurant && <p className="break-words text-sm text-muted">{cart.restaurant.name} · {cart.restaurant.city}</p>}
        </div>
        <button type="button" onClick={() => setConfirmClear(true)} className="inline-flex items-center gap-1 text-sm font-medium text-danger hover:underline" disabled={cartCtx.busy}>
          <Trash2 className="size-4" aria-hidden="true" />Clear
        </button>
      </header>

      <ul className="divide-y divide-line">
        {cart.items.map((line) => (
          <li key={line.dish_id} className="py-2.5">
            <div className="flex items-start justify-between gap-2">
              <p className="flex min-w-0 items-center gap-2 text-sm font-medium"><VegMark type={line.veg_type} /><span className="break-words">{line.name}</span></p>
              <span className="shrink-0 text-sm font-semibold tabular-nums">{formatINR(line.line_total)}</span>
            </div>
            <div className="mt-1.5 flex items-center justify-between gap-2">
              <div role="group" aria-label={`Quantity of ${line.name}`} className="inline-flex items-center rounded-lg border border-line">
                <button type="button" aria-label={`Decrease quantity of ${line.name}`} disabled={cartCtx.busy} onClick={() => void run(line.quantity <= 1 ? cartCtx.remove(line.dish_id) : cartCtx.setQuantity(line.dish_id, line.quantity - 1))} className="flex size-9 items-center justify-center hover:bg-brand-50 disabled:opacity-50"><Minus className="size-4" aria-hidden="true" /></button>
                <span aria-live="polite" className="min-w-8 text-center text-sm font-semibold tabular-nums">{line.quantity}</span>
                <button type="button" aria-label={`Increase quantity of ${line.name}`} disabled={cartCtx.busy || line.quantity >= MAX_CART_QUANTITY} onClick={() => void run(cartCtx.setQuantity(line.dish_id, line.quantity + 1))} className="flex size-9 items-center justify-center hover:bg-brand-50 disabled:opacity-50"><Plus className="size-4" aria-hidden="true" /></button>
              </div>
              <span className="text-xs text-muted">{formatINR(line.unit_price)} each</span>
              <button type="button" aria-label={`Remove ${line.name}`} disabled={cartCtx.busy} onClick={() => void run(cartCtx.remove(line.dish_id))} className="text-sm font-medium text-danger hover:underline disabled:opacity-50">Remove</button>
            </div>
            {line.issue && <p className="mt-1 flex items-start gap-1 text-xs text-danger"><AlertTriangle className="mt-0.5 size-3.5 shrink-0" aria-hidden="true" />{line.issue.message}</p>}
          </li>
        ))}
      </ul>

      {(lineError || cartCtx.error) && <Banner tone="error">{lineError ?? cartCtx.error}</Banner>}
      {cart.issues.filter((i) => !i.dish_id).map((i) => <Banner key={i.code} tone="warning">{i.message}</Banner>)}

      <dl className="space-y-1 border-t border-line pt-2 text-sm">
        <div className="flex justify-between text-base font-extrabold"><dt>Total</dt><dd className="tabular-nums">{formatINR(cart.total)}</dd></div>
        {cart.budget.default_budget && <div className="flex justify-between text-muted"><dt>Your default budget</dt><dd className="tabular-nums">{formatINR(cart.budget.default_budget)}</dd></div>}
        {cart.budget.over_budget && <p className="text-xs font-medium text-warning">This is over your default budget.</p>}
        {cart.eta && <div className="flex justify-between text-muted"><dt>Estimated delivery</dt><dd>~{cart.eta.eta_minutes} min{cart.eta.is_estimate ? ' (estimate)' : ''}</dd></div>}
        {cart.high_value && <p className="text-xs font-medium text-warning">Orders above {formatINR(cart.high_value_threshold)} need a second confirmation.</p>}
      </dl>

      {/* Stays visible at the bottom of the scrolling cart, however long the cart is. */}
      <div className="sticky bottom-0 -mx-4 -mb-4 space-y-2 border-t border-line bg-white px-4 pb-4 pt-3">
        <Button
          className={`w-full ${blocker ? 'opacity-60' : ''}`}
          loading={preparing}
          aria-disabled={blocker !== null || undefined}
          onClick={() => { if (blocker) setBlockedReason(blocker); else { setBlockedReason(null); onCheckout() } }}
        >
          {preparing ? 'Preparing your order preview…' : `Proceed to checkout · ${formatINR(cart.total)}`}
        </Button>
        {(blockedReason && blocker) && <p role="status" className="text-sm font-medium text-danger">{blockedReason}</p>}
        <p className="text-xs text-muted">Checkout shows you a preview first. Nothing is ordered until you approve it in the chat.</p>
      </div>

      <Dialog open={confirmClear} onClose={() => setConfirmClear(false)} title="Clear your cart?">
        <p className="text-sm">This removes every item from your cart.</p>
        <div className="mt-4 flex justify-end gap-2">
          <Button variant="secondary" onClick={() => setConfirmClear(false)}>Keep items</Button>
          <Button variant="danger" onClick={() => { setConfirmClear(false); void run(cartCtx.clear()) }}>Clear cart</Button>
        </div>
      </Dialog>
    </div>
  )
}
