import '@testing-library/jest-dom/vitest'
import { cleanup } from '@testing-library/react'
import { afterEach, vi } from 'vitest'

afterEach(() => {
  cleanup()
  vi.useRealTimers()
  try {
    sessionStorage.clear()
    localStorage.clear()
  } catch {
    /* ignore */
  }
})

// jsdom lacks these browser APIs.
Element.prototype.scrollTo = Element.prototype.scrollTo || (() => undefined)
window.matchMedia = window.matchMedia || ((query: string) => ({ matches: false, media: query, onchange: null, addEventListener: () => undefined, removeEventListener: () => undefined, addListener: () => undefined, removeListener: () => undefined, dispatchEvent: () => false }))
