import { expect, test as base, type Page } from '@playwright/test'
import { authed, BACKEND, cart, createAccount, say, script, signIn } from './support'

/** Phase 10.6.1: earlier recommendations are history. A changed profile or a diet stated in the chat is applied to what is shown and offered NOW. */
const test = base.extend<{ clean: void }>({
  clean: [async ({ request }, use) => {
    await request.post(`${BACKEND}/__e2e/clear`)
    await use()
  }, { auto: true }],
})

const ASK = 'Show me egg fried rice under 500.'
const STALE = 'Here are egg fried rice options under ₹500:\n- Egg Fried Rice from Urban Point 115: ₹272.00\nShall I add the Egg Fried Rice from Urban Point 115?'
const cards = (page: Page) => page.getByLabel('Restaurant results')

test.describe('N. fresh, currently eligible recommendations (Phase 10.6.1)', () => {
  test('after an egg allergy is added, repeating the request searches again and never repeats or offers the old egg dishes', async ({ page, request }) => {
    const acct = await createAccount(request, 'fresh', { diet: 'nonveg', allergens: [] })
    await signIn(page, acct)
    await script(request, { calls: [{ name: 'search_restaurants', args: { dish: 'egg fried rice', max_dish_price: 500 } }] }, { say: STALE })
    await say(page, ASK)
    await expect(page.getByText(/Shall I add the Egg Fried Rice from Urban Point 115\?/)).toBeVisible()

    expect((await request.patch(`${BACKEND}/api/auth/profile`, { data: { allergens: ['egg'] }, ...authed(acct.token) })).ok()).toBeTruthy()
    await script(request, { say: STALE }, { say: STALE }) // a careless model answers from history, twice
    await say(page, ASK)
    await expect(page.getByText(/I won't recommend “egg fried rice”: it lists egg, which your profile asks me to avoid\./)).toBeVisible()
    await expect(page.getByText(/Your settings changed since my earlier suggestions, so I searched again with your current settings\./)).toBeVisible()
    await expect(page.getByText(/Shall I add the Egg Fried Rice from Urban Point 115\?/)).toHaveCount(1) // only in the first, unchanged reply
    // the first reply's cards stay as they were, but their Add buttons follow today's profile
    const oldAdd = cards(page).first().getByRole('button', { name: /^Add Egg Fried Rice to cart$/ }).first()
    await expect(oldAdd).toBeDisabled()
    expect((await cart(request, acct.token)).items).toEqual([])
  })

  test('"Jain only" in the chat blocks the earlier non-Jain cards and the chat\'s Add, but never changes the profile', async ({ page, request }) => {
    const acct = await createAccount(request, 'jainchat', { diet: 'nonveg', allergens: [] })
    await signIn(page, acct)
    await script(request, { calls: [{ name: 'search_restaurants', args: { dish: 'schezwan fried rice' } }] }, { say: 'Here are some schezwan fried rice options.' })
    await say(page, 'show me schezwan fried rice')
    const add = cards(page).first().getByRole('button', { name: /^Add Schezwan Fried Rice to cart$/ }).first()
    await expect(add).toBeEnabled()

    await script(request, { say: 'Noted: Jain only.' })
    await say(page, 'Jain only please')
    await expect(page.getByText('Noted: Jain only.')).toBeVisible()
    await expect(add).toBeDisabled() // today's check for this chat: not Jain-friendly
    await expect(cards(page).first().getByText(/conflicts with your current dietary preference/).first()).toBeVisible()

    const conversations = await (await request.get(`${BACKEND}/api/chat/conversations`, authed(acct.token))).json()
    const cid = conversations.conversations[0].conversation_id
    const direct = await request.post(`${BACKEND}/api/cart/items`, { data: { dish_id: 'D0452', quantity: 1, conversation_id: cid }, ...authed(acct.token) })
    expect(direct.status()).toBe(409)
    expect((await direct.json()).detail.code).toBe('DIET_VIOLATION')
    expect((await cart(request, acct.token)).items).toEqual([])
    const me = await (await request.get(`${BACKEND}/api/auth/me`, authed(acct.token))).json()
    expect(me.diet).toBe('nonveg') // the chat's restriction never touched the stored profile
  })
})
