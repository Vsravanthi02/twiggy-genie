import { expect, test as base, type Page } from '@playwright/test'
import { BACKEND, createAccount, say, script, signIn } from './support'

const test = base.extend<{ clean: void }>({
  clean: [async ({ request }, use) => {
    await request.post(`${BACKEND}/__e2e/clear`)
    await use()
  }, { auto: true }],
})

const open = (page: Page, name: string) => page.getByRole('list', { name: 'Saved chats' }).getByRole('button', { name: new RegExp(`^${name}`) })
const top = async (loc: ReturnType<Page['locator']>) => (await loc.first().boundingBox())!.y

/** The tester's exact scenario: non-vegetarian, egg allergy, "Egg fried rice under 500". */
async function ask(page: Page, request: import('@playwright/test').APIRequestContext, label: string) {
  const acct = await createAccount(request, label, { diet: 'nonveg', allergens: ['egg'] })
  await signIn(page, acct)
  await script(request, { calls: [{ name: 'search_restaurants', args: { dish: 'Egg fried rice', max_dish_price: 500 } }] }, { say: 'Here are some options for you.' })
  await say(page, 'I need Egg fried rice under 500')
  await expect(page.getByText('Here are some options for you.')).toBeVisible()
}

async function expectPresentation(page: Page) {
  const explanation = page.getByText(/I won.t recommend .Egg fried rice./)
  const none = page.getByText('No exact matches found')
  const heading = page.getByRole('heading', { name: /Alternative recommendations — Fried rice without listed egg allergens/ })
  const cards = page.getByLabel('Restaurant results')
  await expect(explanation).toBeVisible()
  await expect(none).toBeVisible()
  await expect(heading).toBeVisible()
  await expect(cards).toBeVisible()
  // explanation first, then the failed-exact note, then the labelled alternatives
  expect(await top(explanation)).toBeLessThan(await top(none))
  expect(await top(none)).toBeLessThan(await top(heading))
  expect(await top(heading)).toBeLessThan(await top(cards))
  // the alternatives are the same family, within the limits, and never contain egg
  await expect(cards.getByText('Schezwan Fried Rice').first()).toBeVisible()
  await expect(cards.getByRole('img', { name: 'Contains egg' })).toHaveCount(0)
  await expect(cards.getByText(/Egg Fried Rice/)).toHaveCount(0)
  await expect(page.getByText(/Kung Pao|Chilli Paneer|Hakka Noodles/)).toHaveCount(0)
  const prices = (await cards.getByText(/^₹\d[\d,]*\.\d{2}$/).allInnerTexts()).map((t) => Number(t.replace(/[₹,]/g, '')))
  expect(prices.length).toBeGreaterThan(0)
  expect(Math.max(...prices)).toBeLessThanOrEqual(500)
  await expect(page.getByLabel('Restaurant results').getByText(/not an exact match/).first()).toBeVisible()
}

test.describe('K. explanation first, labelled alternatives (Phase 10.5.1)', () => {
  test('the explanation precedes labelled same-family alternatives, the trace stays visible, and the order survives refresh and a backend restart', async ({ page, request }) => {
    await ask(page, request, 'alt')
    await expect(page.getByText('Searched restaurants').first()).toBeVisible()
    await expect(page.getByText('Looked for related dishes')).toBeVisible()
    await expect(page.getByRole('region', { name: 'Restaurant results' })).toHaveCount(1) // one card list: no duplicates
    await expect(page.getByText(/won.t recommend/)).toHaveCount(1) // the explanation is not duplicated
    await expect(page.getByText(/medical guarantee/)).toBeVisible()
    await expectPresentation(page)

    await page.reload()
    await open(page, 'I need Egg fried rice').click()
    await expectPresentation(page)

    expect((await request.post(`${BACKEND}/__e2e/restart`)).ok()).toBeTruthy()
    await page.reload()
    await open(page, 'I need Egg fried rice').click()
    await expectPresentation(page)
  })

  test('mobile: the same order, and no horizontal overflow', async ({ page, request }) => {
    await page.setViewportSize({ width: 390, height: 800 })
    await ask(page, request, 'altm')
    await expectPresentation(page)
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBeTruthy()
  })

  test('exact matches are labelled as matching dishes, not as alternatives', async ({ page, request }) => {
    const acct = await createAccount(request, 'altx', { diet: 'nonveg', allergens: [] })
    await signIn(page, acct)
    await script(request, { calls: [{ name: 'search_restaurants', args: { dish: 'Schezwan fried rice', max_dish_price: 500 } }] }, { say: 'Here you go.' })
    await say(page, 'Schezwan fried rice under 500')
    await expect(page.getByRole('heading', { name: 'Matching dishes' })).toBeVisible()
    await expect(page.getByText(/Alternative recommendations/)).toHaveCount(0)
    await expect(page.getByText('Looked for related dishes')).toHaveCount(0)
    expect(await top(page.getByText('Here you go.'))).toBeLessThan(await top(page.getByRole('heading', { name: 'Matching dishes' })))
  })
})
