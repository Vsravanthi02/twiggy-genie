import { expect, test as base, type APIRequestContext, type Page } from '@playwright/test'
import { authed, BACKEND, cart, createAccount, orders, say, script, signIn, type Account } from './support'

const test = base.extend<{ clean: void }>({
  clean: [async ({ request }, use) => {
    await request.post(`${BACKEND}/__e2e/clear`)
    await use()
  }, { auto: true }],
})

const UNCHANGED = "I haven't changed your cart."
const UNVERIFIED = 'Unable to verify current availability and dietary compatibility. Please retry.'
const EGG_FRIED_RICE = 'D1653' // Egg Fried Rice, an open Bengaluru restaurant
const cards = (page: Page) => page.getByLabel('Restaurant results')
const cartPanel = (page: Page) => page.locator('aside[aria-label="Cart"]')

async function seedCart(request: APIRequestContext, acct: Account, dishId: string) {
  expect((await request.post(`${BACKEND}/api/cart/items`, { data: { dish_id: dishId, quantity: 1 }, ...authed(acct.token) })).ok()).toBeTruthy()
}

/** The tester's report: a discovery message, and a model that tries to add (and claims it did). */
async function discovery(page: Page, request: APIRequestContext, message: string, extra: { name: string; args?: Record<string, unknown> }[] = []) {
  await script(request,
    { calls: [{ name: 'search_restaurants', args: { dish: 'egg fried rice', max_dish_price: 500 } }, { name: 'add_to_cart', args: { dish_id: EGG_FRIED_RICE, quantity: 1 } }, ...extra] },
    { say: "Here are some egg fried rice options. I've added Egg Fried Rice to your cart." })
  await say(page, message)
  await expect(page.getByText(/Here are some egg fried rice options\./)).toBeVisible()
}

test.describe('M. discovery never changes the cart; explicit Add does (Phase 10.5.3)', () => {
  test('"I need egg fried rice" shows options, leaves the cart empty, never claims an addition, and the Add button still works', async ({ page, request }) => {
    const acct = await createAccount(request, 'intent', { diet: 'nonveg', allergens: [] })
    await signIn(page, acct)
    await discovery(page, request, 'I need egg fried rice')
    await expect(page.getByText(UNCHANGED, { exact: false })).toBeVisible()
    await expect(page.getByText(/I've added Egg Fried Rice/)).toHaveCount(0) // the false claim never reaches the user
    await expect(page.getByText('Cart left unchanged: you did not ask for this change')).toBeVisible() // plain wording in the trace
    await expect(page.getByText(/Show what you found/)).toHaveCount(0) // never the instruction meant for the model
    await expect(cards(page).getByText('Egg Fried Rice').first()).toBeVisible()
    expect((await cart(request, acct.token)).items).toEqual([])

    // an explicit click is the user's own action: it adds, once eligibility is verified
    const add = cards(page).getByRole('button', { name: /^Add Egg Fried Rice to cart$/ }).first()
    await expect(add).toBeEnabled()
    await add.click()
    await expect(cartPanel(page).getByText('Egg Fried Rice').first()).toBeVisible()
    expect((await cart(request, acct.token)).items).toEqual([expect.objectContaining({ quantity: 1 })])
    expect(await orders(request, acct.token)).toEqual([])
  })

  test('an existing cart is left exactly as it was during discovery, even if the model tries to clear it', async ({ page, request }) => {
    const acct = await createAccount(request, 'intentc', { diet: 'nonveg', allergens: [] })
    await seedCart(request, acct, 'D0001')
    const before = await cart(request, acct.token)
    await signIn(page, acct)
    await discovery(page, request, 'I want egg fried rice.', [{ name: 'clear_cart', args: {} }])
    await expect(page.getByText(UNCHANGED, { exact: false })).toBeVisible()
    const after = await cart(request, acct.token)
    expect(after.items).toEqual(before.items)
    expect(after.version).toBe(before.version)
  })

  test('with an egg allergy: explained, labelled alternatives, and no silent substitution into the cart', async ({ page, request }) => {
    const acct = await createAccount(request, 'intenta', { diet: 'nonveg', allergens: ['egg'] })
    await signIn(page, acct)
    await script(request,
      { calls: [{ name: 'search_restaurants', args: { dish: 'Egg fried rice', max_dish_price: 500 } }] },
      { calls: [{ name: 'add_to_cart', args: { dish_id: 'D0452', quantity: 1 } }] }, // the model "helpfully" substitutes Schezwan Fried Rice
      { say: 'Here are some options for you.' })
    await say(page, 'I need Egg fried rice under 500')
    await expect(page.getByText('Here are some options for you.')).toBeVisible()
    await expect(page.getByRole('heading', { name: /Alternative recommendations/ })).toBeVisible()
    await expect(page.getByText(/I won.t recommend .Egg fried rice./)).toBeVisible()
    expect((await cart(request, acct.token)).items).toEqual([])
  })

  test('an allergy stated later in the same chat disables Add on the earlier cards, and the server refuses a bypassing add', async ({ page, request }) => {
    const acct = await createAccount(request, 'intents', { diet: 'nonveg', allergens: [] })
    await signIn(page, acct)
    await script(request, { calls: [{ name: 'search_restaurants', args: { dish: 'egg fried rice', max_dish_price: 500 } }] }, { say: 'Some egg fried rice options.' })
    await say(page, 'show me egg fried rice under 500')
    await expect(page.getByText('Some egg fried rice options.')).toBeVisible()
    const egg = cards(page).getByRole('button', { name: /^Add Egg Fried Rice to cart$/ }).first()
    await expect(egg).toBeEnabled()
    await script(request, { say: 'Noted, no egg.' })
    await say(page, 'I am allergic to egg')
    await expect(page.getByText('Noted, no egg.')).toBeVisible()
    await expect(egg).toBeDisabled() // the profile is unchanged: the restriction comes from this chat, read by the server
    await expect(cards(page).getByText(/conflicts with your current allergy settings/).first()).toBeVisible()
    const list = await (await request.get(`${BACKEND}/api/chat/conversations`, authed(acct.token))).json() as { conversations: { conversation_id: string }[] }
    const bypass = await request.post(`${BACKEND}/api/cart/items`, { data: { dish_id: EGG_FRIED_RICE, quantity: 1, conversation_id: list.conversations[0]!.conversation_id }, ...authed(acct.token) })
    expect(bypass.status()).toBe(409)
    expect((await cart(request, acct.token)).items).toEqual([])
  })

  test('Add stays disabled when current eligibility cannot be verified, and Retry restores it', async ({ page, request }) => {
    const acct = await createAccount(request, 'intente', { diet: 'nonveg', allergens: [] })
    await signIn(page, acct)
    let fail = true
    await page.route('**/api/restaurants/dish-status**', (route) => (fail ? route.fulfill({ status: 503, body: '{}' }) : route.continue()))
    await script(request, { calls: [{ name: 'search_restaurants', args: { dish: 'egg fried rice', max_dish_price: 500 } }] }, { say: 'Some options.' })
    await say(page, 'show me egg fried rice under 500')
    await expect(page.getByText('Some options.')).toBeVisible()
    await expect(page.getByText(UNVERIFIED).first()).toBeVisible()
    const add = cards(page).getByRole('button', { name: /^Add Egg Fried Rice to cart$/ }).first()
    await expect(add).toBeDisabled()
    fail = false
    await cards(page).getByRole('button', { name: 'Retry' }).first().click()
    await expect(add).toBeEnabled()
    await expect(page.getByText(UNVERIFIED)).toHaveCount(0)
    expect((await cart(request, acct.token)).items).toEqual([])
  })
})
