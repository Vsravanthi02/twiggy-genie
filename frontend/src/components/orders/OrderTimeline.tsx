/** The delivery timeline, built from the order's REAL status. It never animates through stages the backend has not reported. */
import { Ban, Check } from 'lucide-react'
import type { OrderStatus } from '../../types/api'

export const STEPS: { status: OrderStatus; label: string }[] = [
  { status: 'PLACED', label: 'Placed' },
  { status: 'ACCEPTED', label: 'Accepted' },
  { status: 'PREPARING', label: 'Preparing' },
  { status: 'OUT_FOR_DELIVERY', label: 'Out for delivery' },
  { status: 'DELIVERED', label: 'Delivered' },
]

export const statusLabel = (s: OrderStatus): string => (s === 'CANCELLED' ? 'Cancelled' : STEPS.find((x) => x.status === s)?.label ?? s)

export function OrderTimeline({ status }: { status: OrderStatus }) {
  if (status === 'CANCELLED') {
    return (
      <p className="flex items-center gap-2 rounded-lg bg-stone-100 px-3 py-2 text-sm font-medium text-stone-800">
        <Ban className="size-4" aria-hidden="true" /> This order was cancelled.
      </p>
    )
  }
  const current = STEPS.findIndex((s) => s.status === status)
  return (
    <ol aria-label="Delivery progress" className="flex items-start">
      {STEPS.map((step, i) => {
        const done = i < current || status === 'DELIVERED'
        const active = i === current && status !== 'DELIVERED'
        return (
          <li key={step.status} aria-current={i === current ? 'step' : undefined} className="relative flex min-w-0 flex-1 flex-col items-center text-center">
            {i > 0 && <span aria-hidden="true" className={`absolute right-1/2 top-3 h-0.5 w-full ${i <= current ? 'bg-success' : 'bg-stone-300'}`} />}
            <span className={`relative z-10 flex size-6 items-center justify-center rounded-full border-2 text-xs font-bold ${done ? 'border-success bg-success text-white' : active ? 'border-brand-600 bg-brand-100 text-brand-800' : 'border-stone-300 bg-white text-stone-400'}`}>
              {done ? <Check className="size-3.5" aria-hidden="true" /> : i + 1}
            </span>
            <span className={`mt-1 px-0.5 text-[11px] leading-tight sm:text-xs ${active ? 'font-bold text-ink' : done ? 'text-ink' : 'text-muted'}`}>
              {step.label}
              <span className="sr-only">{done ? ' (done)' : active ? ' (current step)' : ' (not reached yet)'}</span>
            </span>
          </li>
        )
      })}
    </ol>
  )
}
