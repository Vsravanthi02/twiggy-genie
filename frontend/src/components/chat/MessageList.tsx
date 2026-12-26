/** The transcript. Auto-scrolls to the newest message only while the user is already near the bottom; otherwise offers a "Jump to latest" button. */
import { ArrowDown } from 'lucide-react'
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import type { ChatItem, ChatState } from '../../hooks/chatState'
import { Banner } from '../common/ui'
import { Markdown } from '../common/Markdown'
import { ApprovalCard } from './ApprovalCard'
import { ConversationScopeContext } from './conversationScope'
import { OrderPlacedCard } from './OrderPlacedCard'
import { ToolTrace } from './ToolTrace'
import { TurnResults } from './TurnResults'

/** Only the trace here: the result cards are drawn after the assistant's explanation of the same turn (see TurnResults). */
function ToolsItem({ item, usage }: { item: Extract<ChatItem, { kind: 'tools' }>; usage: ChatState['usageByTurn'][string] | undefined }) {
  return <ToolTrace calls={item.calls} usage={usage} />
}

export function MessageList({ state, onDecide, busy }: { state: ChatState; onDecide: (id: string, d: 'approve' | 'reject') => void; busy: boolean }) {
  const scroller = useRef<HTMLDivElement>(null)
  const pinned = useRef(true)
  const [away, setAway] = useState(false)

  // every finished turn may have added a chat restriction (an allergy), so it starts a fresh eligibility check for the cards of this chat
  const finished = state.items.filter((i) => i.kind === 'assistant' && !i.streaming).length
  const scope = useMemo(() => ({ conversationId: state.conversationId, revision: finished }), [state.conversationId, finished])

  const onScroll = useCallback(() => {
    const el = scroller.current
    if (!el) return
    const near = el.scrollHeight - el.scrollTop - el.clientHeight < 120
    pinned.current = near
    setAway(!near)
  }, [])

  const toBottom = useCallback(() => {
    const el = scroller.current
    if (el) el.scrollTo({ top: el.scrollHeight, behavior: window.matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth' })
  }, [])

  useEffect(() => {
    if (pinned.current) {
      const el = scroller.current
      if (el) el.scrollTop = el.scrollHeight
    }
  }, [state.items])

  return (
    <ConversationScopeContext.Provider value={scope}>
    <div className="relative min-h-0 flex-1">
      <div ref={scroller} onScroll={onScroll} role="log" aria-label="Conversation with Genie" aria-live="polite" aria-relevant="additions" className="h-full overflow-y-auto px-3 py-4">
        <div className="mx-auto flex max-w-3xl flex-col gap-3.5">
          {state.items.map((item) => {
            const toolsOfTurn = (turnId: string) => state.items.find((x): x is Extract<ChatItem, { kind: 'tools' }> => x.kind === 'tools' && x.turnId === turnId)
            switch (item.kind) {
              case 'user':
                return <div key={item.id} className="flex justify-end"><p className="max-w-[85%] whitespace-pre-wrap break-words rounded-2xl rounded-br-md bg-brand-500 px-3.5 py-2 text-ink">{item.text}</p></div>
              case 'assistant':
                return (
                  <div key={item.id} className="space-y-3">
                    <div className="flex"><div className="max-w-[92%] rounded-2xl rounded-bl-md border border-line bg-white px-3.5 py-2.5"><Markdown text={item.text} /></div></div>
                    {item.complete && !item.streaming && toolsOfTurn(item.turnId) && <TurnResults calls={toolsOfTurn(item.turnId)!.calls} />}
                  </div>
                )
              case 'tools':
                return <ToolsItem key={item.id} item={item} usage={state.usageByTurn[item.turnId]} />
              case 'approval':
                return <ApprovalCard key={item.id} approval={item} onDecide={onDecide} disabled={busy} />
              case 'order':
                return <OrderPlacedCard key={item.id} order={item.order} />
              case 'notice':
                return <Banner key={item.id} tone={item.level === 'error' ? 'error' : item.level === 'warning' ? 'warning' : 'info'}>{item.text}</Banner>
            }
          })}
          {busy && <p role="status" className="px-1 text-sm text-muted">Genie is working…</p>}
        </div>
      </div>
      {away && (
        <button type="button" onClick={toBottom} className="absolute bottom-3 left-1/2 inline-flex -translate-x-1/2 items-center gap-1.5 rounded-full border border-line bg-white px-3 py-1.5 text-sm font-medium shadow">
          <ArrowDown className="size-4" aria-hidden="true" />Jump to latest
        </button>
      )}
    </div>
    </ConversationScopeContext.Provider>
  )
}
