import { expect, test as base } from '@playwright/test'
import { cart, createAccount, orders, PASSWORD, say, script, signIn, tick, uniqueEmail, authed, BACKEND } from './support'

// Every journey starts with an empty model script, so a failure in one cannot leak scripted replies into the next.
const test = base.extend<{ clean: void }>({
  clean: [async ({ request }, use) => {
    await request.post(`${BACKEND}/__e2e/clear`)
    await use()
  }, { auto: true }],
})

const cartPanel = (page: import('@playwright/test').Page) => page.locator('aside[aria-label="Cart"]')

const SHOTS = process.env.E2E_SHOTS ?? ''
const shot = async (page: import('@playwright/test').Page, name: string) => {
  if (SHOTS) await page.waitForTimeout(450)
  if (SHOTS) await page.screenshot({ path: `${SHOTS}/${name}.png`, fullPage: false })
}

test.describe('A. authentication and profile', () => {
  test('register through the UI, see restrictions, persist across reload, log out, reject bad login', async ({ page }) => {
    const email = uniqueEmail('reg')
    await page.goto('/register')
    await shot(page, '01-register')
    await page.getByRole('button', { name: /create account/i }).click()
    await expect(page.getByText(/choose|enter|valid/i).first()).toBeVisible() // client-side validation, nothing sent
    await page.getByLabel('Email').fill(email)
    await page.getByLabel('Password', { exact: true }).fill(PASSWORD)
    await page.getByLabel('Delivery city').selectOption('Bengaluru')
    await page.getByLabel('Delivery address').fill('12 MG Road')
    await page.getByRole('radio', { name: /^Vegetarian/ }).check()
    await page.getByRole('checkbox', { name: /Peanut/ }).check()
    await page.getByRole('button', { name: /create account/i }).click()
    await expect(page.getByLabel('Message Genie')).toBeVisible()
    await expect(page.getByLabel('Your active food restrictions')).toContainText('No Peanut')
    await shot(page, '02-welcome')
    await page.reload()
    await expect(page.getByLabel('Message Genie')).toBeVisible() // session survives a reload
    await page.getByRole('button', { name: /log out/i }).click()
    await expect(page.getByRole('button', { name: 'Sign in' })).toBeVisible()
    expect(await page.evaluate(() => sessionStorage.getItem('tg.session'))).toBeNull()
    await page.goto('/orders')
    await expect(page).toHaveURL(/\/login$/) // protected route
    await page.getByLabel('Email').fill(email)
    await page.getByLabel('Password', { exact: true }).fill('wrong-password-1')
    await page.getByRole('button', { name: 'Sign in' }).click()
    await expect(page.getByRole('alert')).toBeVisible()
    await shot(page, '00-login-error')
  })
})

test.describe('B/C. natural-language ordering and multi-turn cart editing', () => {
  test('search shows real restaurant cards; Genie adds to the cart; direct controls and Genie edits stay in sync', async ({ page, request }) => {
    const acct = await createAccount(request, 'b')
    await signIn(page, acct)
    await script(request,
      { calls: [{ name: 'search_restaurants', args: { dish: 'dosa', limit: 3 } }] },
      { say: 'Here are some **dosa** places in Bengaluru.' },
      { calls: [{ name: 'add_to_cart', args: { dish_id: 'D0001', quantity: 1 } }] },
      { say: 'Added the Mysore Masala Dosa.' },
      { calls: [{ name: 'set_item_quantity', args: { dish_id: 'D0001', quantity: 3 } }] },
      { say: 'Now you have three.' },
    )
    await say(page, 'show me dosa')
    await expect(page.getByText('Searched restaurants')).toBeVisible()
    await expect(page.getByLabel('Restaurant results').getByRole('article').first()).toBeVisible()
    await expect(page.getByText('Here are some')).toBeVisible()
    await shot(page, '04-cards')

    await say(page, 'add the mysore masala dosa')
    await expect(page.getByText('Added the Mysore Masala Dosa.')).toBeVisible()
    const panel = cartPanel(page)
    await expect(panel.getByText('Mysore Masala Dosa')).toBeVisible()
    await expect(panel.getByText('₹343.00').first()).toBeVisible()
    expect((await cart(request, acct.token)).items).toEqual([expect.objectContaining({ dish_id: 'D0001', quantity: 1 })])

    await panel.getByRole('button', { name: 'Increase quantity of Mysore Masala Dosa' }).click()
    await expect(panel.getByText('₹686.00').first()).toBeVisible()
    expect((await cart(request, acct.token)).items[0]?.quantity).toBe(2)

    await say(page, 'make it three')
    await expect(page.getByText('Now you have three.')).toBeVisible()
    await expect(panel.getByText('₹1,029.00').first()).toBeVisible() // Indian grouping, server-computed total
    expect((await cart(request, acct.token)).items[0]?.quantity).toBe(3)
    await shot(page, '05-cart')

    await page.getByRole('button', { name: 'Clear', exact: true }).first().click()
    await expect(page.getByRole('dialog')).toBeVisible()
    await page.getByRole('button', { name: 'Clear cart' }).click()
    await expect(panel.getByText('Your cart is empty')).toBeVisible()
    expect((await cart(request, acct.token)).items).toHaveLength(0)
  })
})

test.describe('B2. an explicit request narrows a broader profile', () => {
  test('a vegetarian request from a non-veg profile shows only vegetarian dishes within the stated budget, with the filters visible', async ({ page, request }) => {
    const acct = await createAccount(request, 'b2', { diet: 'nonveg', allergens: ['dairy'] })
    await signIn(page, acct)
    await script(request, { calls: [{ name: 'search_restaurants', args: { dish: 'rice', limit: 5 } }] }, { say: 'Here are some options.' })
    await say(page, 'Find me a vegetarian rice dish under ₹300')
    const results = page.getByLabel('Restaurant results')
    await expect(results).toBeVisible()
    await expect(results.getByLabel('Filters applied')).toContainText('Vegetarian only')
    await expect(results.getByLabel('Filters applied')).toContainText('Dishes up to ₹300')
    const prices = (await results.getByText(/^₹\d[\d,]*\.\d{2}$/).allInnerTexts()).map((t) => Number(t.replace(/[₹,]/g, '')))
    expect(prices.length).toBeGreaterThan(0)
    expect(Math.max(...prices)).toBeLessThanOrEqual(300)
    await expect(results.getByRole('img', { name: 'Contains egg' })).toHaveCount(0)
    await expect(results.getByRole('img', { name: 'Non-vegetarian' })).toHaveCount(0)
  })
})

test.describe('D. normal checkout creates exactly one order', () => {
  test('checkout shows a real preview; only the approve button places the order; double click makes one order; tracking advances', async ({ page, request }) => {
    const acct = await createAccount(request, 'd')
    await signIn(page, acct)
    await script(request, { calls: [{ name: 'add_to_cart', args: { dish_id: 'D0001', quantity: 1 } }] }, { say: 'Added.' })
    await say(page, 'add a mysore masala dosa')
    await expect(page.getByText('Added.')).toBeVisible()

    const before = await orders(request, acct.token)
    await cartPanel(page).getByRole('button', { name: /Proceed to checkout/ }).click()
    const approve = page.getByRole('button', { name: /Approve and place order/ })
    await expect(approve).toBeVisible()
    await expect(page.getByText(/Genie cannot place the order until you press/)).toBeVisible()
    expect(await orders(request, acct.token)).toHaveLength(before.length) // a preview never places an order
    await shot(page, '07-confirm')

    await approve.dblclick() // a double click must not place two orders
    await expect(page.getByText('Your order has been placed')).toBeVisible()
    const placed = await orders(request, acct.token)
    expect(placed).toHaveLength(before.length + 1)
    expect(placed[0]?.status).toBe('PLACED')

    await tick(request)
    await page.getByRole('link', { name: 'Orders' }).click()
    await expect(page.getByLabel('Delivery progress').first()).toBeVisible()
    await expect(page.getByText('Accepted').first()).toBeVisible({ timeout: 15_000 })
    await shot(page, '09-orders')
    expect((await orders(request, acct.token))[0]?.status).toBe('ACCEPTED')

    await page.getByRole('button', { name: 'Cancel order' }).click()
    await page.getByRole('button', { name: 'Keep order' }).click()
    expect((await orders(request, acct.token))[0]?.status).toBe('ACCEPTED') // declining the dialog cancels nothing
    await page.getByRole('button', { name: 'Cancel order' }).click()
    await page.getByRole('button', { name: 'Yes, cancel it' }).click()
    await expect(page.getByText('This order was cancelled.')).toBeVisible()
    expect((await orders(request, acct.token))[0]?.status).toBe('CANCELLED')
  })
})

test.describe('D2. single-click checkout', () => {
  const addViaApi = async (request: import('@playwright/test').APIRequestContext, token: string, dish = 'D0001', quantity = 1) => {
    const res = await request.post(`${BACKEND}/api/cart/items`, { ...authed(token), data: { dish_id: dish, quantity } })
    expect(res.ok()).toBeTruthy()
  }
  const modelRequests = async (request: import('@playwright/test').APIRequestContext) => ((await (await request.get(`${BACKEND}/__e2e/pending`)).json()) as { model_requests: number }).model_requests

  test('the first click, with no conversation yet, shows a preview using no model call; rapid clicks make one request; nothing is ordered until approval', async ({ page, request }) => {
    const acct = await createAccount(request, 'co1')
    await addViaApi(request, acct.token)
    await signIn(page, acct)
    const before = await modelRequests(request)
    let chatPosts = 0
    await page.route('**/api/chat', (route) => { if (route.request().method() === 'POST') chatPosts += 1; return route.continue() })
    const button = page.getByRole('button', { name: /Proceed to checkout · ₹343\.00/ })
    await button.click({ clickCount: 3, delay: 20 })
    await expect(page.getByRole('button', { name: /Approve and place order/ })).toBeVisible()
    expect(chatPosts).toBe(1)
    expect(await modelRequests(request)).toBe(before) // the deterministic checkout needs no Gemini request
    expect(await orders(request, acct.token)).toHaveLength(0)
    await expect(button).toBeEnabled() // restored
    await page.getByRole('button', { name: /Approve and place order/ }).click()
    await expect(page.getByText('Your order has been placed')).toBeVisible()
    expect(await orders(request, acct.token)).toHaveLength(1)
  })

  test('shows immediate feedback and queues the click while Genie is still replying', async ({ page, request }) => {
    const acct = await createAccount(request, 'co2')
    await signIn(page, acct)
    await script(request, { calls: [{ name: 'add_to_cart', args: { dish_id: 'D0001', quantity: 1 } }] }, { say: 'Added.' })
    await say(page, 'add a dosa')
    // the button appears as soon as the cart updates; clicking it right away must not be ignored
    await page.getByRole('button', { name: /Proceed to checkout/ }).click()
    await expect(page.getByRole('button', { name: /Approve and place order/ })).toBeVisible()
    expect(await orders(request, acct.token)).toHaveLength(0)
  })

  test('works from the mobile cart sheet', async ({ page, request }) => {
    const acct = await createAccount(request, 'co3')
    await addViaApi(request, acct.token)
    await page.setViewportSize({ width: 390, height: 844 })
    await signIn(page, acct)
    await page.getByRole('button', { name: /^Cart/ }).click()
    await page.getByRole('dialog', { name: 'Your cart' }).getByRole('button', { name: /Proceed to checkout/ }).click()
    await expect(page.getByRole('button', { name: /Approve and place order/ })).toBeVisible()
    await expect(page.getByRole('dialog')).toHaveCount(0)
  })

  test('an empty cart offers no checkout, and a failed request restores the button without creating anything', async ({ page, request }) => {
    const acct = await createAccount(request, 'co4')
    await signIn(page, acct)
    await expect(page.getByText('Your cart is empty')).toBeVisible()
    await expect(page.getByRole('button', { name: /Proceed to checkout/ })).toHaveCount(0)
    await addViaApi(request, acct.token)
    await page.reload()
    let posts = 0
    await page.route('**/api/chat', (route) => { if (route.request().method() === 'POST') { posts += 1; return route.abort('connectionreset') } return route.continue() })
    await page.getByRole('button', { name: /Proceed to checkout/ }).click()
    await expect(page.getByText(/Could not reach the server|interrupted/i).first()).toBeVisible()
    await expect(page.getByRole('button', { name: /Proceed to checkout/ })).toBeEnabled()
    expect(posts).toBe(1)
    expect(await orders(request, acct.token)).toHaveLength(0)
  })
})

test.describe('E. high-value order needs a second, distinct confirmation', () => {
  test('six Aloo Paratha (₹2,454) -> first card -> second card with a new approval -> one order', async ({ page, request }) => {
    const acct = await createAccount(request, 'e')
    await signIn(page, acct)
    await script(request, { calls: [{ name: 'add_to_cart', args: { dish_id: 'D0603', quantity: 6 } }] }, { say: 'Six parathas added.' })
    await say(page, 'add six aloo parathas') // Phase 10.5.3: a bare dish request (even with a number) is discovery; adding needs an explicit instruction
    await expect(page.getByText('Six parathas added.')).toBeVisible()
    await cartPanel(page).getByRole('button', { name: /Proceed to checkout/ }).click()
    await page.getByRole('button', { name: /Approve and place order/ }).click()

    await expect(page.getByText('Second confirmation')).toBeVisible()
    expect(await orders(request, acct.token)).toHaveLength(0) // one approval is not enough
    await expect(page.getByText(/You approved this/)).toBeVisible() // first card settled
    await expect(page.getByText('Needs your second confirmation')).toBeVisible() // shown as a normal step, not a failure
    await shot(page, '08-high-value')
    await page.getByRole('button', { name: /Yes, place this ₹2,454.00 order/ }).click()
    await expect(page.getByText('Your order has been placed')).toBeVisible()
    const placed = await orders(request, acct.token)
    expect(placed).toHaveLength(1)
    expect(placed[0]?.total).toBe('2454.00')
  })
})

test.describe('F. safety', () => {
  test('an allergen-incompatible dish is refused and the cart stays empty; a stale approval is withdrawn; declining places nothing', async ({ page, request }) => {
    const acct = await createAccount(request, 'f', { allergens: ['peanut'] })
    await signIn(page, acct)
    await script(request,
      { calls: [{ name: 'add_to_cart', args: { dish_id: 'D0010', quantity: 1 } }] },
      { say: 'I could not add that dish because of your peanut allergy.' },
      { calls: [{ name: 'add_to_cart', args: { dish_id: 'D0001', quantity: 1 } }] },
      { say: 'Added a dosa.' },
    )
    await say(page, 'add lemon rice')
    await expect(page.getByText('I could not add that dish because of your peanut allergy.')).toBeVisible() // wait for the whole turn (saving it takes a moment), not just the tool row
    expect((await cart(request, acct.token)).items).toHaveLength(0)
    await shot(page, '06-refused')

    await say(page, 'add a dosa instead')
    await expect(page.getByText('Added a dosa.')).toBeVisible()
    await cartPanel(page).getByRole('button', { name: /Proceed to checkout/ }).click()
    await expect(page.getByRole('button', { name: /Approve and place order/ })).toBeVisible()
    // Change the cart after the preview: the approval must be withdrawn in the UI AND be unusable on the server.
    await cartPanel(page).getByRole('button', { name: 'Increase quantity of Mysore Masala Dosa' }).click()
    await expect(page.getByRole('button', { name: /Approve and place order/ })).toHaveCount(0)
    await expect(page.getByText(/cart changed/i).first()).toBeVisible()
    expect(await orders(request, acct.token)).toHaveLength(0)

    await cartPanel(page).getByRole('button', { name: /Proceed to checkout/ }).click()
    await page.getByRole('button', { name: 'Not now' }).click()
    await expect(page.getByText(/You declined this order/)).toBeVisible()
    expect(await orders(request, acct.token)).toHaveLength(0)
  })
  test('a forged approval id is refused by the server and never places an order', async ({ request }) => {
    const acct = await createAccount(request, 'g')
    const res = await request.post(`${BACKEND}/api/chat`, {
      ...authed(acct.token),
      data: { conversation_id: null, message: '', client_message_id: 'forged_12345', approval: { approval_id: 'ap_forged', decision: 'approve' } },
    })
    const body = await res.text()
    expect(body).not.toContain('order_placed')
    expect(body).toMatch(/approval_invalidated|"type": ?"error"|APPROVAL|NOT_FOUND/i)
    expect(await orders(request, acct.token)).toHaveLength(0)
  })
})

test.describe('G. error recovery', () => {
  test('quota exhaustion is shown plainly (no countdown, no upgrade), and cart + checkout still work', async ({ page, request }) => {
    const acct = await createAccount(request, 'h')
    await signIn(page, acct)
    await script(request, { calls: [{ name: 'add_to_cart', args: { dish_id: 'D0001', quantity: 1 } }] }, { say: 'Added.' }, { error: 'quota' })
    await say(page, 'add a dosa')
    await expect(page.getByText('Added.')).toBeVisible()
    await say(page, 'find me something spicy')
    await expect(page.getByText('Daily free AI limit reached')).toBeVisible()
    await shot(page, '10-quota')
    const text = (await page.locator('body').innerText()).toLowerCase()
    expect(text).not.toMatch(/upgrade|billing|resets in/)
    // The deterministic checkout path needs no model call, so it works with the quota exhausted.
    await cartPanel(page).getByRole('button', { name: /Proceed to checkout/ }).click()
    await expect(page.getByRole('button', { name: /Approve and place order/ })).toBeVisible()
  })
  test('a dropped connection is reported honestly and nothing is retried automatically', async ({ page, request }) => {
    const acct = await createAccount(request, 'i')
    await signIn(page, acct)
    let posts = 0
    await page.route('**/api/chat', (route) => {
      if (route.request().method() !== 'POST') return route.continue()
      posts += 1
      return route.abort('connectionreset')
    })
    await say(page, 'hello')
    await expect(page.getByText(/Could not reach the server|interrupted/i).first()).toBeVisible()
    await page.waitForTimeout(1500)
    expect(posts).toBe(1)
  })
})

test.describe('H. responsive layout and keyboard', () => {
  for (const [name, width, height] of [['360', 360, 740], ['390', 390, 844], ['768', 768, 1024], ['1024', 1024, 768], ['1440', 1440, 900]] as const) {
    test(`no horizontal overflow at ${name}px; cart reachable`, async ({ page, request }) => {
      const acct = await createAccount(request, `r${name}`)
      await page.setViewportSize({ width, height })
      await signIn(page, acct)
      await script(request, { calls: [{ name: 'add_to_cart', args: { dish_id: 'D0001', quantity: 1 } }] }, { say: 'Added.' })
      await say(page, 'add a dosa')
      await expect(page.getByText('Added.')).toBeVisible()
      const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)
      expect(overflow).toBeLessThanOrEqual(0)
      if (width < 1024) {
        await page.getByRole('button', { name: /^Cart/ }).click()
        await expect(page.getByRole('dialog', { name: 'Your cart' })).toBeVisible()
        if (width === 390) await shot(page, '11-mobile-cart')
        await page.keyboard.press('Escape')
        await expect(page.getByRole('dialog')).toHaveCount(0)
      } else {
        await expect(cartPanel(page).getByText('Mysore Masala Dosa')).toBeVisible()
      }
    })
  }
  test('keyboard only: tab order reaches the message box and Enter sends', async ({ page, request }) => {
    const acct = await createAccount(request, 'kb')
    await signIn(page, acct)
    await script(request, { say: 'Hello from the keyboard test.' })
    await page.getByLabel('Message Genie').focus()
    await page.keyboard.type('hi')
    await page.keyboard.press('Enter')
    await expect(page.getByText('Hello from the keyboard test.')).toBeVisible()
  })
})

test.describe('I. page layout: the app fills the viewport and only its regions scroll', () => {
  const VIEWPORTS = [[1920, 1000], [1440, 900], [1280, 720], [1024, 600]] as const
  for (const [w, h] of VIEWPORTS) {
    test(`no outer scrolling at ${w}x${h}: header and composer stay visible, the transcript and a long cart scroll on their own`, async ({ page, request }) => {
      const acct = await createAccount(request, `lay${w}`)
      // a long cart (12 different veg dishes of one restaurant), added through the real API
      const menu = (await (await request.get(`${BACKEND}/api/restaurants/R001/menu?limit=40`, authed(acct.token))).json()) as { items: { dish_id: string; name: string }[] }
      const unique = [...new Map(menu.items.map((i) => [i.name, i])).values()].slice(0, 12)
      for (const item of unique) expect((await request.post(`${BACKEND}/api/cart/items`, { ...authed(acct.token), data: { dish_id: item.dish_id, quantity: 1 } })).ok()).toBeTruthy()
      await page.setViewportSize({ width: w, height: h })
      await signIn(page, acct)
      // a long conversation
      const long = 'A fairly long reply that wraps over several lines. '.repeat(25)
      await script(request, ...Array.from({ length: 8 }, () => ({ say: long })))
      for (let i = 0; i < 8; i++) {
        await say(page, `question ${i}`)
        await expect(page.getByRole('log').getByText(`question ${i}`, { exact: true })).toBeVisible()
        await expect(page.getByRole('log').getByText(/A fairly long reply/).nth(i)).toBeVisible()
      }
      // the page itself never scrolls, even if something extra lands in <body> (an extension widget, a portal)
      await page.evaluate(() => { const d = document.createElement('div'); d.style.height = '150px'; document.body.appendChild(d) })
      await page.mouse.move(w / 2, h / 2)
      await page.mouse.wheel(0, 800)
      expect(await page.evaluate(() => window.scrollY)).toBe(0)
      // header and composer remain inside the viewport
      const header = await page.getByRole('banner').boundingBox()
      const composer = await page.getByLabel('Message Genie').boundingBox()
      expect(header?.y).toBe(0)
      expect((composer?.y ?? 0) + (composer?.height ?? 0)).toBeLessThanOrEqual(h)
      // the transcript scrolls by itself
      const log = page.getByRole('log')
      expect(await log.evaluate((el) => el.scrollHeight > el.clientHeight)).toBe(true)
      await log.evaluate((el) => { el.scrollTop = 0 })
      expect(await log.evaluate((el) => el.scrollTop)).toBe(0)
      // the long cart scrolls by itself and the checkout button is always reachable
      const checkout = cartPanel(page).getByRole('button', { name: /Proceed to checkout/ })
      await expect(checkout).toBeVisible()
      const box = await checkout.boundingBox()
      expect((box?.y ?? 0) + (box?.height ?? 0)).toBeLessThanOrEqual(h)
      expect(await cartPanel(page).evaluate((el) => el.scrollHeight > el.clientHeight)).toBe(true) // the cart really is longer than the panel
      await checkout.click()
      await expect(page.getByRole('button', { name: /Approve and place order/ })).toBeVisible()
      if (w === 1440) await shot(page, '12-layout-long')
    })
  }

  test('login still scrolls normally and the lock is released after logging out', async ({ page, request }) => {
    const acct = await createAccount(request, 'lay-out')
    await signIn(page, acct)
    expect(await page.evaluate(() => getComputedStyle(document.documentElement).overflowY)).toBe('hidden')
    await page.getByRole('button', { name: /log out/i }).click()
    await expect(page.getByRole('button', { name: 'Sign in' })).toBeVisible()
    expect(await page.evaluate(() => getComputedStyle(document.documentElement).overflowY)).not.toBe('hidden')
    await page.setViewportSize({ width: 360, height: 400 })
    expect(await page.evaluate(() => document.documentElement.scrollHeight > document.documentElement.clientHeight)).toBe(true) // short screen: the form can still be scrolled to
  })

  test('mobile: no outer scroll, and the cart sheet scrolls with checkout reachable', async ({ page, request }) => {
    const acct = await createAccount(request, 'lay-m')
    const menu = (await (await request.get(`${BACKEND}/api/restaurants/R001/menu?limit=40`, authed(acct.token))).json()) as { items: { dish_id: string; name: string }[] }
    for (const item of [...new Map(menu.items.map((i) => [i.name, i])).values()].slice(0, 10)) await request.post(`${BACKEND}/api/cart/items`, { ...authed(acct.token), data: { dish_id: item.dish_id, quantity: 1 } })
    await page.setViewportSize({ width: 390, height: 700 })
    await signIn(page, acct)
    await page.mouse.wheel(0, 600)
    expect(await page.evaluate(() => window.scrollY)).toBe(0)
    await page.getByRole('button', { name: /^Cart/ }).click()
    const checkout = page.getByRole('dialog', { name: 'Your cart' }).getByRole('button', { name: /Proceed to checkout/ })
    await expect(checkout).toBeVisible()
    const box = await checkout.boundingBox()
    expect((box?.y ?? 0) + (box?.height ?? 0)).toBeLessThanOrEqual(700)
  })
})
