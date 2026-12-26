/**
 * Typed contracts of the Twiggy Genie backend, written from its Pydantic schemas (backend/app/schemas/*).
 * Money values are decimal STRINGS from the server (for example "343.00"): the frontend never does arithmetic on them.
 */

export type Diet = 'veg' | 'jain' | 'eggetarian' | 'nonveg'
export type Allergen = 'dairy' | 'egg' | 'gluten' | 'peanut' | 'shellfish' | 'soy' | 'tree_nut'

export interface UserProfile {
  id: number
  email: string
  city: string | null
  delivery_address: string | null
  diet: Diet
  allergens: string[]
  default_budget: string | null
  lat: number | null
  lng: number | null
}

export interface TokenResponse {
  access_token: string
  token_type: string
  user: UserProfile
}

export interface RegisterBody {
  email: string
  password: string
  delivery_address: string
  city: string
  diet: Diet
  allergens: string[]
  default_budget?: string | null
}

export interface ProfileUpdateBody {
  delivery_address?: string
  city?: string
  diet?: Diet
  allergens?: string[]
  default_budget?: string | null
}

// ---- cart ---------------------------------------------------------------------------------------------------------
export interface CartIssue {
  code: string
  message: string
  dish_id: string | null
  conflicting_allergens: string[]
  blocking: boolean
}

export interface CartLine {
  dish_id: string
  name: string
  veg_type: string
  unit_price: string
  quantity: number
  line_total: string
  compatible: boolean
  issue: CartIssue | null
}

export interface Eta {
  distance_km: number
  preparation_minutes: number
  travel_minutes: number
  eta_minutes: number
  location_source: string
  is_estimate: boolean
}

export interface CartView {
  cart_id: number | null
  version: number | null
  restaurant: { restaurant_id: string; name: string; city: string; is_open: boolean } | null
  items: CartLine[]
  item_count: number
  total: string
  budget: { default_budget: string | null; remaining: string | null; over_budget: boolean | null }
  high_value: boolean
  high_value_threshold: string
  eta: Eta | null
  issues: CartIssue[]
  ready_for_checkout: boolean
}

// ---- restaurants and menus ------------------------------------------------------------------------------------------
export interface DishSummary {
  dish_id: string
  name: string
  price: string
  veg_type: string
  spice_level: number
  prep_minutes: number
  rating: number
}

export interface RestaurantResult {
  restaurant_id: string
  name: string
  city: string
  cuisine: string
  rating: number
  price_band: number
  is_open: boolean
  open_hours: string
  orderable: boolean
  eta: Eta
  eligible_dish_count: number
  min_eligible_price: string
  matching_dishes: DishSummary[]
}

export interface RestaurantSearchResponse {
  results: RestaurantResult[]
  total: number
  limit: number
  offset: number
  applied: { city: string; diet: string; request_diet: string | null; allergens: string[]; include_closed: boolean; dish_category?: string | null; available_cuisines?: string[] }
}

export interface MenuItem {
  dish_id: string
  name: string
  veg_type: string
  jain_friendly: boolean
  spice_level: number
  allergens: string[]
  price: string
  prep_minutes: number
  rating: number
  orderable: boolean
  unavailable_reason: { code: string; message: string; conflicting_allergens: string[] } | null
}

export interface MenuResponse {
  restaurant: { restaurant_id: string; name: string; city: string; cuisine: string; rating: number; price_band: number; is_open: boolean; open_hours: string; orderable: boolean; ordering_note: string | null }
  items: MenuItem[]
  total: number
  limit: number
  offset: number
  diet: string
  allergens: string[]
  eta_travel: Eta
}

// ---- orders -------------------------------------------------------------------------------------------------------
export type OrderStatus = 'PLACED' | 'ACCEPTED' | 'PREPARING' | 'OUT_FOR_DELIVERY' | 'DELIVERED' | 'CANCELLED'

export interface OrderItemView {
  dish_id: string
  name: string
  unit_price: string
  quantity: number
  line_total: string
}

export interface OrderView {
  order_id: number
  status: OrderStatus
  restaurant: { restaurant_id: string; name: string }
  items: OrderItemView[]
  total: string
  delivery_city: string
  delivery_address: string | null
  eta_minutes: number
  estimated_delivery_at: string
  created_at: string
  updated_at: string
  cancellable: boolean
}

export interface OrderListResponse {
  orders: OrderView[]
  total: number
  limit: number
  offset: number
}

export interface CancelOrderResponse {
  order: OrderView
  already_cancelled: boolean
}

// ---- chat (non-stream endpoints) ------------------------------------------------------------------------------------
export interface ChatStatus {
  available: boolean
  reason: 'disabled' | 'no_api_key' | 'invalid_configuration' | null
  model: string | null
}

/** Phase 10.5.1 (additive): what kind of result a search was. Absent in chats saved before it existed. */
export interface SearchOutcome {
  role: 'primary' | 'alternative' | 'related'
  total: number
  requested?: string | null
  relaxed_to?: string | null
  label?: string | null
  diagnosis?: { cause: string; [key: string]: unknown }
}

/** Phase 10.5.2 (additive): the result cards exactly as they were shown when the reply was made. A historical record: never re-fetched, never authoritative. */
export interface ResultSnapshot {
  kind: 'search' | 'menu'
  total: number
  applied?: { city?: string | null; diet?: string | null; request_diet?: string | null; allergens?: string[] | null; dish_category?: string | null }
  results?: RestaurantResult[]
  restaurant?: MenuResponse['restaurant']
  items?: MenuItem[]
}

/** Whether a dish can be ordered NOW (today's profile, restaurant and price). Current-action metadata, separate from the historical card. */
export interface DishStatus {
  dish_id: string
  orderable: boolean
  price: string | null
  reason: { code: string; message: string; conflicting_allergens: string[] } | null
}

export interface SavedToolCall {
  name: string
  status: 'ok' | 'error' | 'refused' | 'running'
  arguments: Record<string, unknown>
  duration_ms: number | null
  summary: string | null
  error_code: string | null
  message: string | null
  initiated_by: string | null
  outcome?: SearchOutcome | null
  snapshot?: ResultSnapshot | null
}

export interface ConversationView {
  conversation_id: string
  title: string
  updated_at: string | null
  approval_state: string
  pending: { approval_id: string; stage: 'initial' | 'challenge'; total: string; currency: string; expires_at: string; high_value: boolean } | null
  explicit_budget_inr: string | null
  session_allergens: string[]
  /** Set when an order preview that was open before a server restart has been invalidated. */
  restore_notice: string | null
  messages: { role: 'user' | 'assistant'; text: string; turn_id: string; ts: string; kind: 'message' | 'approval'; status: 'pending' | 'done' | 'failed' | 'interrupted'; tools: SavedToolCall[] | null }[]
}

export interface ConversationSummary {
  conversation_id: string
  title: string
  created_at: string
  updated_at: string
  message_count: number
}

export interface ConversationList {
  conversations: ConversationSummary[]
  total: number
  limit: number
  offset: number
}

/** The backend's structured error body: {"detail": {"code", "message", "details"}} (or a plain string / FastAPI validation list). */
export interface ErrorBody {
  code: string
  message: string
  details: Record<string, unknown>
}
