import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it, vi } from 'vitest'
import type { ChatItem } from '../../hooks/chatState'
import { confirmation } from '../../test/helpers'
import { ApprovalCard } from './ApprovalCard'

type Approval = Extract<ChatItem, { kind: 'approval' }>
const base = (over: Partial<Approval> = {}): Approval => ({
  kind: 'approval', id: 'ap-1', turnId: 't', stage: 'initial', approvalId: 'ap_1', total: '343.00', currency: 'INR', expiresAt: '2099-01-01T00:00:00Z',
  status: 'active', cartVersion: 1, confirmation: confirmation('ap_1'), ...over,
})

describe('ApprovalCard', () => {
  it('shows the real preview and sends the server approval id on approve', async () => {
    const onDecide = vi.fn()
    render(<ApprovalCard approval={base()} onDecide={onDecide} disabled={false} />)
    expect(screen.getByText(/Mysore Masala Dosa/)).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: /Approve and place order/ }))
    expect(onDecide).toHaveBeenCalledWith('ap_1', 'approve')
  })
  it('sends a reject decision', async () => {
    const onDecide = vi.fn()
    render(<ApprovalCard approval={base()} onDecide={onDecide} disabled={false} />)
    await userEvent.click(screen.getByRole('button', { name: 'Not now' }))
    expect(onDecide).toHaveBeenCalledWith('ap_1', 'reject')
  })
  it('disables both buttons while a decision is pending (no duplicate clicks)', () => {
    render(<ApprovalCard approval={base({ status: 'submitting', submittedDecision: 'approve' })} onDecide={vi.fn()} disabled={false} />)
    for (const b of screen.getAllByRole('button')) expect(b).toBeDisabled()
  })
  it('disables the buttons while another request is running', () => {
    render(<ApprovalCard approval={base()} onDecide={vi.fn()} disabled />)
    for (const b of screen.getAllByRole('button')) expect(b).toBeDisabled()
  })
  it.each([
    ['expired', undefined, /expired/i],
    ['invalidated', 'CART_CHANGED', /cart changed/i],
    ['confirmed', undefined, /You approved/],
    ['declined', undefined, /declined/],
  ] as const)('a %s card has no approve button and explains why', (status, reason, text) => {
    render(<ApprovalCard approval={base({ status, reason })} onDecide={vi.fn()} disabled={false} />)
    expect(screen.queryByRole('button')).toBeNull()
    expect(screen.getByText(text)).toBeInTheDocument()
  })
  it('the high-value card is distinct, says so, and carries its own approval id', async () => {
    const onDecide = vi.fn()
    const card = base({ stage: 'challenge', approvalId: 'ap_2', total: '2454.00', confirmation: undefined, challenge: { approval_id: 'ap_2', stage: 'challenge', total: '2454.00', threshold: '2000.00', expires_at: null, currency: 'INR' } })
    render(<ApprovalCard approval={card} onDecide={onDecide} disabled={false} />)
    expect(screen.getByText('Second confirmation')).toBeInTheDocument()
    expect(screen.getByText(/₹2,000/)).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: /Yes, place this ₹2,454.00 order/ }))
    expect(onDecide).toHaveBeenCalledWith('ap_2', 'approve')
  })
})
