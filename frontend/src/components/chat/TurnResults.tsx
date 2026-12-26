/**
 * The result cards of one Genie turn, drawn AFTER the assistant's explanation and grouped by what each search really was:
 * matching dishes (the request itself), alternatives of the same dish family (found by the system after an exact search came back empty) and related dishes.
 * The kind comes from structured metadata on the saved/streamed tool call (`outcome`), never from parsing the reply. Chats saved before that metadata
 * existed fall back to the previous grouping (the last search, unlabelled), shown after the text. Cards come only from the saved snapshot (Phase 10.5.2).
 */
import { SearchX } from 'lucide-react'
import type { ToolCall } from '../../hooks/chatState'
import { Banner } from '../common/ui'
import type { ResultKind } from '../restaurants/Cards'
import { SnapshotMenuResults, SnapshotSearchResults, SnapshotUnavailable } from '../restaurants/SnapshotCards'

export type ResultBlock =
  | { kind: 'matches' | 'legacy' | 'alternative' | 'related'; call: ToolCall; label?: string }
  | { kind: 'none'; requested: string | null }
  | { kind: 'menu'; call: ToolCall }

const okSearches = (calls: ToolCall[]): ToolCall[] => calls.filter((c) => c.name === 'search_restaurants' && c.status === 'ok')
const last = <T,>(items: T[]): T | undefined => items[items.length - 1]

/** Pure: which blocks to draw, in order. */
export function planResults(calls: ToolCall[]): ResultBlock[] {
  const searches = okSearches(calls)
  const blocks: ResultBlock[] = []
  if (searches.some((c) => c.outcome)) {
    const primary = searches.filter((c) => c.outcome?.role === 'primary')
    const hit = last(primary.filter((c) => (c.outcome?.total ?? 0) > 0))
    const miss = last(primary.filter((c) => (c.outcome?.total ?? 0) === 0))
    const alternative = last(searches.filter((c) => c.outcome?.role === 'alternative' && (c.outcome.total ?? 0) > 0))
    const related = last(searches.filter((c) => c.outcome?.role === 'related' && (c.outcome.total ?? 0) > 0))
    if (hit) blocks.push({ kind: 'matches', call: hit })
    else if (miss) blocks.push({ kind: 'none', requested: miss.outcome?.requested ?? null })
    if (alternative) blocks.push({ kind: 'alternative', call: alternative, label: alternative.outcome?.label ?? undefined })
    if (related) blocks.push({ kind: 'related', call: related })
  } else {
    const only = last(searches)
    if (only) blocks.push({ kind: 'legacy', call: only })
  }
  const menu = last(calls.filter((c) => c.name === 'get_menu' && c.status === 'ok'))
  if (menu) blocks.push({ kind: 'menu', call: menu })
  return blocks
}

function Heading({ children, note }: { children: React.ReactNode; note?: string }) {
  return (
    <header>
      <h3 className="text-sm font-bold text-ink">{children}</h3>
      {note && <p className="text-xs text-muted">{note}</p>}
    </header>
  )
}

/** Cards are drawn ONLY from the saved snapshot of what was shown then (Phase 10.5.2); without one, a plain notice instead of today's results. */
function Cards({ call, kind }: { call: ToolCall; kind?: ResultKind }) {
  if (!call.snapshot) return <SnapshotUnavailable />
  return call.snapshot.kind === 'menu' ? <SnapshotMenuResults snapshot={call.snapshot} args={call.args} /> : <SnapshotSearchResults snapshot={call.snapshot} args={call.args} kind={kind} />
}

export function TurnResults({ calls }: { calls: ToolCall[] }) {
  const blocks = planResults(calls)
  if (blocks.length === 0) return null
  return (
    <div className="space-y-4" data-testid="turn-results">
      {blocks.map((b) => {
        switch (b.kind) {
          case 'none':
            return (
              <Banner key="none" tone="info" title="No exact matches found">
                <span className="inline-flex items-center gap-1.5"><SearchX className="size-4" aria-hidden="true" />{b.requested ? `Nothing matched “${b.requested}” with your current limits.` : 'Nothing matched your request with your current limits.'}</span>
              </Banner>
            )
          case 'matches':
            return <div key={b.call.id} className="space-y-2"><Heading>Matching dishes</Heading><Cards call={b.call} /></div>
          case 'legacy':
            return <Cards key={b.call.id} call={b.call} />
          case 'alternative':
            return (
              <div key={b.call.id} className="space-y-2" data-testid="alternative-results">
                <Heading note={b.call.outcome?.requested ? `Not exact matches for “${b.call.outcome.requested}”. Your diet, allergy, city and budget limits still apply.` : undefined}>
                  Alternative recommendations{b.label ? ` — ${b.label}` : ''}
                </Heading>
                <Cards call={b.call} kind="alternative" />
              </div>
            )
          case 'related':
            return (
              <div key={b.call.id} className="space-y-2" data-testid="related-results">
                <Heading note="Related to your request, not exact matches. Your limits still apply.">Related dishes</Heading>
                <Cards call={b.call} kind="related" />
              </div>
            )
          case 'menu':
            return <Cards key={b.call.id} call={b.call} />
        }
      })}
    </div>
  )
}
