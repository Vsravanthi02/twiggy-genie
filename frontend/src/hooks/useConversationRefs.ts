/**
 * The backend has no "list my conversations" endpoint and keeps conversations in process memory only, so the sidebar keeps lightweight,
 * USER-SCOPED references (id and a short title) in localStorage and always fetches the real content from the server. A reference whose
 * conversation the server no longer has is dropped; nothing here claims history is durable.
 */
import { useCallback, useState } from 'react'

export interface ConversationRef {
  id: string
  title: string
  updatedAt: number
}

const MAX_REFS = 20
const keyFor = (userId: number): string => `tg.conversations.${userId}`

function load(userId: number): ConversationRef[] {
  try {
    const raw = localStorage.getItem(keyFor(userId))
    const parsed: unknown = raw ? JSON.parse(raw) : []
    if (!Array.isArray(parsed)) return []
    return parsed.filter((r): r is ConversationRef => typeof r?.id === 'string' && typeof r?.title === 'string' && typeof r?.updatedAt === 'number').slice(0, MAX_REFS)
  } catch {
    return []
  }
}

function save(userId: number, refs: ConversationRef[]): void {
  try {
    localStorage.setItem(keyFor(userId), JSON.stringify(refs.slice(0, MAX_REFS)))
  } catch {
    /* storage unavailable: the list just won't persist */
  }
}

export function useConversationRefs(userId: number) {
  const [refs, setRefs] = useState<ConversationRef[]>(() => load(userId))

  const upsert = useCallback((ref: { id: string; title?: string }) => {
    setRefs((current) => {
      const existing = current.find((r) => r.id === ref.id)
      const next = [{ id: ref.id, title: ref.title ?? existing?.title ?? 'New conversation', updatedAt: Date.now() }, ...current.filter((r) => r.id !== ref.id)]
      save(userId, next)
      return next.slice(0, MAX_REFS)
    })
  }, [userId])

  const remove = useCallback((id: string) => {
    setRefs((current) => {
      const next = current.filter((r) => r.id !== id)
      save(userId, next)
      return next
    })
  }, [userId])

  return { refs, upsert, remove }
}

export function shortTitle(text: string): string {
  const t = text.replace(/\s+/g, ' ').trim()
  return t.length > 42 ? `${t.slice(0, 41)}…` : t || 'New conversation'
}
