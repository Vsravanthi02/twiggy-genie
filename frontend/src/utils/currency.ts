/**
 * Money formatting for server-provided decimal strings ("2454.00" -> "₹2,454.00", Indian digit grouping: 12,34,567.00).
 * Works on the STRING so no floating-point arithmetic ever touches an authoritative amount.
 */
const DECIMAL = /^(-?)(\d+)(?:\.(\d+))?$/

export function groupIndian(integerDigits: string): string {
  if (integerDigits.length <= 3) return integerDigits
  const last3 = integerDigits.slice(-3)
  const rest = integerDigits.slice(0, -3)
  return rest.replace(/\B(?=(\d{2})+(?!\d))/g, ',') + ',' + last3
}

export function formatINR(value: string | number | null | undefined): string {
  if (value === null || value === undefined) return '₹—'
  const text = typeof value === 'number' ? String(value) : value.trim()
  const m = DECIMAL.exec(text)
  if (!m) return '₹—'
  const [, sign = '', whole = '0', fraction = ''] = m
  const cents = fraction.length >= 2 ? fraction : fraction.padEnd(2, '0')
  return `${sign}₹${groupIndian(whole.replace(/^0+(?=\d)/, ''))}.${cents}`
}

/** "2000.00" -> "₹2,000" for thresholds shown in prose. */
export function formatINRShort(value: string | null | undefined): string {
  const full = formatINR(value)
  return full.endsWith('.00') ? full.slice(0, -3) : full
}
