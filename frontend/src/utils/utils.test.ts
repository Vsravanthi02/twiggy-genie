import { describe, expect, it } from 'vitest'
import { formatINR, formatINRShort, groupIndian } from './currency'
import { validateAddress, validateBudget, validateCity, validateEmail, validatePassword } from './validation'

describe('currency', () => {
  it.each([['2454.00', '₹2,454.00'], ['343', '₹343.00'], ['1234567.5', '₹12,34,567.50'], ['0.1', '₹0.10'], ['100000', '₹1,00,000.00']])('formats %s', (i, o) => expect(formatINR(i)).toBe(o))
  it('never produces NaN for bad input', () => { expect(formatINR('abc')).toBe('₹—'); expect(formatINR(null)).toBe('₹—') })
  it('avoids float drift on decimal strings', () => expect(formatINR('0.30')).toBe('₹0.30'))
  it('short form and grouping', () => { expect(formatINRShort('2000.00')).toBe('₹2,000'); expect(groupIndian('123')).toBe('123') })
})

describe('validation', () => {
  it('email', () => { expect(validateEmail('a@b.co')).toBeNull(); expect(validateEmail('nope')).not.toBeNull() })
  it('password length', () => { expect(validatePassword('short')).not.toBeNull(); expect(validatePassword('longenough1')).toBeNull(); expect(validatePassword('x'.repeat(129))).not.toBeNull() })
  it('address and city', () => { expect(validateAddress('')).not.toBeNull(); expect(validateAddress('x'.repeat(501))).not.toBeNull(); expect(validateCity('Atlantis')).not.toBeNull(); expect(validateCity('Pune')).toBeNull() })
  it('budget', () => { expect(validateBudget('')).toBeNull(); expect(validateBudget('500')).toBeNull(); expect(validateBudget('-5')).not.toBeNull(); expect(validateBudget('abc')).not.toBeNull() })
})
