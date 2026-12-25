/** Message box: Enter sends, Shift+Enter inserts a newline, the stop button aborts the wait, and the length limit matches the backend. */
import { SendHorizontal, Square } from 'lucide-react'
import { useRef, useState } from 'react'
import { MAX_MESSAGE_CHARS } from '../../utils/constants'

export function Composer({ busy, onSend, onStop, placeholder }: { busy: boolean; onSend: (text: string) => Promise<boolean>; onStop: () => void; placeholder?: string }) {
  const [text, setText] = useState('')
  const ref = useRef<HTMLTextAreaElement>(null)
  const over = text.length > MAX_MESSAGE_CHARS
  const empty = text.trim().length === 0

  async function submit() {
    if (busy || empty || over) return
    const sent = await onSend(text)
    if (sent) setText('')
    ref.current?.focus()
  }

  return (
    <form onSubmit={(e) => { e.preventDefault(); void submit() }} className="border-t border-line bg-white p-3">
      <div className="mx-auto flex max-w-3xl items-end gap-2">
        <div className="min-w-0 flex-1">
          <label htmlFor="chat-input" className="sr-only">Message Genie</label>
          <textarea
            id="chat-input" ref={ref} rows={1} value={text} onChange={(e) => setText(e.target.value)}
            onKeyDown={(e) => { if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing) { e.preventDefault(); void submit() } }}
            placeholder={placeholder ?? 'Ask Genie for food, edit your cart, or say “checkout”'} aria-invalid={over || undefined} aria-describedby="chat-count"
            className="max-h-40 min-h-11 w-full resize-none rounded-xl border border-line bg-white px-3.5 py-2.5 text-base focus:border-brand-600"
          />
          <p id="chat-count" className={`mt-1 text-right text-xs ${over ? 'font-semibold text-danger' : 'text-muted'}`} aria-live="polite">
            {text.length > MAX_MESSAGE_CHARS * 0.8 ? `${text.length}/${MAX_MESSAGE_CHARS}${over ? ' – too long' : ''}` : 'Enter to send · Shift+Enter for a new line'}
          </p>
        </div>
        {busy ? (
          <button type="button" onClick={onStop} aria-label="Stop waiting for Genie" className="flex size-11 shrink-0 items-center justify-center rounded-xl border border-line bg-white hover:bg-brand-50">
            <Square className="size-4 fill-current" aria-hidden="true" />
          </button>
        ) : (
          <button type="submit" disabled={empty || over} aria-label="Send message" className="mb-5 flex size-11 shrink-0 items-center justify-center rounded-xl bg-brand-500 text-ink hover:bg-brand-400 disabled:bg-brand-200 disabled:text-ink/50">
            <SendHorizontal className="size-5" aria-hidden="true" />
          </button>
        )}
      </div>
    </form>
  )
}
