import { expect, test as base, type APIRequestContext, type Page } from '@playwright/test'
import { authed, BACKEND, cart, createAccount, orders, say, script, signIn, type Account } from './support'

const test = base.extend<{ clean: void }>({
  clean: [async ({ request }, use) => {
    await request.post(`${BACKEND}/__e2e/clear`)
    await use()
  }, { auto: true }],
})

const WARNING = 'This recommendation was made before your preferences changed and conflicts with your current allergy settings.'
const open = (page: Page, name: string) => page.getByRole('list', { name: 'Saved chats' }).getByRole('button', { name: new RegExp(`^${name}`) })

/** Every dish card under the results, as "name | price", in display order: compares CONTENT, not just counts. */
async function cardsOf(page: Page): Promise<string[]> {
  const rows = page.getByLabel('Restaurant results').locator('article li')
  await expect(rows.first()).toBeVisible()
  const out: string[] = []
  for (const row of await rows.all()) {
    out.push(`${await row.locator('span.break-words').innerText()} | ${(await row.getByText(/^₹\d[\d,]*(\.\d{2})?$/).first().innerText())}`)
  }
  return out
}

async function patchProfile(request: APIRequestContext, acct: Account, body: Record<string, unknown>) {
  const res = await request.patch(`${BACKEND}/api/auth/profile`, { data: body, ...authed(acct.token) })
  expect(res.ok()).toBeTruthy()
}

async function recommend(page: Page, request: APIRequestContext, label: string) {
  const acct = await createAccount(request, label, { diet: 'nonveg', allergens: [] })
  await signIn(page, acct)
  await script(request, { calls: [{ name: 'search_restaurants', args: { dish: 'fried rice', max_dish_price: 500 } }] }, { say: 'Here are some fried rice options.' })
  await say(page, 'fried rice under 500')
  await expect(page.getByText('Here are some fried rice options.')).toBeVisible()
  const before = await cardsOf(page)
  expect(before.some((c) => /^Egg Fried Rice/.test(c))).toBeTruthy() // the scenario: egg dishes are among the recommendations
  return { acct, before }
}

const reopen = async (page: Page) => {
  await page.reload()
  await open(page, 'fried rice under 500').click()
  await expect(page.getByText('Here are some fried rice options.')).toBeVisible()
}

test.describe('L. saved recommendations are a record; today\'s eligibility is shown beside them (Phase 10.5.2)', () => {
  test('adding an egg allergy keeps the old cards unchanged, warns on the egg dishes, and disables their Add', async ({ page, request }) => {
    const { acct, before } = await recommend(page, request, 'snap')
    await patchProfile(request, acct, { allergens: ['egg'] })
    await reopen(page)
    expect(await cardsOf(page)).toEqual(before) // same dishes, same prices, same order
    const egg = page.getByLabel('Restaurant results').locator('article li', { has: page.locator('span.break-words', { hasText: /^Egg Fried Rice/ }) }).first()
    await expect(egg.getByText(WARNING)).toBeVisible()
    await expect(egg.getByRole('button', { name: /^Add Egg Fried Rice/ })).toBeDisabled()
    const other = page.getByLabel('Restaurant results').locator('article li', { has: page.locator('span.break-words', { hasText: /^Schezwan Fried Rice$/ }) }).first()
    await expect(other.getByRole('button', { name: /^Add Schezwan Fried Rice/ })).toBeEnabled()
    await expect(other.getByText(WARNING)).toHaveCount(0)
    expect((await cart(request, acct.token)).items).toEqual([])

    // survives a backend restart, and a log out / log in
    expect((await request.post(`${BACKEND}/__e2e/restart`)).ok()).toBeTruthy()
    await reopen(page)
    expect(await cardsOf(page)).toEqual(before)
    await page.getByRole('button', { name: /log out/i }).click()
    await signIn(page, acct)
    await open(page, 'fried rice under 500').click()
    expect(await cardsOf(page)).toEqual(before)
    await expect(page.getByText(WARNING).first()).toBeVisible()
    expect(await orders(request, acct.token)).toEqual([])
  })

  test('a new message after the change uses the current profile, and the old reply stays as it was', async ({ page, request }) => {
    const { acct, before } = await recommend(page, request, 'snapn')
    await patchProfile(request, acct, { allergens: ['egg'] })
    await reopen(page)
    await script(request, { calls: [{ name: 'search_restaurants', args: { dish: 'fried rice', max_dish_price: 500 } }] }, { say: 'Updated options for you.' })
    await say(page, 'show me fried rice again')
    await expect(page.getByText('Updated options for you.')).toBeVisible()
    const lists = page.getByLabel('Restaurant results')
    await expect(lists).toHaveCount(2)
    const newer = await lists.nth(1).locator('article li span.break-words').allInnerTexts()
    expect(newer.length).toBeGreaterThan(0)
    expect(newer.some((n) => /egg/i.test(n))).toBeFalsy()
    const older = await lists.nth(0).locator('article li span.break-words').allInnerTexts()
    expect(older).toEqual(before.map((c) => c.split(' | ')[0]))
  })

  test('the server refuses the conflicting dish even if the UI were bypassed', async ({ page, request }) => {
    const { acct } = await recommend(page, request, 'snapb')
    await patchProfile(request, acct, { allergens: ['egg'] })
    const view = await (await request.get(`${BACKEND}/api/chat/conversations`, authed(acct.token))).json() as { conversations: { conversation_id: string }[] }
    const conv = await (await request.get(`${BACKEND}/api/chat/conversations/${view.conversations[0]!.conversation_id}`, authed(acct.token))).json() as { messages: { tools: { snapshot?: { results?: { matching_dishes: { dish_id: string; veg_type: string }[] }[] } }[] | null }[] }
    const eggId = conv.messages.flatMap((m) => m.tools ?? []).flatMap((t) => t.snapshot?.results ?? []).flatMap((r) => r.matching_dishes).find((d) => d.veg_type === 'egg')!.dish_id
    const add = await request.post(`${BACKEND}/api/cart/items`, { data: { dish_id: eggId, quantity: 1 }, ...authed(acct.token) })
    expect(add.status()).toBe(409)
    expect(((await add.json()) as { detail: { code: string } }).detail.code).toBe('ALLERGEN_VIOLATION')
  })
})
