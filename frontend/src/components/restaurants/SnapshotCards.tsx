/**
 * Phase 10.5.2: result cards drawn from the SAVED snapshot of what was shown when the reply was made. A chat is a record: changing the profile
 * (diet, allergies, budget, city) must not change what an earlier reply showed, so nothing here re-runs the search or re-filters with today's profile.
 *
 * What CAN change is whether a shown dish can be ordered now. That is fetched separately (GET /api/restaurants/dish-status, today's profile, restaurant
 * and price) and shown as a warning next to the unchanged card, with the Add button disabled when the dish is known to be incompatible. It is never
 * authoritative either: the cart and checkout re-check everything on the server.
 *
 * Phase 10.5.3: that check FAILS CLOSED. Add stays disabled while today's eligibility is being checked and whenever it could not be verified (with a
 * retry), and is enabled only by a successful answer for exactly this user, this profile and these dishes. A profile change, another user or another chat
 * starts a fresh check; an answer that arrives for an earlier key is ignored.
 */
import { Drumstick, History, Loader2, RotateCw, Store } from 'lucide-react'
import { useCallback, useEffect, useState } from 'react'
import { restaurantsApi } from '../../api/resources'
import { useAuthUser } from '../../context/AuthContext'
import { useConversationScope, type ConversationScope } from '../chat/conversationScope'
import type { DishStatus, ResultSnapshot, UserProfile } from '../../types/api'
import { matchedByNameOnly } from '../../utils/cardFilter'
import { formatINR } from '../../utils/currency'
import { Banner } from '../common/ui'
import { DishRow, FilterChips, RestaurantCard, type ResultKind } from './Cards'

const WARNING: Record<string, string> = {
  ALLERGEN_VIOLATION: 'This recommendation was made before your preferences changed and conflicts with your current allergy settings.',
  DIET_VIOLATION: 'This recommendation was made before your preferences changed and conflicts with your current dietary preference.',
  RESTAURANT_CLOSED: 'Not orderable right now: the restaurant is closed.',
  CITY_MISMATCH: 'Not orderable now: this restaurant is outside your current delivery city.',
  DISH_NOT_FOUND: 'This dish is no longer available.',
}

const paise = (v: string): number => Math.round(Number(v) * 100)

/** Pure: today's ordering status for one shown dish, as display props (warning, disabled Add, current price note). */
export function currentStatus(status: DishStatus | undefined, shownPrice: string): { orderable?: boolean; warning?: string; note?: string; checking?: boolean } {
  if (!status) return {}
  const out: { orderable?: boolean; warning?: string; note?: string } = { orderable: status.orderable }
  if (!status.orderable && status.reason) out.warning = WARNING[status.reason.code] ?? status.reason.message
  if (status.price !== null && paise(status.price) !== paise(shownPrice)) out.note = `Current price ${formatINR(status.price)} (the price above is from when this was recommended).`
  return out
}

const allergensOf = (args: Record<string, unknown>): string[] => (Array.isArray(args.exclude_allergens) ? (args.exclude_allergens as unknown[]).filter((a): a is string => typeof a === 'string') : [])

export const UNVERIFIED = 'Unable to verify current availability and dietary compatibility. Please retry.'

/** Whose view this is: the user AND every profile field the server checks, so a profile edit (or another user) never reuses an earlier answer. */
export const viewerKey = (u: UserProfile | null): string =>
  u ? [u.id, u.city ?? '', u.diet, [...u.allergens].sort().join('+'), u.default_budget ?? '', u.lat ?? '', u.lng ?? ''].join('|') : 'anonymous'

export type Eligibility = { state: 'loading' | 'ok' | 'error'; byId: Record<string, DishStatus>; retry: () => void }

/** Pure: the display props for one card given the check's state. Anything but a successful answer that covers this dish keeps Add disabled. */
export function eligibilityFor(e: Pick<Eligibility, 'state' | 'byId'>, dishId: string, shownPrice: string): ReturnType<typeof currentStatus> {
  if (e.state !== 'ok') return { checking: true }
  const s = e.byId[dishId]
  return s ? currentStatus(s, shownPrice) : { orderable: false, warning: UNVERIFIED }
}

/** Today's status for the given dishes. Allergies stated in the chat are applied by the SERVER from the user's own conversation (`scope`), whatever the
 * client sends; the restriction of the original search is sent too and can only add to them. A profile change never lifts either. */
export function useDishStatus(ids: string[], excludeAllergens: string[], viewer: string, scope: ConversationScope = { conversationId: null, revision: 0 }): Eligibility {
  const [attempt, setAttempt] = useState(0)
  // the chat's own restrictions are part of the key too: a finished turn (which may have added an allergy) makes every earlier answer stale
  const key = `${viewer}#${scope.conversationId ?? '-'}:${scope.revision}#${ids.join(',')}|${excludeAllergens.join(',')}#${attempt}`
  // the answer is stored WITH the key it was fetched for: under any other key it simply does not apply (no reset race, no reuse across users/profiles)
  const [result, setResult] = useState<{ key: string; state: 'ok' | 'error'; byId: Record<string, DishStatus> } | null>(null)
  useEffect(() => {
    if (!ids.length) return
    const c = new AbortController()
    restaurantsApi.dishStatus(ids, excludeAllergens, c.signal, scope.conversationId ?? undefined)
      .then((r) => { if (!c.signal.aborted) setResult({ key, state: 'ok', byId: Object.fromEntries(r.dishes.map((d) => [d.dish_id, d])) }) })
      .catch(() => { if (!c.signal.aborted) setResult({ key, state: 'error', byId: {} }) })
    return () => c.abort()
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key])
  const retry = useCallback(() => setAttempt((n) => n + 1), [])
  if (!ids.length) return { state: 'ok', byId: {}, retry }
  if (!result || result.key !== key) return { state: 'loading', byId: {}, retry }
  return { state: result.state, byId: result.byId, retry }
}

/** One line above the cards: checking, or could-not-verify with a retry. Nothing when today's check succeeded. */
function EligibilityNotice({ e }: { e: Eligibility }) {
  if (e.state === 'loading') {
    return <p role="status" className="flex items-center gap-1.5 text-xs text-muted"><Loader2 className="size-3.5 animate-spin" aria-hidden="true" />Checking current availability and dietary compatibility…</p>
  }
  if (e.state === 'error') {
    return (
      <div role="alert" className="flex flex-wrap items-center gap-2 rounded-lg border border-amber-300 bg-amber-50 px-3 py-2 text-xs font-medium text-ink">
        <span>{UNVERIFIED}</span>
        <button type="button" onClick={e.retry} className="inline-flex items-center gap-1 rounded-md border border-line bg-white px-2 py-1 font-bold hover:bg-stone-50">
          <RotateCw className="size-3" aria-hidden="true" />Retry
        </button>
      </div>
    )
  }
  return null
}

/** Phase 10.6.1: the chips say what THIS reply searched with; whether a dish can be ordered now is shown on each dish (from today's profile and chat). */
const HISTORY_CAPTION = 'Filters used for this reply (what you can order now is shown on each dish):'

export function SnapshotSearchResults({ snapshot, args, kind }: { snapshot: ResultSnapshot; args: Record<string, unknown>; kind?: ResultKind }) {
  const results = snapshot.results ?? []
  const ids = results.flatMap((r) => r.matching_dishes.map((d) => d.dish_id))
  const eligibility = useDishStatus(ids, allergensOf(args), viewerKey(useAuthUser()), useConversationScope())
  if (results.length === 0) {
    return <Banner tone="info" title="No restaurants matched">Nothing matched these filters when this reply was made.</Banner>
  }
  return (
    <section aria-label="Restaurant results" className="space-y-2.5">
      <p className="flex items-center gap-1.5 text-xs font-medium text-muted"><Store className="size-3.5" aria-hidden="true" />Showing {results.length} of {snapshot.total} restaurants that matched these filters when this reply was made</p>
      <FilterChips args={args} caption={HISTORY_CAPTION} />
      {snapshot.applied?.dish_category && <p className="text-xs text-muted">“{String(args.dish)}” was understood as a food category: showing dishes from {snapshot.applied.dish_category} restaurants.</p>}
      {matchedByNameOnly(args) && <p className="text-xs text-muted">These restaurants were matched by NAME. A restaurant's name does not tell you what it serves, so the dishes below are its top-rated dishes that fit your limits, not a match for a dish name.</p>}
      <EligibilityNotice e={eligibility} />
      {results.map((r) => <RestaurantCard key={r.restaurant_id} r={r} kind={kind} historical current={(id, price) => eligibilityFor(eligibility, id, price)} />)}
    </section>
  )
}

export function SnapshotMenuResults({ snapshot, args }: { snapshot: ResultSnapshot; args: Record<string, unknown> }) {
  const items = snapshot.items ?? []
  const eligibility = useDishStatus(items.map((i) => i.dish_id), allergensOf(args), viewerKey(useAuthUser()), useConversationScope())
  const restaurant = snapshot.restaurant
  if (!restaurant) return null
  return (
    <section aria-label={`Menu of ${restaurant.name}`} className="rounded-xl border border-line bg-white p-3.5">
      <h3 className="flex items-center gap-2 font-bold"><Drumstick className="size-4 text-brand-700" aria-hidden="true" />{restaurant.name} <span className="text-xs font-normal text-muted">· {restaurant.cuisine}</span></h3>
      <p className="mt-0.5 text-xs font-medium text-muted">Menu of one restaurant, shown only for the limits below. This is not a list of recommendations.</p>
      <FilterChips args={args} caption={HISTORY_CAPTION} />
      {items.length > 0 && <div className="mt-2"><EligibilityNotice e={eligibility} /></div>}
      {items.length === 0 ? <p className="mt-2 text-sm text-muted">No dishes here fit your preferences with those filters.</p> : (
        <ul className="mt-1 divide-y divide-line">
          {items.map((i) => {
            const now = eligibilityFor(eligibility, i.dish_id, i.price)
            return <DishRow key={i.dish_id} dish={{ ...i, reason: i.unavailable_reason?.message, ...now, orderable: now.orderable ?? i.orderable }} />
          })}
        </ul>
      )}
      <p className="mt-1.5 text-xs text-muted">Showing {items.length} of {snapshot.total} dishes at this restaurant. Allergen details come from the restaurant's listed information; this is not a medical guarantee.</p>
    </section>
  )
}

/** For replies saved before cards were stored with the chat: say so plainly instead of re-creating cards from today's data. */
export function SnapshotUnavailable() {
  return (
    <p className="flex items-start gap-1.5 rounded-lg border border-line bg-stone-50 px-3 py-2 text-xs text-muted" data-testid="snapshot-unavailable">
      <History className="mt-0.5 size-3.5 shrink-0" aria-hidden="true" />
      The original result cards for this earlier reply were not saved, so they are not shown (showing today's results here could misrepresent what was recommended). The reply text above is unchanged; ask Genie again for current options.
    </p>
  )
}
