/**
 * A spec-following Server-Sent Events parser for fetch() response bodies (the browser's EventSource cannot send an Authorization header).
 *
 * Handles: events split across network chunks, several events in one chunk, UTF-8 characters split across chunks (TextDecoder in
 * streaming mode), CRLF / LF / lone CR line endings (including a CR/LF pair split between chunks), multi-line `data:`, comments
 * (": keepalive"), a single optional space after the colon, and a final event with no trailing blank line.
 */
export interface RawSseEvent {
  event: string
  data: string
  id: string | null
}

export class SseParser {
  private buffer = ''
  private pendingCr = false
  private event = ''
  private data: string[] = []
  private id: string | null = null
  private hasData = false

  /** Feed decoded text; returns the events completed by it. */
  push(text: string): RawSseEvent[] {
    const out: RawSseEvent[] = []
    let chunk = text
    if (this.pendingCr) {
      this.pendingCr = false
      if (chunk.startsWith('\n')) chunk = chunk.slice(1) // the second half of a CRLF split between chunks
    }
    this.buffer += chunk
    let start = 0
    for (let i = 0; i < this.buffer.length; i++) {
      const c = this.buffer[i]
      if (c !== '\n' && c !== '\r') continue
      const line = this.buffer.slice(start, i)
      if (c === '\r') {
        if (i + 1 < this.buffer.length) {
          if (this.buffer[i + 1] === '\n') i++
        } else {
          this.pendingCr = true // a '\n' may still arrive in the next chunk
        }
      }
      start = i + 1
      const done = this.line(line)
      if (done) out.push(done)
    }
    this.buffer = this.buffer.slice(start)
    return out
  }

  /** Call when the stream ends: dispatches a final event that lacked its blank line. */
  end(): RawSseEvent[] {
    const out: RawSseEvent[] = []
    if (this.buffer) {
      const done = this.line(this.buffer)
      if (done) out.push(done)
      this.buffer = ''
    }
    const last = this.dispatch()
    if (last) out.push(last)
    return out
  }

  private line(line: string): RawSseEvent | null {
    if (line === '') return this.dispatch()
    if (line.startsWith(':')) return null
    const colon = line.indexOf(':')
    const field = colon === -1 ? line : line.slice(0, colon)
    let value = colon === -1 ? '' : line.slice(colon + 1)
    if (value.startsWith(' ')) value = value.slice(1)
    if (field === 'data') {
      this.data.push(value)
      this.hasData = true
    } else if (field === 'event') this.event = value
    else if (field === 'id') this.id = value.includes('\u0000') ? this.id : value
    return null
  }

  private dispatch(): RawSseEvent | null {
    if (!this.hasData) {
      this.event = ''
      this.data = []
      return null
    }
    const evt: RawSseEvent = { event: this.event || 'message', data: this.data.join('\n'), id: this.id }
    this.event = ''
    this.data = []
    this.hasData = false
    return evt
  }
}

/** Decode a byte stream into SSE events. Cancelling the consumer (or aborting the fetch) stops reading. */
export async function* readSse(body: ReadableStream<Uint8Array>): AsyncGenerator<RawSseEvent> {
  const reader = body.getReader()
  const decoder = new TextDecoder('utf-8') // stream: true below keeps a multi-byte character that spans chunks intact
  const parser = new SseParser()
  try {
    for (;;) {
      const { value, done } = await reader.read()
      if (done) break
      for (const evt of parser.push(decoder.decode(value, { stream: true }))) yield evt
    }
    for (const evt of parser.push(decoder.decode())) yield evt
    for (const evt of parser.end()) yield evt
  } finally {
    reader.releaseLock()
  }
}
