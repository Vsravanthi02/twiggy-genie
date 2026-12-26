import { render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import type { ToolCall } from '../../hooks/chatState'
import { ToolTrace } from './ToolTrace'

const call = (over: Partial<ToolCall>): ToolCall => ({ id: 'c1', name: 'add_to_cart', args: {}, status: 'ok', origin: 'public_mcp', ...over }) as ToolCall

describe('ToolTrace (Phase 10.5.3: a refused cart change never reads as done)', () => {
  it('shows a refused add as not done, in plain words, never the instruction meant for the model', () => {
    render(<ToolTrace calls={[call({ status: 'refused', error: { code: 'CART_MUTATION_NOT_AUTHORIZED', message: 'Cart not changed: ... Show what you found and ask whether they want it added.' } })]} />)
    expect(screen.getByText(/Not done: adding an item to your cart/)).toBeInTheDocument()
    expect(screen.getByText(/Cart left unchanged: you did not ask for this change/)).toBeInTheDocument()
    expect(screen.queryByText(/Added an item to your cart/)).toBeNull()
    expect(screen.queryByText(/Show what you found/)).toBeNull()
  })

  it('words the other cart-safety refusals plainly and keeps ordinary errors as they were', () => {
    render(<ToolTrace calls={[
      call({ id: 'a', status: 'refused', error: { code: 'CART_REFERENCE_AMBIGUOUS', message: 'x' } }),
      call({ id: 'b', name: 'preview_order', status: 'refused', error: { code: 'CHECKOUT_NOT_REQUESTED', message: 'y' } }),
      call({ id: 'c', status: 'error', error: { code: 'ALLERGEN_VIOLATION', message: 'Egg Fried Rice contains egg.' } }),
      call({ id: 'd', status: 'ok' }),
    ]} />)
    expect(screen.getByText(/it was not clear which dish you meant/)).toBeInTheDocument()
    expect(screen.getByText(/No order preview: you have not asked to check out/)).toBeInTheDocument()
    expect(screen.getByText(/Egg Fried Rice contains egg\./)).toBeInTheDocument()
    expect(screen.getByText('Added an item to your cart')).toBeInTheDocument() // a successful add still says so
  })
})
