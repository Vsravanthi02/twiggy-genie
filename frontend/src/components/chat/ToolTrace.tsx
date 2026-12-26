/**
 * Live tool execution trace: what Genie really ran, in order, with real durations. Shows plain-language labels by default and, under
 * "Technical details", the real tool names, validated arguments and results summaries. Never shows tokens, keys or model reasoning.
 */
import { CheckCircle2, ChevronDown, Hourglass, Loader2, ShieldAlert, XCircle } from 'lucide-react'
import { useId, useState } from 'react'
import type { ToolCall } from '../../hooks/chatState'
import type { UsageData } from '../../types/events'
import { Badge } from '../common/ui'
import { CART_REFUSALS, labelFor, ORIGIN_TEXT, traceErrorText } from './toolLabels'

function StatusIcon({ status }: { status: ToolCall['status'] }) {
  if (status === 'running') return <Loader2 className="size-4 animate-spin text-brand-700" aria-hidden="true" />
  if (status === 'ok') return <CheckCircle2 className="size-4 text-success" aria-hidden="true" />
  if (status === 'waiting') return <Hourglass className="size-4 text-brand-700" aria-hidden="true" />
  if (status === 'refused') return <ShieldAlert className="size-4 text-warning" aria-hidden="true" />
  return <XCircle className="size-4 text-danger" aria-hidden="true" />
}

const STATUS_TEXT: Record<ToolCall['status'], string> = { running: 'Running', ok: 'Done', error: 'Failed', refused: 'Blocked by a safety check', waiting: 'Waiting for your confirmation' }

/** A blocked or failed step never reads as done ("Added an item to your cart" for a refused add would contradict the cart). */
function lineLabel(c: ToolCall): string {
  if (c.status === 'running' || c.status === 'ok') return labelFor(c.name, c.status === 'running' ? 'running' : 'done')
  const action = labelFor(c.name, 'running')
  const lowered = action.charAt(0).toLowerCase() + action.slice(1)
  return c.uncertain ? `Could not confirm: ${lowered}` : `Not done: ${lowered}`
}

export function ToolTrace({ calls, usage }: { calls: ToolCall[]; usage?: UsageData }) {
  const [open, setOpen] = useState(false)
  const panel = useId()
  return (
    <section aria-label="What Genie did" className="tg-pop rounded-xl border border-line bg-white/70 px-3 py-2.5 text-sm">
      <ul className="space-y-1.5">
        {calls.map((c) => (
          <li key={c.id} className="flex flex-wrap items-center gap-x-2 gap-y-1">
            <StatusIcon status={c.status} />
            <span className={c.status === 'error' || c.status === 'refused' ? 'text-ink' : ''}>
              {c.status === 'waiting' ? 'Checking your approval' : c.origin === 'fallback' ? (c.status === 'running' ? 'Looking for related dishes' : 'Looked for related dishes') : lineLabel(c)}
              {(c.status === 'error' || c.status === 'refused' || c.status === 'waiting') && <span className="sr-only"> ({STATUS_TEXT[c.status]})</span>}
            </span>
            {c.durationMs !== undefined && <span className="text-xs text-muted">{c.durationMs} ms</span>}
            {c.summary && <span className="text-xs text-muted">· {c.summary}</span>}
            {c.status === 'waiting' && <span className="text-xs font-medium">· Needs your second confirmation</span>}
            {c.error && c.status !== 'waiting' && (CART_REFUSALS[c.error.code]
              ? <span className="text-xs font-medium text-muted">· {traceErrorText(c.error.code, c.error.message)}</span>
              : <span className="text-xs font-medium text-danger">· {c.status === 'refused' ? 'Blocked: ' : ''}{c.error.message}</span>)}
          </li>
        ))}
      </ul>
      <button type="button" aria-expanded={open} aria-controls={panel} onClick={() => setOpen((o) => !o)} className="mt-2 inline-flex items-center gap-1 text-xs font-medium text-muted hover:text-ink">
        <ChevronDown className={`size-3.5 transition-transform ${open ? 'rotate-180' : ''}`} aria-hidden="true" />
        Technical details
      </button>
      {open && (
        <div id={panel} className="mt-2 space-y-2 border-t border-line pt-2">
          {calls.map((c) => (
            <div key={c.id} className="rounded-lg bg-stone-50 p-2.5 text-xs">
              <div className="flex flex-wrap items-center gap-2">
                <code className="font-mono font-semibold">{c.name}</code>
                <span title={ORIGIN_TEXT[c.origin].hint}><Badge tone={c.origin === 'checkout' ? 'success' : c.origin === 'internal' || c.origin === 'fallback' ? 'neutral' : 'brand'}>{ORIGIN_TEXT[c.origin].label}</Badge></span>
                <span className="text-muted">{STATUS_TEXT[c.status]}{c.uncertain ? ' · outcome uncertain, not retried' : ''}</span>
              </div>
              <p className="mt-1 text-muted">{ORIGIN_TEXT[c.origin].hint}</p>
              {Object.keys(c.args).length > 0 && <pre className="mt-1.5 overflow-x-auto rounded bg-white p-2 font-mono text-[11px] leading-snug">{JSON.stringify(c.args, null, 2)}</pre>}
              {c.error && <p className="mt-1.5 font-mono text-[11px] text-danger">{c.error.code}: {c.error.message}</p>}
            </div>
          ))}
          {usage && (
            <p className="text-xs text-muted">
              Model: {usage.model} · model requests this turn: {usage.llm_requests}
              {usage.tokens.available ? ` · tokens in/out: ${usage.tokens.prompt}/${usage.tokens.output}` : ' · token usage not reported'} · {usage.latency_ms.total} ms · billed: {usage.cost.billed}
            </p>
          )}
        </div>
      )}
    </section>
  )
}
