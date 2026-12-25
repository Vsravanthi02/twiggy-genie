import { afterEach, describe, expect, it, vi } from 'vitest'
import { ApiError, request, setAuthToken, setUnauthorizedHandler, toApiError } from './client'

afterEach(() => {
  vi.unstubAllGlobals()
  setAuthToken(null)
  setUnauthorizedHandler(null)
})
const json = (status: number, b: unknown) => new Response(JSON.stringify(b), { status, headers: { 'Content-Type': 'application/json' } })

describe('api client', () => {
  it('parses the three backend error shapes', () => {
    expect(toApiError(409, { detail: { code: 'X', message: 'm', details: {} } })).toMatchObject({ code: 'X', message: 'm' })
    expect(toApiError(401, { detail: 'Could not validate credentials' }).message).toContain('credentials')
    const v = toApiError(422, { detail: [{ loc: ['body', 'email'], msg: 'bad email', type: 'x' }] })
    expect(v.fields.email).toBeTruthy()
  })
  it('attaches the token and calls the unauthorized handler on 401 with a token', async () => {
    const h = vi.fn()
    setUnauthorizedHandler(h)
    setAuthToken('t')
    const f = vi.fn().mockResolvedValue(json(401, { detail: 'nope' }))
    vi.stubGlobal('fetch', f)
    await expect(request('/api/cart')).rejects.toBeInstanceOf(ApiError)
    expect(h).toHaveBeenCalledTimes(1)
    expect(((f.mock.calls[0] as [string, RequestInit])[1].headers as Record<string, string>).Authorization).toBe('Bearer t')
  })
  it('does not treat a failed login (no token) as session expiry', async () => {
    const h = vi.fn()
    setUnauthorizedHandler(h)
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(json(401, { detail: 'Incorrect email or password' })))
    await expect(request('/api/auth/login', { method: 'POST', body: {} })).rejects.toBeInstanceOf(ApiError)
    expect(h).not.toHaveBeenCalled()
  })
  it('maps a network failure to NETWORK_ERROR', async () => {
    vi.stubGlobal('fetch', vi.fn().mockRejectedValue(new TypeError('x')))
    await expect(request('/api/cart')).rejects.toMatchObject({ code: 'NETWORK_ERROR' })
  })
})
