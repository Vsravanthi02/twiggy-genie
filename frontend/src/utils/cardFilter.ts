/**
 * Defensive filtering of recommendation cards. The server already applies these limits (the backend adds the user's stated diet, allergies and
 * budget to every search and menu call, and the REST re-fetch forwards the same arguments); this module checks the returned dishes AGAIN against
 * those arguments so an over-budget, wrong-diet or allergen-listing dish can never be drawn as a "match", whatever the data path.
 */
import type { DishSummary, MenuItem, RestaurantResult } from '../types/api'
import { allergenLabel } from './constants'

export type ToolArgs = Record<string, unknown>

interface Checkable {
  price: string
  veg_type: string
  jain_friendly?: boolean
  allergens?: string[]
}

const num = (v: unknown): number | null => {
  const n = typeof v === 'number' ? v : typeof v === 'string' ? Number(v) : NaN
  return Number.isFinite(n) ? n : null
}

/** Compare prices as paise (integers) so no float rounding can let a dish slip over a limit. */
const paise = (v: string | number): number => Math.round(Number(v) * 100)

export function maxPriceOf(args: ToolArgs): number | null {
  return num(args.max_dish_price) ?? num(args.max_price)
}

export function dishFits(args: ToolArgs, dish: Checkable): boolean {
  const cap = maxPriceOf(args)
  if (cap !== null && paise(dish.price) > paise(cap)) return false
  const diet = args.diet
  if (diet === 'veg' && dish.veg_type !== 'veg') return false
  if (diet === 'eggetarian' && dish.veg_type !== 'veg' && dish.veg_type !== 'egg') return false
  if (diet === 'jain' && (dish.veg_type !== 'veg' || dish.jain_friendly === false)) return false
  const excluded = Array.isArray(args.exclude_allergens) ? (args.exclude_allergens as unknown[]).filter((a): a is string => typeof a === 'string') : []
  if (excluded.length && dish.allergens?.some((a) => excluded.includes(a))) return false
  return true
}

/** Keep only fitting dishes; drop restaurants left with none. */
export function filterRestaurants(args: ToolArgs, results: RestaurantResult[]): RestaurantResult[] {
  return results
    .map((r) => ({ ...r, matching_dishes: r.matching_dishes.filter((d: DishSummary) => dishFits(args, d)) }))
    .filter((r) => r.matching_dishes.length > 0)
}

export const filterMenu = (args: ToolArgs, items: MenuItem[]): MenuItem[] => items.filter((i) => dishFits(args, i))

const DIET_TEXT: Record<string, string> = { veg: 'Vegetarian only', jain: 'Jain only', eggetarian: 'Vegetarian or egg', nonveg: 'Any diet' }

/** Plain-language chips describing exactly which filters this card list was fetched with. */
export function describeFilters(args: ToolArgs): string[] {
  const chips: string[] = []
  if (typeof args.dish === 'string' && args.dish) chips.push(`Dish: ${args.dish}`)
  if (typeof args.cuisine === 'string' && args.cuisine) chips.push(`Cuisine: ${args.cuisine}`)
  if (typeof args.q === 'string' && args.q) chips.push(`Restaurant name contains “${args.q}”`)
  if (typeof args.diet === 'string' && DIET_TEXT[args.diet]) chips.push(DIET_TEXT[args.diet] as string)
  const cap = maxPriceOf(args)
  if (cap !== null) chips.push(`Dishes up to ₹${cap}`)
  if (Array.isArray(args.exclude_allergens) && args.exclude_allergens.length) chips.push(`No ${(args.exclude_allergens as string[]).map(allergenLabel).join(', ')}`)
  return chips
}

/** True when restaurants were matched by NAME only, so the dishes shown are not a dish-name match for anything the user typed. */
export const matchedByNameOnly = (args: ToolArgs): boolean => typeof args.q === 'string' && !!args.q && !(typeof args.dish === 'string' && args.dish)
