import { expect, type APIRequestContext, type Page } from '@playwright/test'

export const BACKEND = 'http://127.0.0.1:8765'
export const PASSWORD = 'correct-horse-9'

let counter = 0
export const uniqueEmail = (label: string): string => `${label}-${Date.now()}-${counter++}@example.com`

export type Step = { say: string } | { calls: { name: string; args?: Record<string, unknown> }[]; text?: string } | { error: 'quota' | 'unavailable' }

/** Queue scripted model replies on the test backend. */
export async function script(request: APIRequestContext, ...steps: Step[]): Promise<void> {
  const res = await request.post(`${BACKEND}/__e2e/script`, { data: { steps } })
  expect(res.ok()).toBeTruthy()
}

export async function tick(request: APIRequestContext): Promise<void> {
  expect((await request.post(`${BACKEND}/__e2e/tick`)).ok()).toBeTruthy()
}

export interface Account { email: string; token: string }

/** Create an account straight through the real API (journey A tests the registration UI itself). */
export async function createAccount(request: APIRequestContext, label: string, over: Record<string, unknown> = {}): Promise<Account> {
  const email = uniqueEmail(label)
  const res = await request.post(`${BACKEND}/api/auth/register`, {
    data: { email, password: PASSWORD, delivery_address: '12 MG Road', city: 'Bengaluru', diet: 'veg', allergens: [], ...over },
  })
  expect(res.ok()).toBeTruthy()
  const body = (await res.json()) as { access_token: string }
  return { email, token: body.access_token }
}

export async function signIn(page: Page, account: { email: string }): Promise<void> {
  await page.goto('/login')
  await page.getByLabel('Email').fill(account.email)
  await page.getByLabel('Password', { exact: true }).fill(PASSWORD)
  await page.getByRole('button', { name: 'Sign in' }).click()
  await expect(page.getByLabel('Message Genie')).toBeVisible()
}

export const authed = (token: string) => ({ headers: { Authorization: `Bearer ${token}` } })

export async function orders(request: APIRequestContext, token: string): Promise<{ order_id: number; status: string; total: string }[]> {
  const res = await request.get(`${BACKEND}/api/orders`, authed(token))
  return ((await res.json()) as { orders: { order_id: number; status: string; total: string }[] }).orders
}

export async function cart(request: APIRequestContext, token: string): Promise<{ items: { dish_id: string; quantity: number }[]; total: string; version: number }> {
  return (await (await request.get(`${BACKEND}/api/cart`, authed(token))).json()) as never
}

/** Send a chat message once the composer is ready. While a turn is still finishing (its text may already be on screen), the composer shows
 *  "Stop waiting for Genie" and ignores Enter; "Send message" is back only when the turn has ended. Waiting for it makes consecutive messages
 *  deterministic instead of racing the end of the previous turn. */
export async function say(page: Page, text: string): Promise<void> {
  await expect(page.getByRole('button', { name: 'Send message', exact: true })).toBeVisible()
  const box = page.getByLabel('Message Genie')
  await box.fill(text)
  await box.press('Enter')
}
