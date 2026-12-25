import { afterEach, describe, expect, it, vi } from 'vitest'
import { bytes, streamOf } from '../test/helpers'
import { ApiError, setAuthToken } from './client'
import { newClientMessageId, parseChatEvent, streamChat } from './chatStream'

const body = { conversation_id: null, message: 'hi', client_message_id: 'm_1' }
const sse = (...events: object[]) => events.map((e, i) => `id: ${i}\nevent: x\ndata: ${JSON.stringify(e)}\n\n`).join('')
const evt = (type: string, seq: number, data: object = {}) => ({ type, conversation_id: 'c', turn_id: 't', seq, ts: 'x', data })

afterEach(() => {
  vi.unstubAllGlobals()
  setAuthToken(null)
})

describe('streamChat', () => {
  it('sends the Bearer token in a header (never the URL) and reports completion on done', async () => {
    setAuthToken('secret-token')
    const f = vi.fn().mockResolvedValue(new Response(streamOf([bytes(sse(evt('assistant_delta', 1, { text: 'a' }), evt('done', 2, { status: 'completed' })))]), { status: 200 }))
    vi.stubGlobal('fetch', f)
    const got: string[] = []
    const out = await streamChat(body, (e) => got.push(e.type), new AbortController().signal)
    expect(out.complete).toBe(true)
    expect(got).toEqual(['assistant_delta', 'done'])
    const [url, init] = f.mock.calls[0] as [string, RequestInit]
    expect(url).not.toContain('secret-token')
    expect((init.headers as Record<string, string>).Authorization).toBe('Bearer secret-token')
  })
  it('skips malformed and unknown events without crashing', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response(streamOf([bytes('data: {not json\n\n' + sse(evt('mystery', 1), evt('done', 2, {})))]), { status: 200 })))
    const got: string[] = []
    const out = await streamChat(body, (e) => got.push(e.type), new AbortController().signal)
    expect(got).toEqual(['done'])
    expect(out.ignored).toBe(2)
  })
  it('reports an interrupted stream (no done) as incomplete', async () => {
    const broken = new ReadableStream<Uint8Array>({
      start(c) {
        c.enqueue(bytes(sse(evt('assistant_delta', 1, { text: 'a' }))))
        c.error(new Error('reset'))
      },
    })
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response(broken, { status: 200 })))
    const out = await streamChat(body, () => undefined, new AbortController().signal)
    expect(out.complete).toBe(false)
  })
  it('turns a pre-stream JSON error into an ApiError with its code, and does not retry', async () => {
    const f = vi.fn().mockResolvedValue(new Response(JSON.stringify({ detail: { code: 'CONVERSATION_BUSY', message: 'busy', details: {} } }), { status: 409 }))
    vi.stubGlobal('fetch', f)
    await expect(streamChat(body, () => undefined, new AbortController().signal)).rejects.toMatchObject({ code: 'CONVERSATION_BUSY', status: 409 })
    expect(f).toHaveBeenCalledTimes(1)
  })
  it('a network failure is an ApiError and is not retried', async () => {
    const f = vi.fn().mockRejectedValue(new TypeError('fail'))
    vi.stubGlobal('fetch', f)
    await expect(streamChat(body, () => undefined, new AbortController().signal)).rejects.toBeInstanceOf(ApiError)
    expect(f).toHaveBeenCalledTimes(1)
  })
  it('abort surfaces as AbortError', async () => {
    const c = new AbortController()
    vi.stubGlobal('fetch', vi.fn().mockImplementation((_u: string, init: RequestInit) => new Promise((_r, rej) => init.signal?.addEventListener('abort', () => rej(new DOMException('a', 'AbortError'))))))
    const p = streamChat(body, () => undefined, c.signal)
    c.abort()
    await expect(p).rejects.toMatchObject({ name: 'AbortError' })
  })
})

describe('helpers', () => {
  it('client_message_ids are unique and match the backend pattern', () => {
    const ids = new Set(Array.from({ length: 200 }, newClientMessageId))
    expect(ids.size).toBe(200)
    for (const id of ids) expect(id).toMatch(/^[A-Za-z0-9_-]{8,64}$/)
  })
  it('parseChatEvent rejects non-events', () => {
    expect(parseChatEvent('null')).toBeNull()
    expect(parseChatEvent('{"type":"done"}')).toBeNull()
  })
})
