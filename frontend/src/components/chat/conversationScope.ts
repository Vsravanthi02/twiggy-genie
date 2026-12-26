/**
 * Phase 10.5.3: which Genie conversation the cards being drawn belong to. Result cards and their Add buttons send this id so the SERVER applies the
 * allergies stated in that chat (it reads them from the user's own conversation; nothing here can weaken them). `revision` changes whenever a turn of
 * the conversation finishes, since a turn can add a restriction, so earlier eligibility answers stop counting.
 */
import { createContext, useContext } from 'react'

export interface ConversationScope {
  conversationId: string | null
  revision: number
}

export const ConversationScopeContext = createContext<ConversationScope>({ conversationId: null, revision: 0 })

export const useConversationScope = (): ConversationScope => useContext(ConversationScopeContext)
