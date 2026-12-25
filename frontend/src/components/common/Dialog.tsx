/**
 * An accessible modal surface used for confirmations and the mobile drawers (cart, conversations).
 * role="dialog" + aria-modal, labelled by its title, focus moves in on open, Tab is trapped, Escape closes, focus returns to what opened it,
 * and the page behind does not scroll.
 */
import { X } from 'lucide-react'
import { useEffect, useId, useRef, type ReactNode } from 'react'
import { createPortal } from 'react-dom'

const FOCUSABLE = 'a[href], button:not([disabled]), textarea:not([disabled]), input:not([disabled]), select:not([disabled]), [tabindex]:not([tabindex="-1"])'

type Side = 'center' | 'right' | 'left' | 'bottom'
const PANEL: Record<Side, string> = {
  center: 'left-1/2 top-1/2 w-[min(28rem,calc(100vw-2rem))] -translate-x-1/2 -translate-y-1/2 rounded-2xl',
  right: 'right-0 top-0 h-dvh w-[min(24rem,100vw)] rounded-l-2xl',
  left: 'left-0 top-0 h-dvh w-[min(20rem,90vw)] rounded-r-2xl',
  bottom: 'bottom-0 left-0 max-h-[88dvh] w-full rounded-t-2xl',
}

export function Dialog({ open, onClose, title, side = 'center', children }: { open: boolean; onClose: () => void; title: string; side?: Side; children: ReactNode }) {
  const panel = useRef<HTMLDivElement>(null)
  const titleId = useId()
  const closeRef = useRef(onClose)
  useEffect(() => {
    closeRef.current = onClose
  })

  useEffect(() => {
    if (!open) return
    const previous = document.activeElement as HTMLElement | null
    const overflow = document.body.style.overflow
    document.body.style.overflow = 'hidden'
    const node = panel.current
    const first = node?.querySelector<HTMLElement>(FOCUSABLE)
    ;(first ?? node)?.focus()
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        e.stopPropagation()
        closeRef.current()
        return
      }
      if (e.key !== 'Tab' || !node) return
      const items = Array.from(node.querySelectorAll<HTMLElement>(FOCUSABLE))
      if (items.length === 0) return e.preventDefault()
      const firstItem = items[0] as HTMLElement
      const lastItem = items[items.length - 1] as HTMLElement
      if (e.shiftKey && document.activeElement === firstItem) {
        e.preventDefault()
        lastItem.focus()
      } else if (!e.shiftKey && document.activeElement === lastItem) {
        e.preventDefault()
        firstItem.focus()
      }
    }
    document.addEventListener('keydown', onKey, true)
    return () => {
      document.removeEventListener('keydown', onKey, true)
      document.body.style.overflow = overflow
      previous?.focus?.()
    }
  }, [open])

  if (!open) return null
  return createPortal(
    <div className="fixed inset-0 z-50">
      <div className="absolute inset-0 bg-ink/50" onClick={onClose} aria-hidden="true" />
      <div ref={panel} role="dialog" aria-modal="true" aria-labelledby={titleId} tabIndex={-1} className={`tg-pop absolute flex flex-col bg-white shadow-2xl outline-none ${PANEL[side]}`}>
        <div className="flex items-center justify-between gap-3 border-b border-line px-4 py-3">
          <h2 id={titleId} className="text-base font-bold">{title}</h2>
          <button type="button" onClick={onClose} aria-label={`Close ${title}`} className="rounded-lg p-1.5 text-muted hover:bg-stone-100">
            <X className="size-5" aria-hidden="true" />
          </button>
        </div>
        <div className="min-h-0 flex-1 overflow-y-auto">{children}</div>
      </div>
    </div>,
    document.body,
  )
}
