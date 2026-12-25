/** The transcript. Auto-scrolls to the newest message only while the user is already near the bottom; otherwise offers a "Jump to latest" button. */
import { ArrowDown } from 'lucide-react'
import { useCallback, useEffect, useRef, useState } from 'react'
import type { ChatItem, ChatState } from '../../hooks/chatState'
import { Banner } from '../common/ui'
import { Markdown } from '../common/Markdown'
import { MenuResults, SearchResults } from '../restaurants/Cards'
import { ApprovalCard } from './ApprovalCard'
import { OrderPlacedCard } from './OrderPlacedCard'
import { ToolTrace } from './ToolTrace'

function ToolsItem({ item, usage }: { item: Extract<ChatItem, { kind: 'tools' }>; usage: ChatState['usageByTurn'][string] | undefined }) {
  const search = item.calls.filter((c) => c.name === 'search_restaurants' && c.status === 'ok')
  const menus = item.calls.filter((c) => c.name === 'get_menu' && c.status === 'ok')
  return (
    <div className="space-y-2.5">
      <ToolTrace calls={item.calls} usage={usage} />
      {search.slice(-1).map((c) => <SearchResults key={c.id} args={c.args} />)}
      {menus.slice(-1).map((c) => <MenuResults key={c.id} args={c.args} />)}
    </div>
  )
}

export function MessageList({ state, onDecide, busy }: { state: ChatState; onDecide: (id: string, d: 'approve' | 'reject') => void; busy: boolean }) {
  const scroller = useRef<HTMLDivElement>(null)
  const pinned = useRef(true)
  const [away, setAway] = useState(false)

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
    <div className="relative min-h-0 flex-1">
      <div ref={scroller} onScroll={onScroll} role="log" aria-label="Conversation with Genie" aria-live="polite" aria-relevant="additions" className="h-full overflow-y-auto px-3 py-4">
        <div className="mx-auto flex max-w-3xl flex-col gap-3.5">
          {state.items.map((item) => {
            switch (item.kind) {
              case 'user':
                return <div key={item.id} className="flex justify-end"><p className="max-w-[85%] whitespace-pre-wrap break-words rounded-2xl rounded-br-md bg-brand-500 px-3.5 py-2 text-ink">{item.text}</p></div>
              case 'assistant':
                return (
                  <div key={item.id} className="flex"><div className="max-w-[92%] rounded-2xl rounded-bl-md border border-line bg-white px-3.5 py-2.5"><Markdown text={item.text} /></div></div>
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
  )
}
