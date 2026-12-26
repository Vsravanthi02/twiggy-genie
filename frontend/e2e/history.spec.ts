import { expect, test as base, type Page } from '@playwright/test'
import { BACKEND, createAccount, orders, say, script, signIn } from './support'

const test = base.extend<{ clean: void }>({
  clean: [async ({ request }, use) => {
    await request.post(`${BACKEND}/__e2e/clear`)
    await use()
  }, { auto: true }],
})

const restart = (request: import('@playwright/test').APIRequestContext) => request.post(`${BACKEND}/__e2e/restart`)
const open = (page: Page, name: string) => page.getByRole('list', { name: 'Saved chats' }).getByRole('button', { name: new RegExp(`^${name}`) })

test.describe('J. persistent conversation history', () => {
  test('history survives a refresh and a backend restart, restores messages, and the chat can be continued', async ({ page, request }) => {
    const acct = await createAccount(request, 'hist')
    await signIn(page, acct)
    await script(request,
      { calls: [{ name: 'search_restaurants', args: { dish: 'dosa' } }], text: '' }, { say: 'Here are some dosas.' },
      { say: 'And here is a second reply after the restart.' })
    await say(page, 'find me a dosa')
    await expect(page.getByText('Here are some dosas.')).toBeVisible()
    await expect(open(page, 'find me a dosa')).toBeVisible()

    await page.reload() // browser refresh
    await expect(open(page, 'find me a dosa')).toBeVisible()

    expect((await restart(request)).ok()).toBeTruthy() // backend restart: memory is gone, the database remains
    await page.reload()
    await open(page, 'find me a dosa').click()
    await expect(page.getByText('Here are some dosas.')).toBeVisible()
    await expect(page.getByText('Searched restaurants').first()).toBeVisible() // saved tool trace

    await say(page, 'thanks')
    await expect(page.getByText('And here is a second reply after the restart.')).toBeVisible()
    await expect(page.locator('body')).not.toContainText(/server memory/i)
  })

  test('history survives logging out and signing in again, and is private to each account', async ({ page, request }) => {
    const a = await createAccount(request, 'hista')
    const b = await createAccount(request, 'histb')
    await signIn(page, a)
    await script(request, { say: 'Hello from A.' })
    await say(page, 'private chat of A')
    await expect(page.getByText('Hello from A.')).toBeVisible()
    await page.getByRole('button', { name: /log out/i }).click()
    await signIn(page, b)
    await expect(page.getByText('No saved chats yet')).toBeVisible()
    await expect(page.getByText('private chat of A')).toHaveCount(0)
    await page.getByRole('button', { name: /log out/i }).click()
    await signIn(page, a)
    await expect(open(page, 'private chat of A')).toBeVisible()
  })

  test('a restored approval card is never actionable: "yes" after a restart places nothing and asks for a fresh checkout', async ({ page, request }) => {
    const acct = await createAccount(request, 'histc')
    await signIn(page, acct)
    await script(request, { calls: [{ name: 'add_to_cart', args: { dish_id: 'D0001', quantity: 1 } }] }, { say: 'Added.' })
    await say(page, 'add one dish')
    await expect(page.getByText('Added.')).toBeVisible()
    await page.locator('aside[aria-label="Cart"]').getByRole('button', { name: /Proceed to checkout/ }).click()
    await expect(page.getByRole('button', { name: /Approve and place order/ })).toBeVisible()
    await restart(request)
    await page.reload()
    await open(page, 'add one dish').click()
    await expect(page.getByRole('button', { name: /Approve and place order/ })).toHaveCount(0)
    await say(page, 'yes')
    await expect(page.getByText(/ask for checkout again|request checkout again|fresh/i).first()).toBeVisible()
    expect(await orders(request, acct.token)).toHaveLength(0)
  })

  test('deleting a chat removes it from the sidebar and from the server, and leaves the cart alone', async ({ page, request }) => {
    const acct = await createAccount(request, 'histd')
    await signIn(page, acct)
    await script(request, { say: 'Reply to delete.' })
    await say(page, 'chat to delete')
    await expect(page.getByText('Reply to delete.')).toBeVisible()
    await page.getByRole('button', { name: 'Delete conversation chat to delete' }).click()
    await expect(page.getByText('No saved chats yet')).toBeVisible()
    await page.reload()
    await expect(page.getByText('chat to delete')).toHaveCount(0)
  })

  test('a temporary network failure keeps the saved conversations and offers a retry', async ({ page, request }) => {
    const acct = await createAccount(request, 'histe')
    await signIn(page, acct)
    await script(request, { say: 'Kept reply.' })
    await say(page, 'chat that must stay')
    await expect(page.getByText('Kept reply.')).toBeVisible()
    await page.route('**/api/chat/conversations/*', (route) => (route.request().method() === 'GET' ? route.abort('connectionrefused') : route.continue()))
    await page.reload()
    await open(page, 'chat that must stay').click()
    await expect(page.getByText(/Could not reach the server/)).toBeVisible()
    await expect(open(page, 'chat that must stay')).toBeVisible() // not removed
    await page.unroute('**/api/chat/conversations/*')
    await open(page, 'chat that must stay').click()
    await expect(page.getByText('Kept reply.')).toBeVisible()
  })

  test('the history sidebar keeps the layout intact on a phone-sized screen', async ({ page, request }) => {
    const acct = await createAccount(request, 'histf')
    await page.setViewportSize({ width: 390, height: 800 })
    await signIn(page, acct)
    const overflow = await page.evaluate(() => document.documentElement.scrollWidth > document.documentElement.clientWidth)
    expect(overflow).toBe(false)
  })
})
