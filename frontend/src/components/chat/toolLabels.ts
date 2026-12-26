import type { ToolOrigin } from '../../hooks/chatState'

/** Human wording for each real tool name. The real tool name is always available under "Technical details". */
export const TOOL_LABELS: Record<string, { running: string; done: string }> = {
  search_restaurants: { running: 'Searching restaurants', done: 'Searched restaurants' },
  get_menu: { running: 'Reading the restaurant menu', done: 'Read the restaurant menu' },
  add_to_cart: { running: 'Adding an item to your cart', done: 'Added an item to your cart' },
  view_cart: { running: 'Checking your cart', done: 'Checked your cart' },
  preview_order: { running: 'Preparing your order preview', done: 'Prepared your order preview' },
  place_order: { running: 'Placing your approved order', done: 'Placed your approved order' },
  track_order: { running: 'Checking delivery status', done: 'Checked delivery status' },
  cancel_order: { running: 'Cancelling the order', done: 'Cancelled the order' },
  set_item_quantity: { running: 'Updating the quantity', done: 'Updated the quantity' },
  remove_item: { running: 'Removing an item', done: 'Removed an item' },
  replace_item: { running: 'Replacing an item', done: 'Replaced an item' },
  clear_cart: { running: 'Clearing your cart', done: 'Cleared your cart' },
  list_my_orders: { running: 'Looking up your recent orders', done: 'Looked up your recent orders' },
  set_explicit_budget: { running: 'Noting your budget', done: 'Noted your budget' },
  add_session_allergy: { running: 'Noting your allergy', done: 'Noted your allergy' },
}

export const labelFor = (name: string, state: 'running' | 'done'): string => TOOL_LABELS[name]?.[state] ?? name.replace(/_/g, ' ')

export const ORIGIN_TEXT: Record<ToolOrigin, { label: string; hint: string }> = {
  public_mcp: { label: 'MCP tool', hint: 'One of the eight public tools served at /mcp' },
  internal: { label: 'Genie internal', hint: 'A Genie-only tool that reuses the commerce services (not a public MCP tool)' },
  fallback: { label: 'Related search', hint: 'Run automatically by the system, with all of your limits, after the exact search found nothing' },
  checkout: { label: 'Checkout', hint: 'Run by the server after your own approval; the AI model cannot place orders' },
}

/** User-facing wording for backend error codes that matter to a shopper. Unknown codes fall back to the server's own message. */
export const FRIENDLY_ERRORS: Record<string, string> = {
  LLM_QUOTA_EXHAUSTED: 'The free AI usage limit for today has been reached. Your cart is saved and you can still review it, check out and track orders.',
  LLM_RATE_LIMITED: 'Genie is temporarily busy. Please try again shortly.',
  LLM_QUEUE_FULL: 'Genie is handling a lot of requests right now. Please try again shortly.',
  LLM_TIMEOUT: 'Genie took too long to answer. Please try again.',
  LLM_UNAVAILABLE: 'Genie is temporarily unavailable. Please try again shortly.',
  LLM_AUTH_ERROR: 'Genie is not configured correctly right now. Your cart and orders still work.',
  LLM_MODEL_UNAVAILABLE: 'Genie’s language model is not available right now. Your cart and orders still work.',
  TURN_TIMEOUT: 'That took too long, so Genie stopped. Please check your cart and orders, then try again.',
  AGENT_ITERATION_LIMIT: 'Genie reached its step limit for one message. Please try asking in a simpler way.',
}

/**
 * Plain wording for the cart-safety refusals (Phase 10.5.3). The server's own message for these codes is an instruction to the AI model, so the trace shows
 * this instead; the code and the raw message stay under "Technical details".
 */
export const CART_REFUSALS: Record<string, string> = {
  CART_MUTATION_NOT_AUTHORIZED: 'Cart left unchanged: you did not ask for this change',
  CART_REFERENCE_AMBIGUOUS: 'Cart left unchanged: it was not clear which dish you meant',
  CART_MUTATION_ALREADY_DONE: 'Not repeated: that change was already made',
  CHECKOUT_NOT_REQUESTED: 'No order preview: you have not asked to check out',
}

export const traceErrorText = (code: string, message: string): string => CART_REFUSALS[code] ?? message
