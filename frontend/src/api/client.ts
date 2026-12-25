/**
 * The single place that talks HTTP to the backend. It adds the Bearer token, normalises every error shape the backend can return into
 * one ApiError, and reports a 401 so the app can end the session. It never logs a token, a request body or a response body.
 */
const BASE = (import.meta.env.VITE_API_BASE_URL as string | undefined)?.replace(/\/+$/, '') ?? ''

let token: string | null = null
let onUnauthorized: (() => void) | null = null

export const setAuthToken = (value: string | null): void => {
  token = value
}
export const getAuthToken = (): string | null => token
export const setUnauthorizedHandler = (handler: (() => void) | null): void => {
  onUnauthorized = handler
}
export const apiUrl = (path: string): string => `${BASE}${path}`

export class ApiError extends Error {
  readonly status: number
  readonly code: string
  readonly details: Record<string, unknown>
  /** Field-level problems from a 422, keyed by the request field name (for example "email"). */
  readonly fields: Record<string, string>

  constructor(status: number, code: string, message: string, details: Record<string, unknown> = {}, fields: Record<string, string> = {}) {
    super(message)
    this.name = 'ApiError'
    this.status = status
    this.code = code
    this.details = details
    this.fields = fields
  }
}

/** Turn whatever the backend sent into an ApiError: {"detail": {code,message,details}} | {"detail": "text"} | {"detail": [validation...]}. */
export function toApiError(status: number, body: unknown): ApiError {
  const detail = typeof body === 'object' && body !== null ? (body as { detail?: unknown }).detail : undefined
  if (Array.isArray(detail)) {
    const fields: Record<string, string> = {}
    for (const item of detail) {
      if (typeof item === 'object' && item !== null) {
        const { loc, msg } = item as { loc?: unknown; msg?: unknown }
        const key = Array.isArray(loc) ? String(loc[loc.length - 1] ?? '') : ''
        if (key && typeof msg === 'string' && !(key in fields)) fields[key] = msg.replace(/^Value error, /, '')
      }
    }
    const first = Object.values(fields)[0]
    return new ApiError(status, 'VALIDATION_ERROR', first ?? 'Please check the highlighted fields.', {}, fields)
  }
  if (typeof detail === 'object' && detail !== null) {
    const d = detail as { code?: unknown; message?: unknown; details?: unknown }
    return new ApiError(status, typeof d.code === 'string' ? d.code : `HTTP_${status}`, typeof d.message === 'string' ? d.message : 'Something went wrong.',
      typeof d.details === 'object' && d.details !== null ? (d.details as Record<string, unknown>) : {})
  }
  if (typeof detail === 'string') return new ApiError(status, status === 401 ? 'UNAUTHENTICATED' : `HTTP_${status}`, detail)
  return new ApiError(status, `HTTP_${status}`, status >= 500 ? 'The server had a problem. Please try again.' : 'The request could not be completed.')
}

export interface RequestOptions {
  method?: 'GET' | 'POST' | 'PATCH' | 'DELETE'
  body?: unknown
  signal?: AbortSignal
  /** Query parameters; arrays become repeated keys, null/undefined are skipped. */
  query?: Record<string, string | number | boolean | string[] | null | undefined>
}

export function buildQuery(query: RequestOptions['query']): string {
  if (!query) return ''
  const params = new URLSearchParams()
  for (const [key, value] of Object.entries(query)) {
    if (value === null || value === undefined) continue
    if (Array.isArray(value)) value.forEach((v) => params.append(key, v))
    else params.append(key, String(value))
  }
  const text = params.toString()
  return text ? `?${text}` : ''
}

export async function request<T>(path: string, options: RequestOptions = {}): Promise<T> {
  const headers: Record<string, string> = { Accept: 'application/json' }
  if (options.body !== undefined) headers['Content-Type'] = 'application/json'
  const hadToken = token !== null
  if (token) headers.Authorization = `Bearer ${token}`
  let response: Response
  try {
    response = await fetch(apiUrl(path + buildQuery(options.query)), {
      method: options.method ?? 'GET',
      headers,
      body: options.body === undefined ? undefined : JSON.stringify(options.body),
      signal: options.signal,
    })
  } catch (error) {
    if (error instanceof DOMException && error.name === 'AbortError') throw error
    throw new ApiError(0, 'NETWORK_ERROR', 'Could not reach the server. Check your connection and try again.')
  }
  if (response.status === 204) return undefined as T
  const parsed: unknown = await response.json().catch(() => null)
  if (!response.ok) {
    if (response.status === 401 && hadToken) onUnauthorized?.()
    throw toApiError(response.status, parsed)
  }
  return parsed as T
}
