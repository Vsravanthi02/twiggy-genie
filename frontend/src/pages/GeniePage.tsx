/** The main screen: conversations | chat | live cart on desktop; drawers and a bottom sheet below 1024px. */
import { History, MessageSquarePlus, ShoppingBag, ShieldCheck, Trash2 } from 'lucide-react'
import { useEffect, useState } from 'react'
import { Composer } from '../components/chat/Composer'
import { MessageList } from '../components/chat/MessageList'
import { Welcome } from '../components/chat/Welcome'
import { FRIENDLY_ERRORS } from '../components/chat/toolLabels'
import { Dialog } from '../components/common/Dialog'
import { Badge, Banner, Button } from '../components/common/ui'
import { CartPanel } from '../components/orders/CartPanel'
import { useAuth } from '../context/AuthContext'
import { useCart } from '../context/CartContext'
import { useChat } from '../hooks/useChat'
import { useConversationList } from '../hooks/useConversationList'
import { allergenLabel, dietLabel } from '../utils/constants'
import { formatINR } from '../utils/currency'

function Restrictions() {
  const { user } = useAuth()
  if (!user) return null
  return (
    <p aria-label="Your active food restrictions" className="flex flex-wrap items-center gap-1.5 border-b border-line bg-white px-3 py-1.5 text-xs">
      <ShieldCheck className="size-4 text-success" aria-hidden="true" />
      <span className="font-medium">Always applied:</span>
      <Badge tone="success">{dietLabel(user.diet)}</Badge>
      {user.allergens.length > 0 ? user.allergens.map((a) => <Badge key={a} tone="warning">No {allergenLabel(a)}</Badge>) : <span className="text-muted">no allergies set</span>}
      {user.default_budget && <Badge>Budget {formatINR(user.default_budget)}</Badge>}
    </p>
  )
}

function whenLabel(iso: string): string {
  const t = new Date(iso)
  if (Number.isNaN(t.getTime())) return ''
  const sameDay = t.toDateString() === new Date().toDateString()
  return sameDay ? `Today ${t.toLocaleTimeString('en-IN', { hour: '2-digit', minute: '2-digit' })}` : t.toLocaleDateString('en-IN', { day: 'numeric', month: 'short' })
}

export function GeniePage() {
  const { user } = useAuth()
  const cart = useCart()
  const list = useConversationList(user?.id ?? 0)
  const chat = useChat({ userId: user?.id ?? 0, onOrderPlaced: () => undefined, onConversationsChanged: () => void list.refresh(), onConversationGone: (id) => { list.removeLocally(id); void list.refresh() } })
  const [cartOpen, setCartOpen] = useState(false)
  const [listOpen, setListOpen] = useState(false)
  const items = chat.state.items
  const unavailable = chat.status !== null && !chat.status.available
  const quota = chat.degraded === 'quota'
  const itemCount = cart.cart?.item_count ?? 0

  const conversationList = (
    <nav aria-label="Conversations" className="flex h-full flex-col gap-2 p-3">
      <Button variant="secondary" onClick={() => { chat.newConversation(); setListOpen(false) }}><MessageSquarePlus className="size-4" aria-hidden="true" />New chat</Button>
      {list.status === 'error' && (
        <Banner tone="warning" action={<button type="button" onClick={() => void list.refresh()} className="shrink-0 text-sm font-semibold underline">Retry</button>}>
          {list.error === 'network' ? 'Could not reach the server to load your chats.' : 'The server had a problem loading your chats.'} They are saved.
        </Banner>
      )}
      <div className="min-h-0 flex-1 space-y-2 overflow-y-auto">
        {list.status === 'loading' && <p role="status" className="px-2 text-sm text-muted">Loading your chats…</p>}
        {list.status === 'ready' && list.error && (
          <p role="status" className="px-2 text-xs text-warning">Could not refresh the list just now; showing what was loaded. <button type="button" className="font-semibold underline" onClick={() => void list.refresh()}>Retry</button></p>
        )}
        {list.status === 'ready' && !list.error && list.items.length === 0 && list.stale.length === 0 && <p className="px-2 text-sm text-muted">No saved chats yet. Ask Genie for something to eat.</p>}
        <ul className="space-y-1" aria-label="Saved chats">
          {list.items.map((c) => (
            <li key={c.conversation_id} className="flex items-center gap-1">
              <button type="button" onClick={() => { void chat.openConversation(c.conversation_id); setListOpen(false) }} aria-current={chat.state.conversationId === c.conversation_id ? 'true' : undefined}
                className={`min-w-0 flex-1 rounded-lg px-2.5 py-1.5 text-left text-sm hover:bg-brand-100 ${chat.state.conversationId === c.conversation_id ? 'bg-brand-100 font-semibold' : ''}`}>
                <span className="block truncate">{c.title}</span>
                <span className="block text-xs font-normal text-muted">{whenLabel(c.updated_at)}</span>
              </button>
              <button type="button" aria-label={`Delete conversation ${c.title}`} onClick={() => void chat.deleteConversation(c.conversation_id)} className="flex size-8 shrink-0 items-center justify-center rounded-lg text-muted hover:bg-red-50 hover:text-danger"><Trash2 className="size-4" aria-hidden="true" /></button>
            </li>
          ))}
        </ul>
        {list.stale.length > 0 && (
          <section aria-label="Chats whose messages are unavailable" className="rounded-lg border border-dashed border-line p-2">
            <h3 className="text-xs font-semibold text-muted">Earlier chats (messages unavailable)</h3>
            <p className="mt-0.5 text-xs text-muted">These titles were only remembered in this browser; the messages were lost before chats were saved and cannot be recovered.</p>
            <ul className="mt-1 space-y-1">
              {list.stale.map((r) => (
                <li key={r.id} className="flex items-center gap-1 text-sm">
                  <span className="min-w-0 flex-1 truncate text-muted">{r.title}</span>
                  <button type="button" aria-label={`Dismiss unavailable chat ${r.title}`} onClick={() => list.dismissStale(r.id)} className="shrink-0 rounded px-1.5 text-xs font-medium text-muted underline">Dismiss</button>
                </li>
              ))}
            </ul>
          </section>
        )}
      </div>
      <p className="text-xs text-muted">Your chats are saved to your account, so they are still here after a refresh, a restart or signing in again. Deleting a chat never removes your cart or orders. To keep the list manageable, once you pass the saved-chat limit (100 by default) your oldest chats are deleted automatically.</p>
    </nav>
  )

  const checkout = chat.requestCheckout
  // On small screens the cart sheet stays open (showing "Preparing…") until the request is actually sent, then closes so the preview is visible.
  const { checkoutState } = chat
  useEffect(() => {
    if (checkoutState === 'running') setCartOpen(false)
  }, [checkoutState])

  return (
    <div className="flex min-h-0 flex-1">
      <aside className="hidden w-64 shrink-0 border-r border-line bg-white lg:block">{conversationList}</aside>

      <section aria-label="Chat" className="flex min-w-0 flex-1 flex-col">
        <Restrictions />
        <div className="flex items-center gap-2 border-b border-line bg-white px-3 py-1.5 lg:hidden">
          <button type="button" onClick={() => setListOpen(true)} className="inline-flex items-center gap-1.5 text-sm font-medium"><History className="size-4" aria-hidden="true" />Chats</button>
        </div>
        {(quota || chat.degraded === 'unavailable' || unavailable) && (
          <Banner tone="warning" className="m-3 mb-0" title={quota ? 'Daily free AI limit reached' : 'Genie is unavailable'}>
            {quota ? FRIENDLY_ERRORS.LLM_QUOTA_EXHAUSTED : 'Genie is not available right now. You can still manage your cart, check out and track orders.'}
          </Banner>
        )}
        {items.length === 0 ? (
          <div className="min-h-0 flex-1 overflow-y-auto"><Welcome city={user?.city ?? null} onPick={(t) => void chat.send(t)} disabled={chat.busy || quota || unavailable} /></div>
        ) : (
          <MessageList state={chat.state} onDecide={(id, d) => void chat.decide(id, d)} busy={chat.busy} />
        )}
        {chat.canRecover && !chat.busy && (
          <div className="px-3 pb-2"><Button variant="secondary" onClick={() => void chat.recover()}>Check what happened</Button></div>
        )}
        <Composer busy={chat.busy} onSend={chat.send} onStop={chat.stop} />
      </section>

      <aside aria-label="Cart" className="hidden w-80 shrink-0 overflow-y-auto border-l border-line bg-white lg:block">
        <CartPanel onCheckout={checkout} checkoutState={chat.checkoutState} />
      </aside>

      {!cartOpen && <button type="button" onClick={() => setCartOpen(true)} className="fixed bottom-24 right-3 z-20 inline-flex items-center gap-2 rounded-full bg-ink px-4 py-2.5 text-sm font-semibold text-white shadow-lg lg:hidden">
        <ShoppingBag className="size-4" aria-hidden="true" />Cart{itemCount > 0 ? ` · ${itemCount}` : ''}{cart.cart && itemCount > 0 ? ` · ${formatINR(cart.cart.total)}` : ''}
      </button>}
      <Dialog open={cartOpen} onClose={() => setCartOpen(false)} title="Your cart" side="bottom"><CartPanel onCheckout={checkout} checkoutState={chat.checkoutState} /></Dialog>
      <Dialog open={listOpen} onClose={() => setListOpen(false)} title="Conversations" side="left">{conversationList}</Dialog>
    </div>
  )
}
