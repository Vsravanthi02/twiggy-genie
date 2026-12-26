/**
 * The sidebar's list of conversations. The BACKEND is the source of truth: after authentication the list is loaded from GET /api/chat/conversations
 * (the caller's own conversations, most recent first). A temporary failure (offline, cold start, HTTP 500, timeout) NEVER removes entries that were
 * already loaded: the list is kept and a retry is offered. Only a genuine "gone" answer for a specific conversation removes it (see useChat).
 * Old browser-only entries from before conversations were saved are shown separately as "messages unavailable" and can be dismissed.
 */
import { useCallback, useEffect, useRef, useState } from 'react'
import { ApiError } from '../api/client'
import { chatApi } from '../api/resources'
import type { ConversationSummary } from '../types/api'
import { loadLegacyRefs, removeLegacyRef, type ConversationRef } from './useConversationRefs'

export type ListStatus = 'loading' | 'ready' | 'error'
export type ListError = 'network' | 'server' | null

export function useConversationList(userId: number) {
  const [items, setItems] = useState<ConversationSummary[]>([])
  const [status, setStatus] = useState<ListStatus>('loading')
  const [error, setError] = useState<ListError>(null)
  const [stale, setStale] = useState<ConversationRef[]>([])
  const loadedOnce = useRef(false)
  const seq = useRef(0)

  const refresh = useCallback(async () => {
    const mine = ++seq.current
    try {
      const data = await chatApi.list()
      if (seq.current !== mine) return
      setItems(data.conversations)
      const known = new Set(data.conversations.map((c) => c.conversation_id))
      setStale(loadLegacyRefs(userId).filter((r) => !known.has(r.id)))
      loadedOnce.current = true
      setStatus('ready')
      setError(null)
    } catch (e) {
      if (seq.current !== mine) return
      // Authentication problems are handled globally (the session ends). Anything else keeps what we already have on screen.
      if (e instanceof ApiError && e.status === 401) return
      setError(e instanceof ApiError && e.code === 'NETWORK_ERROR' ? 'network' : 'server')
      setStatus(loadedOnce.current ? 'ready' : 'error')
    }
  }, [userId])

  useEffect(() => {
    void refresh()
    return () => {
      seq.current += 1
    }
  }, [refresh])

  const dismissStale = useCallback((id: string) => {
    removeLegacyRef(userId, id)
    setStale((cur) => cur.filter((r) => r.id !== id))
  }, [userId])

  const removeLocally = useCallback((id: string) => setItems((cur) => cur.filter((c) => c.conversation_id !== id)), [])

  return { items, status, error, stale, refresh, dismissStale, removeLocally }
}
