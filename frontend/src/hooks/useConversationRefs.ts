/**
 * LEGACY. Before conversations were saved on the server (Phase 8.6) the sidebar kept lightweight, user-scoped references (id and title) in this browser's
 * localStorage while the messages lived only in server memory. Those messages are gone; the titles may still be here. They are read ONLY to show a
 * "messages unavailable" entry the user can dismiss; nothing new is written to localStorage, and the server's list is the source of truth.
 */
export interface ConversationRef {
  id: string
  title: string
  updatedAt: number
}

const keyFor = (userId: number): string => `tg.conversations.${userId}`

export function loadLegacyRefs(userId: number): ConversationRef[] {
  try {
    const raw = localStorage.getItem(keyFor(userId))
    const parsed: unknown = raw ? JSON.parse(raw) : []
    if (!Array.isArray(parsed)) return []
    return parsed.filter((r): r is ConversationRef => typeof r?.id === 'string' && typeof r?.title === 'string' && typeof r?.updatedAt === 'number')
  } catch {
    return []
  }
}

export function removeLegacyRef(userId: number, id: string): void {
  try {
    const rest = loadLegacyRefs(userId).filter((r) => r.id !== id)
    if (rest.length) localStorage.setItem(keyFor(userId), JSON.stringify(rest))
    else localStorage.removeItem(keyFor(userId))
  } catch {
    /* storage unavailable: nothing to clean */
  }
}
