/**
 * POST /api/chat as an authenticated Server-Sent Events stream, consumed with fetch (so the Bearer token travels in a header, never in a URL).
 *
 * Contract checked against the backend: the response is text/event-stream for HTTP 200; any other status is a normal JSON error
 * {"detail": {...}} raised BEFORE the stream starts. The stream ends with a `done` event; if it ends without one, or the connection
 * drops, the caller is told (`complete: false`) so it can reconcile instead of guessing. Nothing here retries.
 */
import type { ChatEvent } from '../types/events'
import { KNOWN_EVENT_TYPES } from '../types/events'
import { ApiError, apiUrl, getAuthToken, toApiError } from './client'
import { readSse } from './sse'

export interface ChatRequestBody {
  conversation_id: string | null
  message: string
  client_message_id: string
  approval?: { approval_id: string; decision: 'approve' | 'reject' } | null
}

export interface StreamOutcome {
  /** True only if the server's terminal `done` event arrived. */
  complete: boolean
  /** Number of data frames that could not be understood (malformed JSON or unknown event type). */
  ignored: number
}

const KNOWN = new Set<string>(KNOWN_EVENT_TYPES)

export function parseChatEvent(data: string): ChatEvent | null {
  try {
    const value: unknown = JSON.parse(data)
    if (typeof value !== 'object' || value === null) return null
    const e = value as Partial<ChatEvent>
    if (typeof e.type !== 'string' || !KNOWN.has(e.type) || typeof e.data !== 'object' || e.data === null || typeof e.seq !== 'number') return null
    return e as ChatEvent
  } catch {
    return null
  }
}

export async function streamChat(body: ChatRequestBody, onEvent: (event: ChatEvent) => void, signal: AbortSignal): Promise<StreamOutcome> {
  const token = getAuthToken()
  let response: Response
  try {
    response = await fetch(apiUrl('/api/chat'), {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', Accept: 'text/event-stream', ...(token ? { Authorization: `Bearer ${token}` } : {}) },
      body: JSON.stringify(body),
      signal,
    })
  } catch (error) {
    if (error instanceof DOMException && error.name === 'AbortError') throw error
    throw new ApiError(0, 'NETWORK_ERROR', 'Could not reach the server. Check your connection and try again.')
  }
  if (!response.ok || !response.body) {
    const parsed: unknown = await response.json().catch(() => null)
    throw toApiError(response.status, parsed)
  }
  let complete = false
  let ignored = 0
  try {
    for await (const raw of readSse(response.body)) {
      const event = parseChatEvent(raw.data)
      if (!event) {
        ignored += 1
        continue
      }
      onEvent(event)
      if (event.type === 'done') complete = true
    }
  } catch (error) {
    if (error instanceof DOMException && error.name === 'AbortError') throw error
    return { complete: false, ignored } // the connection dropped mid-stream: the caller reconciles from authoritative state
  }
  return { complete, ignored }
}

/** A unique id for one intentional user turn. Reuse it ONLY to ask the server to replay that same turn. */
export function newClientMessageId(): string {
  const bytes = new Uint8Array(12)
  crypto.getRandomValues(bytes)
  return 'm_' + Array.from(bytes, (b) => b.toString(16).padStart(2, '0')).join('')
}
