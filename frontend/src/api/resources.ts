/** Thin, typed wrappers over the backend routes (paths verified against backend/app/api/*). */
import type {
  CancelOrderResponse, CartView, ChatStatus, ConversationList, ConversationView, DishStatus, MenuResponse, OrderListResponse, OrderView, ProfileUpdateBody, RegisterBody,
  RestaurantSearchResponse, TokenResponse, UserProfile,
} from '../types/api'
import { request } from './client'

export const authApi = {
  register: (body: RegisterBody) => request<TokenResponse>('/api/auth/register', { method: 'POST', body }),
  login: (email: string, password: string) => request<TokenResponse>('/api/auth/login', { method: 'POST', body: { email, password } }),
  me: (signal?: AbortSignal) => request<UserProfile>('/api/auth/me', { signal }),
  updateProfile: (body: ProfileUpdateBody) => request<UserProfile>('/api/auth/profile', { method: 'PATCH', body }),
}

export const cartApi = {
  get: (signal?: AbortSignal) => request<CartView>('/api/cart', { signal }),
  /** `conversationId`: an Add inside a Genie chat, so the server also applies the allergies stated in that chat. */
  add: (dishId: string, quantity: number, conversationId?: string) =>
    request<CartView>('/api/cart/items', { method: 'POST', body: conversationId ? { dish_id: dishId, quantity, conversation_id: conversationId } : { dish_id: dishId, quantity } }),
  setQuantity: (dishId: string, quantity: number) => request<CartView>(`/api/cart/items/${encodeURIComponent(dishId)}`, { method: 'PATCH', body: { quantity } }),
  remove: (dishId: string) => request<CartView>(`/api/cart/items/${encodeURIComponent(dishId)}`, { method: 'DELETE' }),
  clear: () => request<CartView>('/api/cart', { method: 'DELETE' }),
}

export const ordersApi = {
  list: (limit = 20, signal?: AbortSignal) => request<OrderListResponse>('/api/orders', { query: { limit }, signal }),
  get: (orderId: number, signal?: AbortSignal) => request<OrderView>(`/api/orders/${orderId}`, { signal }),
  cancel: (orderId: number) => request<CancelOrderResponse>(`/api/orders/${orderId}/cancel`, { method: 'POST' }),
}

export const restaurantsApi = {
  search: (query: Record<string, string | number | boolean | string[] | null | undefined>, signal?: AbortSignal) =>
    request<RestaurantSearchResponse>('/api/restaurants', { query, signal }),
  menu: (restaurantId: string, query: Record<string, string | number | boolean | string[] | null | undefined>, signal?: AbortSignal) =>
    request<MenuResponse>(`/api/restaurants/${encodeURIComponent(restaurantId)}/menu`, { query, signal }),
  /** Can these dishes be ordered now? (for the historical cards of a saved chat) */
  dishStatus: (ids: string[], excludeAllergens: string[], signal?: AbortSignal, conversationId?: string) =>
    request<{ dishes: DishStatus[] }>('/api/restaurants/dish-status', { query: { ids: ids.join(','), exclude_allergens: excludeAllergens.length ? excludeAllergens : undefined, conversation_id: conversationId }, signal }),
}

export const chatApi = {
  status: (signal?: AbortSignal) => request<ChatStatus>('/api/chat/status', { signal }),
  list: (limit = 50, signal?: AbortSignal) => request<ConversationList>('/api/chat/conversations', { query: { limit }, signal }),
  conversation: (id: string, signal?: AbortSignal) => request<ConversationView>(`/api/chat/conversations/${encodeURIComponent(id)}`, { signal }),
  remove: (id: string) => request<void>(`/api/chat/conversations/${encodeURIComponent(id)}`, { method: 'DELETE' }),
}
