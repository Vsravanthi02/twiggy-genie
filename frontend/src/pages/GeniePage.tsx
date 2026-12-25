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

export function GeniePage() {
  const { user } = useAuth()
  const cart = useCart()
  const chat = useChat({ userId: user?.id ?? 0, onOrderPlaced: () => undefined })
  const [cartOpen, setCartOpen] = useState(false)
  const [listOpen, setListOpen] = useState(false)
  const items = chat.state.items
  const unavailable = chat.status !== null && !chat.status.available
  const quota = chat.degraded === 'quota'
  const itemCount = cart.cart?.item_count ?? 0

  const conversationList = (
    <nav aria-label="Conversations" className="flex h-full flex-col gap-2 p-3">
      <Button variant="secondary" onClick={() => { chat.newConversation(); setListOpen(false) }}><MessageSquarePlus className="size-4" aria-hidden="true" />New chat</Button>
      <ul className="min-h-0 flex-1 space-y-1 overflow-y-auto">
        {chat.conversations.map((c) => (
          <li key={c.id} className="flex items-center gap-1">
            <button type="button" onClick={() => { void chat.openConversation(c.id); setListOpen(false) }} aria-current={chat.state.conversationId === c.id ? 'true' : undefined}
              className={`min-w-0 flex-1 truncate rounded-lg px-2.5 py-2 text-left text-sm hover:bg-brand-100 ${chat.state.conversationId === c.id ? 'bg-brand-100 font-semibold' : ''}`}>{c.title}</button>
            <button type="button" aria-label={`Delete conversation ${c.title}`} onClick={() => void chat.deleteConversation(c.id)} className="flex size-8 shrink-0 items-center justify-center rounded-lg text-muted hover:bg-red-50 hover:text-danger"><Trash2 className="size-4" aria-hidden="true" /></button>
          </li>
        ))}
      </ul>
      <p className="text-xs text-muted">Genie keeps chats in server memory only, so they can disappear if the server restarts. Your cart and orders are stored safely.</p>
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
