/** Client-side checks that mirror the backend's rules so users get instant feedback. The server stays authoritative. */
import { CITIES } from './constants'

export const PASSWORD_MIN = 8
export const PASSWORD_MAX = 128
export const ADDRESS_MAX = 500
const EMAIL = /^[^\s@]+@[^\s@]+\.[^\s@]+$/

export const validateEmail = (v: string): string | null =>
  !v.trim() ? 'Enter your email address.' : v.length > 255 || !EMAIL.test(v.trim()) ? 'Enter a valid email address.' : null

export const validatePassword = (v: string): string | null =>
  v.length < PASSWORD_MIN ? `Use at least ${PASSWORD_MIN} characters.` : v.length > PASSWORD_MAX ? `Use at most ${PASSWORD_MAX} characters.` : null

export const validateAddress = (v: string): string | null =>
  !v.trim() ? 'Enter your delivery address.' : v.trim().length > ADDRESS_MAX ? `Use at most ${ADDRESS_MAX} characters.` : null

export const validateCity = (v: string): string | null => ((CITIES as readonly string[]).includes(v) ? null : 'Choose one of the supported cities.')

/** Optional budget in rupees: empty is allowed; otherwise a positive amount with at most two decimals. */
export const validateBudget = (v: string): string | null => {
  const t = v.trim()
  if (!t) return null
  if (!/^\d{1,8}(\.\d{1,2})?$/.test(t)) return 'Enter an amount in rupees, like 500 or 349.50.'
  return Number(t) > 0 ? null : 'The budget must be more than zero.'
}
