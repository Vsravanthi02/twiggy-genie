import { render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import { Markdown } from './Markdown'

describe('Markdown safety', () => {
  it('does not render raw HTML or scripts from model/dish text', () => {
    const { container } = render(<Markdown text={'<script>window.__x=1</script><img src=x onerror="window.__x=1"><b onclick="1">bold</b> **ok**'} />)
    expect(container.querySelector('script')).toBeNull()
    expect(container.querySelector('img')).toBeNull()
    expect(container.innerHTML).not.toContain('onerror')
    expect(container.innerHTML).not.toContain('onclick')
    expect((window as unknown as { __x?: number }).__x).toBeUndefined()
  })
  it('does not make javascript: links clickable but keeps https links safe', () => {
    render(<Markdown text={'[bad](javascript:alert(1)) [good](https://example.com)'} />)
    expect(screen.queryByRole('link', { name: 'bad' })).toBeNull()
    const good = screen.getByRole('link', { name: 'good' })
    expect(good).toHaveAttribute('rel', expect.stringContaining('noopener'))
    expect(good).toHaveAttribute('target', '_blank')
  })
  it('does not load images', () => {
    const { container } = render(<Markdown text={'![x](https://evil.example/p.png)'} />)
    expect(container.querySelector('img')).toBeNull()
  })
})
