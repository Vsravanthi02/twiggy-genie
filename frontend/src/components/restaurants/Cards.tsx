/**
 * Restaurant and dish cards. All data comes from the real REST endpoints; there are no photographs because the dataset has none, so each card
 * uses a small original icon by cuisine (clearly an illustration, never presented as a photo of the place or the dish).
 */
import { Clock, Flame, IceCream, Leaf, Plus, Soup, Star, Store, Utensils, Check, Drumstick } from 'lucide-react'
import { useEffect, useState } from 'react'
import { ApiError } from '../../api/client'
import { restaurantsApi } from '../../api/resources'
import { useCart } from '../../context/CartContext'
import type { MenuItem, MenuResponse, RestaurantResult, RestaurantSearchResponse } from '../../types/api'
import { allergenLabel } from '../../utils/constants'
import { describeFilters, filterMenu, filterRestaurants, matchedByNameOnly } from '../../utils/cardFilter'
import { formatINR } from '../../utils/currency'
import { useConversationScope } from '../chat/conversationScope'
import { Badge, Banner, Spinner } from '../common/ui'

const CUISINE_ICON: Record<string, typeof Utensils> = { Desserts: IceCream, Chinese: Soup, 'Street Food': Flame, 'South Indian': Leaf }

export function CuisineIcon({ cuisine, className = 'size-5' }: { cuisine: string; className?: string }) {
  const Icon = CUISINE_ICON[cuisine] ?? Utensils
  return <Icon className={className} aria-hidden="true" />
}

/** The conventional veg / egg / non-veg marker, with a text alternative (never colour alone). */
export function VegMark({ type }: { type: string }) {
  const map: Record<string, { c: string; t: string }> = { veg: { c: 'border-green-700 text-green-700', t: 'Vegetarian' }, egg: { c: 'border-amber-600 text-amber-600', t: 'Contains egg' }, nonveg: { c: 'border-red-700 text-red-700', t: 'Non-vegetarian' } }
  const m = map[type] ?? map.veg!
  return (
    <span title={m.t} className={`inline-flex size-4 shrink-0 items-center justify-center rounded-sm border-2 ${m.c}`}>
      <span className="size-2 rounded-full bg-current" aria-hidden="true" />
      <span className="sr-only">{m.t}</span>
    </span>
  )
}

function AddButton({ dishId, name, disabled }: { dishId: string; name: string; disabled?: boolean }) {
  const cart = useCart()
  const { conversationId } = useConversationScope() // inside a Genie chat: the server applies that chat's stated allergies too
  const [state, setState] = useState<'idle' | 'adding' | 'added'>('idle')
  const [error, setError] = useState<string | null>(null)
  async function add() {
    setState('adding')
    setError(null)
    const failure = await cart.add(dishId, 1, conversationId ?? undefined)
    if (failure) {
      setError(failure)
      setState('idle')
    } else {
      setState('added')
      setTimeout(() => setState('idle'), 1800)
    }
  }
  return (
    <div className="shrink-0 text-right">
      <button type="button" onClick={add} disabled={disabled || state === 'adding' || cart.busy} aria-label={`Add ${name} to cart`}
        className="inline-flex min-h-9 items-center gap-1 rounded-lg border border-brand-600 bg-white px-2.5 text-xs font-bold text-brand-800 hover:bg-brand-50 disabled:cursor-not-allowed disabled:opacity-50">
        {state === 'added' ? <Check className="size-3.5" aria-hidden="true" /> : <Plus className="size-3.5" aria-hidden="true" />}
        {state === 'added' ? 'Added' : 'Add'}
      </button>
      {error && <p role="alert" className="mt-1 max-w-52 text-left text-xs font-medium text-danger">{error}</p>}
    </div>
  )
}

export function DishRow({ dish }: { dish: { dish_id: string; name: string; price: string; veg_type: string; prep_minutes: number; rating: number; spice_level: number; jain_friendly?: boolean; allergens?: string[]; orderable?: boolean; reason?: string | null; warning?: string; note?: string; checking?: boolean } }) {
  const blocked = dish.orderable === false
  return (
    <li className={`flex items-start justify-between gap-3 py-2.5 ${blocked ? 'opacity-70' : ''}`}>
      <div className="min-w-0">
        <p className="flex items-center gap-2 font-medium"><VegMark type={dish.veg_type} /><span className="break-words">{dish.name}</span></p>
        <p className="mt-0.5 flex flex-wrap items-center gap-x-3 gap-y-0.5 text-xs text-muted">
          <span className="font-semibold text-ink">{formatINR(dish.price)}</span>
          <span className="inline-flex items-center gap-1"><Clock className="size-3" aria-hidden="true" />{dish.prep_minutes} min prep</span>
          <span className="inline-flex items-center gap-1"><Star className="size-3" aria-hidden="true" />{dish.rating.toFixed(1)}</span>
          {dish.spice_level >= 3 && <span className="inline-flex items-center gap-1"><Flame className="size-3" aria-hidden="true" />Spicy</span>}
          {dish.jain_friendly && <Badge tone="success">Jain friendly</Badge>}
        </p>
        {dish.allergens && dish.allergens.length > 0 && <p className="mt-0.5 text-xs text-muted">Listed allergens: {dish.allergens.map(allergenLabel).join(', ')}</p>}
        {blocked && <p className="mt-0.5 text-xs font-medium text-warning">{dish.warning ?? `Not available for you: ${dish.reason ?? 'it does not match your preferences'}`}</p>}
        {dish.note && <p className="mt-0.5 text-xs text-muted">{dish.note}</p>}
      </div>
      <AddButton dishId={dish.dish_id} name={dish.name} disabled={blocked || dish.checking} />
    </li>
  )
}

export type ResultKind = 'alternative' | 'related'

/** "from ₹X" only when X is a price the card actually shows; a cheaper dish that is not shown is named as such (Phase 10.6.1). */
function priceSummary(r: RestaurantResult): string {
  const shown = r.matching_dishes.slice(0, 3).map((d) => Number(d.price))
  const cheapest = Number(r.min_eligible_price)
  return shown.length && cheapest < Math.min(...shown) ? `cheapest ${formatINR(r.min_eligible_price)} (not shown)` : `from ${formatINR(r.min_eligible_price)}`
}

export function RestaurantCard({ r, kind, current, historical }: { r: RestaurantResult; kind?: ResultKind; current?: (dishId: string, shownPrice: string) => { orderable?: boolean; warning?: string; note?: string; checking?: boolean }; historical?: boolean }) {
  return (
    <article className="rounded-xl border border-line bg-white p-3.5">
      <header className="flex items-start gap-3">
        <span className="flex size-10 shrink-0 items-center justify-center rounded-xl bg-brand-100 text-brand-800"><CuisineIcon cuisine={r.cuisine} /></span>
        <div className="min-w-0 flex-1">
          <h3 className="break-words font-bold leading-tight">{r.name}</h3>
          <p className="mt-0.5 flex flex-wrap items-center gap-x-3 gap-y-0.5 text-xs text-muted">
            <span>{r.cuisine}</span>
            <span className="inline-flex items-center gap-1"><Star className="size-3" aria-hidden="true" />{r.rating.toFixed(1)}</span>
            <span aria-label={`Price band ${r.price_band} of 4`}>{'₹'.repeat(r.price_band)}</span>
            <span className="inline-flex items-center gap-1"><Clock className="size-3" aria-hidden="true" />~{r.eta.eta_minutes} min{r.eta.is_estimate ? ' (estimate)' : ''}</span>
          </p>
        </div>
        <Badge tone={r.orderable ? 'success' : 'warning'}>{r.orderable ? 'Open' : r.is_open ? 'Not in your city' : 'Closed'}</Badge>
      </header>
      <p className="mt-1.5 text-xs text-muted">{kind
        ? `${kind === 'alternative' ? 'Alternative' : 'Related'} dishes here (not an exact match for your request), ${priceSummary(r)}`
        : historical
          ? `${r.eligible_dish_count} dishes matched when this reply was made, ${priceSummary(r)}`
          : `${r.eligible_dish_count} dishes fit your preferences, ${priceSummary(r)}`}</p>
      <ul className="mt-1 divide-y divide-line">{r.matching_dishes.slice(0, 3).map((d) => <DishRow key={d.dish_id} dish={{ ...d, ...current?.(d.dish_id, d.price) }} />)}</ul>
    </article>
  )
}

type Query = Record<string, string | number | boolean | string[] | null | undefined>
const SEARCH_KEYS = ['q', 'dish', 'city', 'cuisine', 'min_rating', 'max_dish_price', 'max_price_band', 'diet', 'exclude_allergens', 'max_eta_minutes', 'include_closed', 'sort', 'limit', 'offset']
const MENU_KEYS = ['q', 'max_price', 'min_rating', 'min_spice', 'max_spice', 'diet', 'jain_only', 'exclude_allergens', 'include_incompatible', 'sort', 'limit', 'offset']

export function FilterChips({ args, caption }: { args: Record<string, unknown>; caption?: string }) {
  const chips = describeFilters(args)
  if (!chips.length) return null
  const list = <ul aria-label="Filters applied" className="flex flex-wrap gap-1.5">{chips.map((c) => <li key={c}><Badge>{c}</Badge></li>)}</ul>
  return caption ? <div className="space-y-1"><p className="text-xs text-muted">{caption}</p>{list}</div> : list
}

export function pick(args: Record<string, unknown>, keys: string[]): Query {
  const out: Query = {}
  for (const k of keys) {
    const v = args[k]
    if (typeof v === 'string' || typeof v === 'number' || typeof v === 'boolean') out[k] = v
    else if (Array.isArray(v) && v.every((x) => typeof x === 'string')) out[k] = v as string[]
  }
  return out
}

/** Re-reads the same query Genie ran (same arguments) through the REST API, so the cards show real, current data. */
export function SearchResults({ args, kind }: { args: Record<string, unknown>; kind?: ResultKind }) {
  const [data, setData] = useState<RestaurantSearchResponse | null>(null)
  const [error, setError] = useState<string | null>(null)
  const key = JSON.stringify(args)
  useEffect(() => {
    const c = new AbortController()
    restaurantsApi.search({ ...pick(args, SEARCH_KEYS), limit: 5 }, c.signal).then(setData).catch((e: unknown) => {
      if (!(e instanceof DOMException)) setError(e instanceof ApiError ? e.message : 'Could not load the restaurants.')
    })
    return () => c.abort()
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key])
  if (error) return <Banner tone="warning">{error}</Banner>
  if (!data) return <Spinner label="Loading restaurants" />
  const results = filterRestaurants(args, data.results)
  if (results.length === 0) {
    return (
      <Banner tone="info" title="No restaurants match that right now">
        Nothing fits your diet{data.applied.allergens.length ? ` and allergies (${data.applied.allergens.map(allergenLabel).join(', ')})` : ''} in {data.applied.city} with those filters. Try relaxing the price or cuisine; your safety settings stay on.
      </Banner>
    )
  }
  return (
    <section aria-label="Restaurant results" className="space-y-2.5">
      <p className="flex items-center gap-1.5 text-xs font-medium text-muted"><Store className="size-3.5" aria-hidden="true" />Showing {results.length} of {data.total} restaurants that fit these filters</p>
      <FilterChips args={args} />
      {data.applied.dish_category && <p className="text-xs text-muted">“{String(args.dish)}” was understood as a food category: showing dishes from {data.applied.dish_category} restaurants.</p>}
      {matchedByNameOnly(args) && <p className="text-xs text-muted">These restaurants were matched by NAME. A restaurant's name does not tell you what it serves, so the dishes below are its top-rated dishes that fit your limits, not a match for a dish name.</p>}
      {results.map((r) => <RestaurantCard key={r.restaurant_id} r={r} kind={kind} />)}
    </section>
  )
}

export function MenuResults({ args }: { args: Record<string, unknown> }) {
  const [data, setData] = useState<MenuResponse | null>(null)
  const [error, setError] = useState<string | null>(null)
  const restaurantId = typeof args.restaurant_id === 'string' ? args.restaurant_id : null
  const key = JSON.stringify(args)
  useEffect(() => {
    if (!restaurantId) return
    const c = new AbortController()
    restaurantsApi.menu(restaurantId, { ...pick(args, MENU_KEYS), limit: 8 }, c.signal).then(setData).catch((e: unknown) => {
      if (!(e instanceof DOMException)) setError(e instanceof ApiError ? e.message : 'Could not load the menu.')
    })
    return () => c.abort()
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key])
  if (!restaurantId) return null
  if (error) return <Banner tone="warning">{error}</Banner>
  if (!data) return <Spinner label="Loading menu" />
  const items: MenuItem[] = filterMenu(args, data.items)
  return (
    <section aria-label={`Menu of ${data.restaurant.name}`} className="rounded-xl border border-line bg-white p-3.5">
      <h3 className="flex items-center gap-2 font-bold"><Drumstick className="size-4 text-brand-700" aria-hidden="true" />{data.restaurant.name} <span className="text-xs font-normal text-muted">· {data.restaurant.cuisine}</span></h3>
      <p className="mt-0.5 text-xs font-medium text-muted">Menu of one restaurant, shown only for the limits below. This is not a list of recommendations.</p>
      <FilterChips args={args} />
      {data.restaurant.ordering_note && <p className="mt-1 text-xs text-warning">{data.restaurant.ordering_note}</p>}
      {items.length === 0 ? <p className="mt-2 text-sm text-muted">No dishes here fit your preferences with those filters.</p> : (
        <ul className="mt-1 divide-y divide-line">
          {items.map((i) => <DishRow key={i.dish_id} dish={{ ...i, reason: i.unavailable_reason?.message }} />)}
        </ul>
      )}
      <p className="mt-1.5 text-xs text-muted">Showing {items.length} of {data.total} dishes at this restaurant. Allergen details come from the restaurant's listed information; this is not a medical guarantee.</p>
    </section>
  )
}
