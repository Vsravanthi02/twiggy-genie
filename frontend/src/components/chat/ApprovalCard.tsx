/**
 * The approval card. It is bound to the SERVER's approval_id: the buttons send that exact id back through POST /api/chat. Nothing here can
 * place an order by itself, approvals are never automatic, and a high-value order shows a SECOND, distinct card with a NEW approval_id.
 */
import { AlertTriangle, CheckCircle2, Clock, ShieldCheck, XCircle } from 'lucide-react'
import type { ChatItem } from '../../hooks/chatState'
import { INVALIDATION_TEXT } from '../../hooks/chatState'
import { formatINR } from '../../utils/currency'
import { Badge, Button } from '../common/ui'

type Approval = Extract<ChatItem, { kind: 'approval' }>

const clock = (iso: string | null): string | null => {
  if (!iso) return null
  const t = new Date(iso)
  return Number.isNaN(t.getTime()) ? null : t.toLocaleTimeString('en-IN', { hour: '2-digit', minute: '2-digit' })
}

function Settled({ approval }: { approval: Approval }) {
  const s = approval.status
  if (s === 'confirmed') return <p className="flex items-center gap-2 text-sm font-medium text-success"><CheckCircle2 className="size-4" aria-hidden="true" />You approved this{approval.stage === 'initial' ? '' : ' second confirmation'}.</p>
  if (s === 'declined') return <p className="flex items-center gap-2 text-sm font-medium text-muted"><XCircle className="size-4" aria-hidden="true" />You declined this order. Nothing was placed.</p>
  if (s === 'replaced') return <p className="text-sm text-muted">This approval was replaced by a newer one.</p>
  if (s === 'expired') return <p className="flex items-center gap-2 text-sm font-medium text-warning"><Clock className="size-4" aria-hidden="true" />This approval expired. Ask Genie to check out again for a fresh one.</p>
  return <p className="flex items-center gap-2 text-sm font-medium text-warning"><AlertTriangle className="size-4" aria-hidden="true" />{INVALIDATION_TEXT[approval.reason ?? ''] ?? 'This approval is no longer valid.'} Nothing was placed.</p>
}

export function ApprovalCard({ approval, onDecide, disabled }: { approval: Approval; onDecide: (approvalId: string, decision: 'approve' | 'reject') => void; disabled: boolean }) {
  const challenge = approval.stage === 'challenge'
  const live = approval.status === 'active' || approval.status === 'submitting'
  const submitting = approval.status === 'submitting'
  const c = approval.confirmation
  const until = clock(approval.expiresAt)
  const heading = challenge ? 'High-value order: confirm again' : 'Confirm your order'
  return (
    <section aria-label={heading} className={`tg-pop rounded-2xl border-2 bg-white p-4 shadow-sm ${challenge ? 'border-warning' : 'border-brand-500'} ${live ? '' : 'opacity-80'}`}>
      <header className="flex flex-wrap items-center justify-between gap-2">
        <h3 className="flex items-center gap-2 text-base font-extrabold"><ShieldCheck className="size-5 text-brand-700" aria-hidden="true" />{heading}</h3>
        {challenge && <Badge tone="warning">Second confirmation</Badge>}
      </header>

      {challenge ? (
        <p className="mt-2 text-sm">
          This order is {formatINR(approval.total)}, above the {approval.challenge?.threshold ? formatINR(approval.challenge.threshold) : 'high-value'} safety threshold. Your first approval was
          received; please confirm once more to place it.
        </p>
      ) : (
        c && (
          <div className="mt-2 text-sm">
            <p className="font-semibold">{c.restaurant.name} <span className="font-normal text-muted">· {c.restaurant.city}</span></p>
            <ul className="mt-1.5 divide-y divide-line">
              {c.items.map((i) => (
                <li key={i.dish_id} className="flex justify-between gap-3 py-1.5">
                  <span className="min-w-0 break-words">{i.quantity} × {i.name}</span>
                  <span className="shrink-0 tabular-nums">{formatINR(i.line_total)}</span>
                </li>
              ))}
            </ul>
            {c.delivery_address && <p className="mt-1.5 text-xs text-muted">Deliver to: {c.delivery_address}{c.delivery_city ? `, ${c.delivery_city}` : ''}</p>}
            {c.eta && <p className="text-xs text-muted">Estimated delivery about {c.eta.eta_minutes} min{c.eta.is_estimate ? ' (estimate)' : ''}</p>}
            {c.warnings.length > 0 && (
              <ul className="mt-2 space-y-1">{c.warnings.map((w) => <li key={w.code} className="flex items-start gap-1.5 text-xs text-warning"><AlertTriangle className="mt-0.5 size-3.5 shrink-0" aria-hidden="true" />{w.message}</li>)}</ul>
            )}
          </div>
        )
      )}

      <p className="mt-3 flex items-baseline justify-between border-t border-line pt-2 text-base font-extrabold"><span>Total</span><span className="tabular-nums">{formatINR(approval.total)}</span></p>
      {live && until && <p className="text-xs text-muted">Valid until {until}</p>}

      <div className="mt-3">
        {live ? (
          <div className="flex flex-wrap gap-2">
            <Button onClick={() => onDecide(approval.approvalId, 'approve')} disabled={disabled || submitting} loading={submitting && approval.submittedDecision === 'approve'}>
              {challenge ? `Yes, place this ${formatINR(approval.total)} order` : `Approve and place order · ${formatINR(approval.total)}`}
            </Button>
            <Button variant="secondary" onClick={() => onDecide(approval.approvalId, 'reject')} disabled={disabled || submitting} loading={submitting && approval.submittedDecision === 'reject'}>
              {challenge ? 'No, keep it unplaced' : 'Not now'}
            </Button>
          </div>
        ) : (
          <Settled approval={approval} />
        )}
        {live && <p className="mt-2 text-xs text-muted">Genie cannot place the order until you press the approve button here.</p>}
      </div>
    </section>
  )
}
