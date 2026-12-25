/**
 * Drives one Genie conversation: sends messages, submits approvals, consumes the SSE stream and reconciles after anything unexpected.
 *
 * Safety rules implemented here:
 *  - A turn is NEVER retried automatically (it might already have changed the cart or placed an order). After an interruption the
 *    app refreshes authoritative state; the user may press "Check what happened", which re-asks the server about the SAME client_message_id
 *    (the server replays that turn's events instead of acting again).
 *  - Approvals go through POST /api/chat with the server-issued approval_id. The browser never calls place_order and never invents ids.
 *  - Order success is shown only from the server's `order_placed` event.
 */
import { useCallback, useEffect, useReducer, useRef, useState } from 'react'
import { ApiError } from '../api/client'
import { newClientMessageId, streamChat, type ChatRequestBody } from '../api/chatStream'
import { chatApi } from '../api/resources'
import { useCart } from '../context/CartContext'
import type { ChatStatus, ConversationView } from '../types/api'
import type { ChatEvent } from '../types/events'
import { MAX_MESSAGE_CHARS } from '../utils/constants'
import { chatReducer, initialChatState, type ChatItem } from './chatState'
import { shortTitle, useConversationRefs } from './useConversationRefs'

/** The exact phrase the backend answers deterministically with an order preview (no model call). */
export const CHECKOUT_MESSAGE = 'Checkout please.'

export type Degraded = null | 'quota' | 'busy' | 'unavailable'

const QUOTA_CODES = new Set(['LLM_QUOTA_EXHAUSTED'])
const BUSY_CODES = new Set(['LLM_RATE_LIMITED', 'LLM_QUEUE_FULL', 'LLM_TIMEOUT', 'LLM_UNAVAILABLE'])
const UNAVAILABLE_CODES = new Set(['GENIE_UNAVAILABLE', 'LLM_AUTH_ERROR', 'LLM_MODEL_UNAVAILABLE'])

let noticeCounter = 0
const noticeId = (): string => `notice-${Date.now()}-${noticeCounter++}`

export function conversationToItems(view: ConversationView): ChatItem[] {
  const items: ChatItem[] = view.messages.map((m, i): ChatItem =>
    m.role === 'user'
      ? { kind: 'user', id: `u-${view.conversation_id}-${i}`, text: m.text }
      : { kind: 'assistant', id: `a-${view.conversation_id}-${i}`, turnId: m.turn_id, text: m.text, streaming: false })
  if (view.pending) {
    items.push({
      kind: 'approval', id: `ap-${view.pending.approval_id}`, turnId: 'restored', stage: view.pending.stage, approvalId: view.pending.approval_id,
      total: view.pending.total, currency: view.pending.currency, expiresAt: view.pending.expires_at, status: 'active', cartVersion: null,
    })
  }
  return items
}

export function useChat(options: { userId: number; onOrderPlaced: () => void }) {
  const { userId, onOrderPlaced } = options
  const cart = useCart()
  const [state, dispatch] = useReducer(chatReducer, initialChatState)
  const [busy, setBusy] = useState(false)
  const [status, setStatus] = useState<ChatStatus | null>(null)
  const [degraded, setDegraded] = useState<Degraded>(null)
  const [canRecover, setCanRecover] = useState(false)
  const conversations = useConversationRefs(userId)

  const stateRef = useRef(state)
  // The newest cart version we know of, updated the instant a cart_updated event arrives (React state lags by a render).
  const cartVersionRef = useRef<number | null>(null)
  const cartRef = useRef(cart)
  const abortRef = useRef<AbortController | null>(null)
  const streamNo = useRef(0)
  const lastRun = useRef<{ body: ChatRequestBody; turnId: string | null; complete: boolean } | null>(null)
  const pendingTitle = useRef<string | null>(null)
  const onOrderPlacedRef = useRef(onOrderPlaced)
  useEffect(() => {
    stateRef.current = state
    cartRef.current = cart
    const known = cart.cart?.version ?? null
    if (known !== null) cartVersionRef.current = Math.max(cartVersionRef.current ?? known, known)
    onOrderPlacedRef.current = onOrderPlaced
  })

  const refreshStatus = useCallback(async () => {
    try {
      setStatus(await chatApi.status())
    } catch {
      /* status is advisory: keep the previous value */
    }
  }, [])

  useEffect(() => {
    void refreshStatus()
    return () => {
      streamNo.current += 1
      abortRef.current?.abort()
    }
  }, [refreshStatus])

  // A cart change (by Genie, a direct control, or another client) withdraws an approval that was based on the older cart.
  const version = cart.cart?.version ?? null
  useEffect(() => {
    dispatch({ type: 'cart_version_changed', version })
  }, [version])

  // Flip an approval to "expired" at the moment the server said it stops being valid. No countdown is invented.
  useEffect(() => {
    const times = state.items.filter((i) => i.kind === 'approval' && i.status === 'active' && i.expiresAt).map((i) => Date.parse((i as Extract<ChatItem, { kind: 'approval' }>).expiresAt ?? ''))
    const valid = times.filter((t) => Number.isFinite(t))
    if (!valid.length) return
    const wait = Math.max(0, Math.min(...valid) - Date.now()) + 50
    const timer = setTimeout(() => dispatch({ type: 'expire', now: Date.now() }), Math.min(wait, 2_147_000_000))
    return () => clearTimeout(timer)
  }, [state.items])

  const notice = useCallback((level: 'info' | 'warning' | 'error', text: string, code?: string) => {
    dispatch({ type: 'notice', id: noticeId(), level, text, code })
  }, [])

  const handleEvent = useCallback((event: ChatEvent) => {
    if (lastRun.current) lastRun.current.turnId = event.turn_id
    if (event.type === 'cart_updated' && event.data.cart.version !== null) cartVersionRef.current = Math.max(cartVersionRef.current ?? -1, event.data.cart.version)
    dispatch({ type: 'event', event, cartVersion: cartVersionRef.current })
    if (event.type === 'conversation_started' || (event.type === 'assistant_delta' && !stateRef.current.conversationId)) {
      conversations.upsert({ id: event.conversation_id, title: pendingTitle.current ?? undefined })
    }
    if (event.type === 'cart_updated') cartRef.current.applyServerCart(event.data.cart)
    if (event.type === 'order_placed') {
      cartRef.current.refresh().catch(() => undefined)
      onOrderPlacedRef.current()
    }
    if (event.type === 'error') {
      const code = event.data.error.code
      if (QUOTA_CODES.has(code)) setDegraded('quota')
      else if (BUSY_CODES.has(code)) setDegraded('busy')
      else if (UNAVAILABLE_CODES.has(code)) setDegraded('unavailable')
      void refreshStatus()
    } else if (event.type === 'assistant_delta' || event.type === 'usage') {
      setDegraded((d) => (d === 'busy' ? null : d))
    }
  }, [conversations, refreshStatus])

  const reconcile = useCallback(async (approvalId?: string) => {
    await cartRef.current.refresh()
    const id = stateRef.current.conversationId
    if (!id) return
    try {
      const view = await chatApi.conversation(id)
      if (approvalId) {
        if (view.pending?.approval_id === approvalId) dispatch({ type: 'approval_restored', approvalId })
        else dispatch({ type: 'approval_unknown', approvalId })
      }
    } catch {
      if (approvalId) dispatch({ type: 'approval_unknown', approvalId })
    }
  }, [])

  const explain = useCallback((error: unknown, body: ChatRequestBody) => {
    const approvalId = body.approval?.approval_id
    if (!(error instanceof ApiError)) return notice('error', 'Something unexpected went wrong. Your cart and orders are unchanged by this error.')
    if (approvalId) dispatch({ type: 'approval_restored', approvalId })
    switch (error.code) {
      case 'CONVERSATION_NOT_FOUND': {
        const id = body.conversation_id
        if (id) conversations.remove(id)
        dispatch({ type: 'reset' })
        return notice('warning', 'That conversation is no longer available (Genie keeps conversations in server memory only, so a server restart clears them). Your cart and orders are safe. Start a new chat to continue.', error.code)
      }
      case 'CONVERSATION_BUSY':
        return notice('warning', 'Genie is still working on your previous message. Please wait a moment.', error.code)
      case 'GENIE_UNAVAILABLE':
        setDegraded('unavailable')
        void refreshStatus()
        return notice('warning', 'Genie is not available right now. You can still use your cart and orders.', error.code)
      case 'TOO_MANY_CONVERSATIONS':
        return notice('warning', 'You have too many open conversations. Delete an old one from the list, then try again.', error.code)
      case 'NETWORK_ERROR':
        return notice('error', `${error.message} Nothing was sent twice: press “Check what happened” if you are unsure.`, error.code)
      default:
        return notice('error', error.message, error.code)
    }
  }, [conversations, notice, refreshStatus])

  const run = useCallback(async (body: ChatRequestBody) => {
    const mine = ++streamNo.current
    abortRef.current?.abort()
    const controller = new AbortController()
    abortRef.current = controller
    lastRun.current = { body, turnId: null, complete: false }
    setBusy(true)
    setCanRecover(false)
    let complete = false
    try {
      const outcome = await streamChat(body, (event) => {
        if (streamNo.current === mine) handleEvent(event)
      }, controller.signal)
      complete = outcome.complete
      if (lastRun.current) lastRun.current.complete = complete
      if (!complete && streamNo.current === mine) {
        notice('warning', 'The connection to Genie was interrupted. I did not retry anything, so nothing runs twice. Your cart below is up to date.')
        setCanRecover(true)
      }
    } catch (error) {
      if (streamNo.current !== mine) return
      if (error instanceof DOMException && error.name === 'AbortError') {
        notice('info', 'You stopped waiting. Genie may still finish what it had started; your cart and orders below show the real state.')
        setCanRecover(true)
      } else {
        explain(error, body)
      }
    } finally {
      if (streamNo.current === mine) {
        setBusy(false)
        abortRef.current = null
      }
    }
    if (streamNo.current === mine && !complete) await reconcile(body.approval?.approval_id)
  }, [explain, handleEvent, notice, reconcile])

  /** Start one turn. Returns whether it started, and a promise that settles when the turn has finished. Silent only for empty or over-long text. */
  const startTurn = useCallback((text: string): { sent: boolean; done: Promise<void> | null } => {
    const message = text.trim()
    if (!message || message.length > MAX_MESSAGE_CHARS || busy) return { sent: false, done: null }
    const body: ChatRequestBody = { conversation_id: stateRef.current.conversationId, message, client_message_id: newClientMessageId() }
    if (!body.conversation_id) pendingTitle.current = shortTitle(message)
    dispatch({ type: 'user_sent', id: `u-${body.client_message_id}`, text: message })
    return { sent: true, done: run(body) }
  }, [busy, run])

  const send = useCallback(async (text: string): Promise<boolean> => startTurn(text).sent, [startTurn])

  // ---- checkout -------------------------------------------------------------------------------------------------
  // One click is one checkout request. If Genie is still finishing a previous reply (the cart can change mid-reply, so the button is
  // visible before the turn ends), the click is QUEUED and sent once, automatically, as soon as that reply is done; the server accepts one
  // turn per conversation at a time. The ref makes rapid repeated clicks a no-op before React has re-rendered.
  const [checkoutState, setCheckoutState] = useState<'idle' | 'queued' | 'running'>('idle')
  const checkoutLock = useRef(false)
  const lastCheckoutClick = useRef({ at: 0, version: null as number | null })
  const requestCheckout = useCallback(() => {
    // A local server can answer in a few milliseconds, so a burst of clicks must not turn into several previews: a click within 1.5 s of the
    // previous one is ignored unless the cart changed in between (then it is a new, deliberate request).
    const version = cartRef.current.cart?.version ?? null
    const last = lastCheckoutClick.current
    if (checkoutLock.current || (Date.now() - last.at < 1500 && last.version === version)) return
    lastCheckoutClick.current = { at: Date.now(), version }
    checkoutLock.current = true
    setCheckoutState('queued')
  }, [])
  useEffect(() => {
    if (checkoutState !== 'queued' || busy) return
    const { sent, done } = startTurn(CHECKOUT_MESSAGE)
    const release = () => {
      checkoutLock.current = false
      setCheckoutState('idle')
    }
    if (!sent || !done) return release()
    setCheckoutState('running')
    void done.finally(release)
  }, [checkoutState, busy, startTurn])

  const decide = useCallback(async (approvalId: string, decision: 'approve' | 'reject') => {
    const card = stateRef.current.items.find((i) => i.kind === 'approval' && i.approvalId === approvalId)
    if (busy || !card || card.kind !== 'approval' || card.status !== 'active') return
    dispatch({ type: 'approval_submitting', approvalId, decision })
    void run({ conversation_id: stateRef.current.conversationId, message: '', client_message_id: newClientMessageId(), approval: { approval_id: approvalId, decision } })
  }, [busy, run])

  const stop = useCallback(() => abortRef.current?.abort(), [])

  /** Ask the server about the SAME turn again (same client_message_id): it replays what happened and never acts a second time. */
  const recover = useCallback(async () => {
    const last = lastRun.current
    if (!last || busy) return
    if (last.turnId) dispatch({ type: 'discard_turn', turnId: last.turnId })
    void run(last.body)
  }, [busy, run])

  const newConversation = useCallback(() => {
    streamNo.current += 1
    abortRef.current?.abort()
    abortRef.current = null
    setBusy(false)
    setCanRecover(false)
    pendingTitle.current = null
    checkoutLock.current = false
    setCheckoutState('idle')
    dispatch({ type: 'reset' })
    void cartRef.current.refresh()
  }, [])

  const openConversation = useCallback(async (id: string) => {
    streamNo.current += 1
    abortRef.current?.abort()
    setBusy(false)
    setCanRecover(false)
    try {
      const view = await chatApi.conversation(id)
      dispatch({ type: 'loaded', conversationId: view.conversation_id, items: conversationToItems(view) })
      conversations.upsert({ id })
    } catch (error) {
      if (error instanceof ApiError && error.status === 404) {
        conversations.remove(id)
        dispatch({ type: 'reset' })
        notice('warning', 'That conversation is no longer available. The server keeps conversations in memory only.')
      } else notice('error', 'Could not open that conversation.')
    }
  }, [conversations, notice])

  const deleteConversation = useCallback(async (id: string) => {
    try {
      await chatApi.remove(id)
    } catch {
      /* already gone is fine */
    }
    conversations.remove(id)
    if (stateRef.current.conversationId === id) newConversation()
  }, [conversations, newConversation])

  return { state, busy, status, degraded, canRecover, conversations: conversations.refs, send, checkoutState, requestCheckout, decide, stop, recover, newConversation, openConversation, deleteConversation, refreshStatus }
}
