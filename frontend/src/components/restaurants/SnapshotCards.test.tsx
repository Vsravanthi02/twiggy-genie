import { fireEvent, render, renderHook, screen, waitFor } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { CartProvider } from '../../context/CartContext'
import type { DishStatus, DishSummary, MenuItem, RestaurantResult, ResultSnapshot, UserProfile } from '../../types/api'
import { ConversationScopeContext } from '../chat/conversationScope'
import { currentStatus, eligibilityFor, SnapshotMenuResults, SnapshotSearchResults, SnapshotUnavailable, UNVERIFIED, useDishStatus, viewerKey } from './SnapshotCards'

const dish = (id: string, name: string, price: string, veg_type = 'veg', allergens: string[] = []): DishSummary => ({ dish_id: id, name, price, veg_type, spice_level: 1, prep_minutes: 10, rating: 4.2, allergens } as DishSummary)
const rest = (id: string, name: string, dishes: DishSummary[]): RestaurantResult => ({
  restaurant_id: id, name, city: 'Bengaluru', cuisine: 'Chinese', rating: 4.5, price_band: 2, is_open: true, open_hours: '9-22', orderable: true,
  eta: { distance_km: 2, preparation_minutes: 10, travel_minutes: 10, eta_minutes: 20, location_source: 'city', is_estimate: true },
  eligible_dish_count: dishes.length, min_eligible_price: dishes[0]?.price ?? '0', matching_dishes: dishes,
})
const json = (b: unknown) => new Response(JSON.stringify(b), { status: 200, headers: { 'Content-Type': 'application/json' } })
const cart = { cart_id: null, version: null, restaurant: null, items: [], item_count: 0, total: '0.00', budget: { default_budget: null, remaining: null, over_budget: null }, high_value: false, high_value_threshold: '2000.00', eta: null, issues: [], ready_for_checkout: false }
const ok = (id: string, price: string): DishStatus => ({ dish_id: id, orderable: true, price, reason: null })
const blocked = (id: string, code: string, price: string | null = null): DishStatus => ({ dish_id: id, orderable: false, price, reason: { code, message: `server says ${code}`, conflicting_allergens: code === 'ALLERGEN_VIOLATION' ? ['egg'] : [] } })

function stub(statuses: DishStatus[]) {
  const f = vi.fn().mockImplementation((url: string) => Promise.resolve(json(String(url).includes('/api/cart') ? cart : { dishes: statuses })))
  vi.stubGlobal('fetch', f)
  return f
}
const wrap = (node: React.ReactNode) => render(<CartProvider>{node}</CartProvider>)

describe('currentStatus (today, shown beside the unchanged historical card)', () => {
  it('maps each current conflict to its own message and never invents one', () => {
    expect(currentStatus(undefined, '100.00')).toEqual({})
    expect(currentStatus(ok('d', '100.00'), '100.00')).toEqual({ orderable: true })
    expect(currentStatus(blocked('d', 'ALLERGEN_VIOLATION', '100.00'), '100.00').warning).toBe('This recommendation was made before your preferences changed and conflicts with your current allergy settings.')
    expect(currentStatus(blocked('d', 'DIET_VIOLATION', '100.00'), '100.00').warning).toMatch(/conflicts with your current dietary preference/)
    expect(currentStatus(blocked('d', 'RESTAURANT_CLOSED', '100.00'), '100.00').warning).toMatch(/restaurant is closed/)
    expect(currentStatus(blocked('d', 'CITY_MISMATCH', '100.00'), '100.00').warning).toMatch(/outside your current delivery city/)
    expect(currentStatus(blocked('d', 'DISH_NOT_FOUND'), '100.00').warning).toBe('This dish is no longer available.')
    expect(currentStatus(blocked('d', 'SOMETHING_NEW', '100.00'), '100.00').warning).toBe('server says SOMETHING_NEW')
  })
  it('notes a price change without blocking, and ignores formatting-only differences', () => {
    const s = currentStatus(ok('d', '120.00'), '100.00')
    expect(s.orderable).toBe(true)
    expect(s.note).toMatch(/Current price ₹120/)
    expect(currentStatus(ok('d', '100.0'), '100.00').note).toBeUndefined()
  })
})

describe('snapshot cards', () => {
  afterEach(() => vi.unstubAllGlobals())
  const snapshot: ResultSnapshot = {
    kind: 'search', total: 4,
    applied: { city: 'Bengaluru', diet: 'nonveg', request_diet: null, allergens: [], dish_category: null },
    results: [rest('R1', 'Wok Express 3', [dish('D1', 'Egg Fried Rice', '180.00', 'egg', ['egg', 'soy']), dish('D2', 'Schezwan Fried Rice', '200.00')])],
  }

  it('draws exactly the saved dishes and prices, flags today\'s conflict, disables Add, and never re-runs the search', async () => {
    const f = stub([blocked('D1', 'ALLERGEN_VIOLATION', '180.00'), ok('D2', '220.00')])
    wrap(<SnapshotSearchResults snapshot={snapshot} args={{ dish: 'fried rice', max_dish_price: 500, exclude_allergens: ['peanut'] }} />)
    // historical content, exactly as saved
    expect(screen.getByText('Wok Express 3')).toBeInTheDocument()
    expect(Array.from(document.querySelectorAll('li span.break-words')).map((e) => e.textContent)).toEqual(['Egg Fried Rice', 'Schezwan Fried Rice'])
    expect(screen.getByText(/^₹180(\.00)?$/)).toBeInTheDocument()
    expect(screen.getByText(/^₹200(\.00)?$/)).toBeInTheDocument()
    expect(screen.getByText(/Showing 1 of 4 restaurants/)).toBeInTheDocument()
    // current eligibility, separately
    expect(await screen.findByText('This recommendation was made before your preferences changed and conflicts with your current allergy settings.')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Add Egg Fried Rice to cart' })).toBeDisabled()
    expect(screen.getByRole('button', { name: 'Add Schezwan Fried Rice to cart' })).toBeEnabled()
    expect(screen.getByText(/Current price ₹220/)).toBeInTheDocument()
    const urls = f.mock.calls.map((c) => String(c[0]))
    expect(urls.some((u) => /\/api\/restaurants(\?|$)/.test(u))).toBe(false) // no search re-run
    const status = urls.find((u) => u.includes('/api/restaurants/dish-status'))!
    expect(decodeURIComponent(status)).toContain('ids=D1,D2')
    expect(status).toContain('exclude_allergens=peanut') // the chat's own restriction is kept for today's check
  })

  // Phase 10.5.3: the eligibility check fails CLOSED (it used to leave Add enabled when the check failed).
  /** fetch whose dish-status answers are released by the test, one by one, in any order. */
  function deferred() {
    const pending: { url: string; resolve: (r: Response) => void }[] = []
    const f = vi.fn().mockImplementation((url: string) => String(url).includes('/api/cart')
      ? Promise.resolve(json(cart))
      : new Promise<Response>((resolve) => pending.push({ url: String(url), resolve })))
    vi.stubGlobal('fetch', f)
    return pending
  }

  it('keeps Add disabled while today\'s eligibility is still being checked', async () => {
    const pending = deferred()
    wrap(<SnapshotSearchResults snapshot={snapshot} args={{ dish: 'fried rice' }} />)
    expect(screen.getByText('Egg Fried Rice')).toBeInTheDocument() // the historical card itself is shown at once
    expect(screen.getByRole('status')).toHaveTextContent(/Checking current availability and dietary compatibility/)
    expect(screen.getByRole('button', { name: 'Add Egg Fried Rice to cart' })).toBeDisabled()
    expect(screen.getByRole('button', { name: 'Add Schezwan Fried Rice to cart' })).toBeDisabled()
    await waitFor(() => expect(pending).toHaveLength(1))
    pending[0]!.resolve(json({ dishes: [ok('D1', '180.00'), ok('D2', '200.00')] }))
    await waitFor(() => expect(screen.getByRole('button', { name: 'Add Egg Fried Rice to cart' })).toBeEnabled()) // enabled only by a successful check
    expect(screen.queryByRole('status')).toBeNull()
  })

  it('keeps Add disabled with a clear message when eligibility cannot be verified, and a retry can restore it', async () => {
    const pending = deferred()
    wrap(<SnapshotSearchResults snapshot={snapshot} args={{ dish: 'fried rice' }} />)
    await waitFor(() => expect(pending).toHaveLength(1))
    pending[0]!.resolve(new Response('{}', { status: 500 }))
    const alert = await screen.findByRole('alert')
    expect(alert).toHaveTextContent('Unable to verify current availability and dietary compatibility. Please retry.')
    expect(screen.getByRole('button', { name: 'Add Egg Fried Rice to cart' })).toBeDisabled()
    expect(screen.getByRole('button', { name: 'Add Schezwan Fried Rice to cart' })).toBeDisabled()
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }))
    expect(screen.getByRole('button', { name: 'Add Egg Fried Rice to cart' })).toBeDisabled() // checking again: still closed
    await waitFor(() => expect(pending).toHaveLength(2))
    pending[1]!.resolve(json({ dishes: [blocked('D1', 'ALLERGEN_VIOLATION', '180.00'), ok('D2', '200.00')] }))
    await waitFor(() => expect(screen.getByRole('button', { name: 'Add Schezwan Fried Rice to cart' })).toBeEnabled())
    expect(screen.getByRole('button', { name: 'Add Egg Fried Rice to cart' })).toBeDisabled() // the server's answer still decides each dish
    expect(screen.queryByText(/Unable to verify/)).toBeNull()
  })

  it('sends its conversation so the server applies that chat\'s allergies, and a finished turn makes the earlier answer stale', async () => {
    const pending = deferred()
    const { result, rerender } = renderHook(({ revision }) => useDishStatus(['D1'], [], 'viewer', { conversationId: 'c_abc', revision }), { initialProps: { revision: 1 } })
    await waitFor(() => expect(pending).toHaveLength(1))
    expect(pending[0]!.url).toContain('conversation_id=c_abc')
    pending[0]!.resolve(json({ dishes: [ok('D1', '180.00')] }))
    await waitFor(() => expect(result.current.state).toBe('ok'))
    rerender({ revision: 2 }) // e.g. the user said "I'm allergic to egg" in this chat
    expect(result.current.state).toBe('loading')
    await waitFor(() => expect(pending).toHaveLength(2))
    pending[0]!.resolve(json({ dishes: [ok('D1', '180.00')] })) // a repeated late answer for the old revision changes nothing
    pending[1]!.resolve(json({ dishes: [blocked('D1', 'ALLERGEN_VIOLATION', '180.00')] }))
    await waitFor(() => expect(result.current.state).toBe('ok'))
    expect(result.current.byId.D1?.orderable).toBe(false)
  })

  it('the Add button inside a chat sends that conversation, so the server enforces the chat\'s allergies on add', async () => {
    const f = stub([ok('D1', '180.00'), ok('D2', '200.00')])
    render(<CartProvider><ConversationScopeContext.Provider value={{ conversationId: 'c_abc', revision: 1 }}><SnapshotSearchResults snapshot={snapshot} args={{ dish: 'fried rice' }} /></ConversationScopeContext.Provider></CartProvider>)
    const add = screen.getByRole('button', { name: 'Add Schezwan Fried Rice to cart' })
    await waitFor(() => expect(add).toBeEnabled())
    fireEvent.click(add)
    await waitFor(() => expect(f.mock.calls.some((c) => String(c[0]).includes('/api/cart/items'))).toBe(true))
    const post = f.mock.calls.find((c) => String(c[0]).includes('/api/cart/items'))!
    expect(JSON.parse(String((post[1] as RequestInit).body))).toEqual({ dish_id: 'D2', quantity: 1, conversation_id: 'c_abc' })
    expect(f.mock.calls.some((c) => String(c[0]).includes('dish-status') && String(c[0]).includes('conversation_id=c_abc'))).toBe(true)
  })

  it('treats a dish missing from a successful answer as unverified', () => {
    expect(eligibilityFor({ state: 'ok', byId: { D2: ok('D2', '200.00') } }, 'D1', '180.00')).toEqual({ orderable: false, warning: UNVERIFIED })
    expect(eligibilityFor({ state: 'loading', byId: {} }, 'D1', '180.00')).toEqual({ checking: true })
    expect(eligibilityFor({ state: 'error', byId: { D1: ok('D1', '180.00') } }, 'D1', '180.00')).toEqual({ checking: true })
    expect(eligibilityFor({ state: 'ok', byId: { D1: ok('D1', '180.00') } }, 'D1', '180.00')).toEqual({ orderable: true })
  })

  it('never reuses an answer for another profile or user, and ignores a late answer for the earlier one', async () => {
    const pending = deferred()
    const alice = { id: 1, email: 'a@x.in', city: 'Bengaluru', delivery_address: null, diet: 'nonveg', allergens: [], default_budget: null, lat: null, lng: null } as UserProfile
    const { result, rerender } = renderHook(({ viewer }) => useDishStatus(['D1'], [], viewer), { initialProps: { viewer: viewerKey(alice) } })
    await waitFor(() => expect(pending).toHaveLength(1))
    pending[0]!.resolve(json({ dishes: [ok('D1', '180.00')] }))
    await waitFor(() => expect(result.current.state).toBe('ok'))
    // the profile changes (an egg allergy): the earlier "orderable" answer must not carry over
    rerender({ viewer: viewerKey({ ...alice, allergens: ['egg'] }) })
    expect(result.current.state).toBe('loading')
    await waitFor(() => expect(pending).toHaveLength(2))
    // and again, before that answer arrives: another user on the same screen
    rerender({ viewer: viewerKey({ ...alice, id: 2 }) })
    await waitFor(() => expect(pending).toHaveLength(3))
    pending[1]!.resolve(json({ dishes: [ok('D1', '180.00')] })) // late answer for the egg-allergy profile: ignored
    await new Promise((r) => setTimeout(r, 20))
    expect(result.current.state).toBe('loading')
    pending[2]!.resolve(json({ dishes: [blocked('D1', 'ALLERGEN_VIOLATION', '180.00')] }))
    await waitFor(() => expect(result.current.state).toBe('ok'))
    expect(result.current.byId.D1?.orderable).toBe(false)
    expect(viewerKey(alice)).not.toBe(viewerKey({ ...alice, diet: 'veg' }))
    expect(viewerKey(alice)).not.toBe(viewerKey({ ...alice, city: 'Pune' }))
  })

  // Phase 10.6.1: the card says what THIS reply matched (not what fits today), and quotes "from ₹X" only for a price it actually shows.
  it('labels the saved filters as the reply\'s own and never quotes a summary price that no shown dish has', async () => {
    stub([ok('D1', '180.00'), ok('D2', '200.00')])
    const hidden = { ...snapshot, results: [{ ...rest('R1', 'Wok Express 3', [dish('D1', 'Egg Fried Rice', '180.00'), dish('D2', 'Schezwan Fried Rice', '200.00')]), eligible_dish_count: 5, min_eligible_price: '150.00' }] }
    wrap(<SnapshotSearchResults snapshot={hidden} args={{ dish: 'fried rice', diet: 'veg' }} />)
    expect(screen.getByText(/Filters used for this reply/)).toBeInTheDocument()
    expect(screen.getByLabelText('Filters applied')).toHaveTextContent('Vegetarian only')
    expect(screen.getByText(/^5 dishes matched when this reply was made, cheapest ₹150(\.00)? \(not shown\)$/)).toBeInTheDocument()
    expect(screen.getByText(/restaurants that matched these filters when this reply was made/)).toBeInTheDocument()
    await screen.findAllByRole('button', { name: /Add .* to cart/ })
  })

  it('says plainly when the saved search found nothing', () => {
    stub([])
    wrap(<SnapshotSearchResults snapshot={{ kind: 'search', total: 0, results: [] }} args={{ dish: 'x' }} />)
    expect(screen.getByText('No restaurants matched')).toBeInTheDocument()
  })

  it('draws a saved menu with today\'s status beside it', async () => {
    stub([blocked('M1', 'DIET_VIOLATION', '150.00')])
    const items = [{ ...dish('M1', 'Chicken Momos', '150.00', 'nonveg'), jain_friendly: false, orderable: true, unavailable_reason: null }] as MenuItem[]
    wrap(<SnapshotMenuResults snapshot={{ kind: 'menu', total: 12, items, restaurant: { restaurant_id: 'R1', name: 'Momo Hut', city: 'Bengaluru', cuisine: 'Tibetan', rating: 4, price_band: 1, is_open: true, open_hours: '', orderable: true, ordering_note: null } }} args={{ restaurant_id: 'R1' }} />)
    expect(screen.getByText('Chicken Momos')).toBeInTheDocument()
    expect(screen.getByText(/Showing 1 of 12 dishes/)).toBeInTheDocument()
    expect(await screen.findByText(/conflicts with your current dietary preference/)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Add Chicken Momos to cart' })).toBeDisabled()
  })

  it('the legacy notice is short and fabricates nothing', () => {
    render(<SnapshotUnavailable />)
    expect(screen.getByTestId('snapshot-unavailable')).toHaveTextContent(/original result cards for this earlier reply were not saved/)
  })
})
