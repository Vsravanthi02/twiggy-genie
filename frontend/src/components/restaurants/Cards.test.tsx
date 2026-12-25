import { render, screen } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { CartProvider } from '../../context/CartContext'
import type { DishSummary, MenuItem, RestaurantResult } from '../../types/api'
import { describeFilters, dishFits, filterMenu, filterRestaurants, matchedByNameOnly } from '../../utils/cardFilter'
import { MenuResults, SearchResults } from './Cards'

const dish = (id: string, name: string, price: string, veg_type = 'veg'): DishSummary => ({ dish_id: id, name, price, veg_type, spice_level: 1, prep_minutes: 10, rating: 4.2 })
const rest = (id: string, name: string, dishes: DishSummary[]): RestaurantResult => ({
  restaurant_id: id, name, city: 'Bengaluru', cuisine: 'South Indian', rating: 4.5, price_band: 2, is_open: true, open_hours: '9-22', orderable: true,
  eta: { distance_km: 2, preparation_minutes: 10, travel_minutes: 10, eta_minutes: 20, location_source: 'city', is_estimate: true },
  eligible_dish_count: dishes.length, min_eligible_price: dishes[0]?.price ?? '0', matching_dishes: dishes,
})
const json = (b: unknown) => new Response(JSON.stringify(b), { status: 200, headers: { 'Content-Type': 'application/json' } })

describe('card filtering', () => {
  const args = { diet: 'veg', max_dish_price: 300, exclude_allergens: ['dairy'] }
  it('drops over-budget, egg and allergen-listing dishes', () => {
    expect(dishFits(args, { price: '228.00', veg_type: 'veg', allergens: [] })).toBe(true)
    expect(dishFits(args, { price: '300.00', veg_type: 'veg' })).toBe(true) // exactly at the limit still fits
    expect(dishFits(args, { price: '300.01', veg_type: 'veg' })).toBe(false)
    expect(dishFits(args, { price: '341.00', veg_type: 'veg' })).toBe(false)
    expect(dishFits(args, { price: '100.00', veg_type: 'egg' })).toBe(false) // egg is never a vegetarian recommendation
    expect(dishFits(args, { price: '100.00', veg_type: 'nonveg' })).toBe(false)
    expect(dishFits(args, { price: '100.00', veg_type: 'veg', allergens: ['dairy'] })).toBe(false)
  })
  it('eggetarian allows egg, jain needs a Jain-friendly flag when known', () => {
    expect(dishFits({ diet: 'eggetarian' }, { price: '1', veg_type: 'egg' })).toBe(true)
    expect(dishFits({ diet: 'jain' }, { price: '1', veg_type: 'veg', jain_friendly: false })).toBe(false)
    expect(dishFits({ diet: 'jain' }, { price: '1', veg_type: 'veg', jain_friendly: true })).toBe(true)
  })
  it('keeps nothing when no filter is given beyond what the server applied', () => {
    expect(dishFits({}, { price: '999.00', veg_type: 'nonveg' })).toBe(true)
  })
  it('removes restaurants left without any fitting dish', () => {
    const out = filterRestaurants(args, [rest('R1', 'A', [dish('D1', 'Lemon Rice', '228.00'), dish('D2', 'Egg Fried Rice', '150.00', 'egg')]), rest('R2', 'B', [dish('D3', 'Veg Thali', '409.00')])])
    expect(out.map((r) => [r.name, r.matching_dishes.map((d) => d.name)])).toEqual([['A', ['Lemon Rice']]])
  })
  it('filters a menu the same way', () => {
    const items = [{ ...dish('D1', 'Lemon Rice', '228.00'), jain_friendly: false, allergens: [], orderable: true, unavailable_reason: null }, { ...dish('D2', 'Peanut Chikki', '124.00'), jain_friendly: false, allergens: ['dairy'], orderable: true, unavailable_reason: null }] as MenuItem[]
    expect(filterMenu(args, items).map((i) => i.name)).toEqual(['Lemon Rice'])
  })
  it('describes the filters and flags name-only matches', () => {
    expect(describeFilters({ q: 'biryani', diet: 'veg', max_dish_price: 300, exclude_allergens: ['dairy'] })).toEqual(['Restaurant name contains “biryani”', 'Vegetarian only', 'Dishes up to ₹300', 'No Dairy'])
    expect(matchedByNameOnly({ q: 'biryani' })).toBe(true)
    expect(matchedByNameOnly({ q: 'biryani', dish: 'biryani' })).toBe(false)
  })
})

describe('recommendation cards after the REST re-fetch', () => {
  afterEach(() => vi.unstubAllGlobals())
  const cart = { cart_id: null, version: null, restaurant: null, items: [], item_count: 0, total: '0.00', budget: { default_budget: null, remaining: null, over_budget: null }, high_value: false, high_value_threshold: '2000.00', eta: null, issues: [], ready_for_checkout: false }
  const wrap = (node: React.ReactNode) => render(<CartProvider>{node}</CartProvider>)

  it('forwards the tool call filters and never draws an over-budget or egg dish as a match', async () => {
    const f = vi.fn().mockImplementation((url: string) => {
      if (url.includes('/api/cart')) return Promise.resolve(json(cart))
      return Promise.resolve(json({ results: [rest('R1', 'Biryani Express 31', [dish('D1', 'Lemon Rice', '228.00'), dish('D2', 'Egg Fried Rice', '150.00', 'egg'), dish('D3', 'Veg Thali', '409.00')])], total: 1, limit: 5, offset: 0, applied: { city: 'Bengaluru', diet: 'nonveg', request_diet: 'veg', allergens: ['dairy'], include_closed: false } }))
    })
    vi.stubGlobal('fetch', f)
    wrap(<SearchResults args={{ q: 'biryani', diet: 'veg', max_dish_price: 300, exclude_allergens: ['dairy'] }} />)
    expect(await screen.findByText('Lemon Rice')).toBeInTheDocument()
    expect(screen.queryByText('Egg Fried Rice')).toBeNull()
    expect(screen.queryByText('Veg Thali')).toBeNull()
    const url = String(f.mock.calls.find((c) => String(c[0]).includes('/api/restaurants'))?.[0])
    expect(url).toContain('diet=veg')
    expect(url).toContain('max_dish_price=300')
    expect(url).toContain('exclude_allergens=dairy')
    expect(screen.getByLabelText('Filters applied')).toHaveTextContent('Vegetarian only')
    expect(screen.getByText(/matched by NAME/)).toBeInTheDocument()
  })
  it('shows an honest empty state when nothing fits after filtering', async () => {
    vi.stubGlobal('fetch', vi.fn().mockImplementation((url: string) => Promise.resolve(json(url.includes('/api/cart') ? cart : { results: [rest('R1', 'X', [dish('D3', 'Veg Thali', '409.00')])], total: 1, limit: 5, offset: 0, applied: { city: 'Bengaluru', diet: 'nonveg', request_diet: 'veg', allergens: [], include_closed: false } }))))
    wrap(<SearchResults args={{ diet: 'veg', max_dish_price: 300 }} />)
    expect(await screen.findByText('No restaurants match that right now')).toBeInTheDocument()
  })
  it('labels a menu as a filtered menu, not a recommendation', async () => {
    vi.stubGlobal('fetch', vi.fn().mockImplementation((url: string) => Promise.resolve(json(url.includes('/api/cart') ? cart : {
      restaurant: { restaurant_id: 'R1', name: 'Dessert Place', city: 'Bengaluru', cuisine: 'Desserts', rating: 4, price_band: 1, is_open: true, open_hours: '', orderable: true, ordering_note: null },
      items: [{ ...dish('D1', 'Gulab Jamun', '187.00'), jain_friendly: false, allergens: [], orderable: true, unavailable_reason: null }], total: 1, limit: 8, offset: 0 }))))
    wrap(<MenuResults args={{ restaurant_id: 'R1', max_price: 300, diet: 'veg' }} />)
    expect(await screen.findByText('Gulab Jamun')).toBeInTheDocument()
    expect(screen.getByText(/not a list of recommendations/)).toBeInTheDocument()
  })

  it('says when a category word in the search was understood as a cuisine, and still re-checks the dishes against the filters', async () => {
    vi.stubGlobal('fetch', vi.fn().mockImplementation((url: string) => Promise.resolve(json(url.includes('/api/cart') ? cart : {
      results: [rest('R9', 'Sweet Co 9', [dish('D9', 'Gulab Jamun', '124.00'), dish('D8', 'Rasmalai', '399.00')])], total: 1, limit: 5, offset: 0,
      applied: { city: 'Bengaluru', diet: 'veg', request_diet: 'veg', allergens: ['tree_nut'], include_closed: false, dish_category: 'Desserts', available_cuisines: ['Desserts'] } }))))
    wrap(<SearchResults args={{ dish: 'dessert', max_dish_price: 150, diet: 'veg' }} />)
    expect(await screen.findByText('Gulab Jamun')).toBeInTheDocument()
    expect(screen.queryByText('Rasmalai')).toBeNull() // over the stated price: never drawn as a match
    expect(screen.getByText(/understood as a food category: showing dishes from Desserts restaurants/)).toBeInTheDocument()
  })
})
