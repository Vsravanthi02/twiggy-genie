import { describe, expect, it } from 'vitest'
import { bytes, streamOf } from '../test/helpers'
import { readSse, SseParser } from './sse'

const frame = (d: unknown, ev = 'x') => `id: 1\nevent: ${ev}\ndata: ${JSON.stringify(d)}\n\n`

describe('SseParser', () => {
  it('parses events split at every byte boundary', () => {
    const text = frame({ a: 1 }) + frame({ b: 2 })
    for (let cut = 1; cut < text.length; cut++) {
      const p = new SseParser()
      const got = [...p.push(text.slice(0, cut)), ...p.push(text.slice(cut)), ...p.end()]
      expect(got.map((e) => JSON.parse(e.data))).toEqual([{ a: 1 }, { b: 2 }])
    }
  })
  it('handles CRLF, lone CR and a CRLF split across chunks', () => {
    const p = new SseParser()
    const out = [...p.push('data: one\r'), ...p.push('\n\r'), ...p.push('\ndata: two\r\r')]
    expect(out.map((e) => e.data)).toEqual(['one', 'two'])
  })
  it('ignores keepalive comments and joins multi-line data', () => {
    const p = new SseParser()
    const out = p.push(': keepalive\n\ndata: a\ndata: b\n\n')
    expect(out).toHaveLength(1)
    expect(out[0]?.data).toBe('a\nb')
  })
  it('dispatches a final event without a trailing blank line on end()', () => {
    const p = new SseParser()
    expect(p.push('event: done\ndata: {}')).toHaveLength(0)
    expect(p.end().map((e) => e.event)).toEqual(['done'])
  })
})

describe('readSse', () => {
  it('keeps a multi-byte UTF-8 character intact when split across chunks', async () => {
    const all = bytes(`data: ${JSON.stringify({ t: '₹ चावल 🍛' })}\n\n`)
    for (let cut = 1; cut < all.length; cut++) {
      const events: string[] = []
      for await (const e of readSse(streamOf([all.slice(0, cut), all.slice(cut)]))) events.push(e.data)
      expect(JSON.parse(events[0] ?? '{}')).toEqual({ t: '₹ चावल 🍛' })
    }
  })
})
