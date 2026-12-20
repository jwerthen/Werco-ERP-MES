import { test, expect, TEST_USERS, loginAs } from './fixtures';

test.describe('Work order entry guardrails', () => {
  test.beforeEach(async ({ page }) => {
    await loginAs(page, TEST_USERS.admin);
  });

  test('new work order shows unit, PO, and notes hints', async ({ page }) => {
    await page.goto('/work-orders/new');
    await expect(page.getByLabel('Unit #', { exact: true })).toHaveAttribute('placeholder', '3');
    await expect(page.getByText(/Bare number like 3, not Unit 3/)).toBeVisible();
    await expect(page.getByLabel('Customer PO #', { exact: true })).toHaveAttribute(
      'placeholder',
      'Customer PO, not a W- job number'
    );
    await expect(page.getByText(/customer's purchase order, not a Werco W- job number/)).toBeVisible();
    await expect(page.getByLabel('Notes', { exact: true })).toHaveAttribute(
      'placeholder',
      'Serial TU-J-3125-A01'
    );
    await expect(page.getByText(/Serial only, like Serial TU-J-3125-A01/)).toBeVisible();
  });

  test('near-matching customer name warns and does not rewrite the typed value', async ({ page, request }) => {
    const api = process.env.E2E_API_URL || 'http://127.0.0.1:8000/api/v1';
    const tokenResponse = await request.post(`${api}/auth/login`, {
      form: { username: TEST_USERS.admin.email, password: TEST_USERS.admin.secret },
    });
    expect(tokenResponse.ok()).toBeTruthy();
    const token = (await tokenResponse.json()).access_token as string;
    const unique = `W12 Near ${Date.now()}`;
    const created = await request.post(`${api}/customers/`, {
      headers: { Authorization: `Bearer ${token}` },
      data: { name: unique },
    });
    expect(created.ok()).toBeTruthy();

    await page.goto('/work-orders/new');
    const customer = page.getByLabel('Customer Name', { exact: true });
    await expect(customer).toBeVisible();
    await customer.fill(unique.toLowerCase());
    await expect(page.getByText(/Nearly matches/)).toBeVisible({ timeout: 5000 });
    await expect(customer).toHaveValue(unique.toLowerCase());
    await expect(page.getByRole('button', { name: unique })).toBeVisible();
    await expect(page.getByRole('button', { name: 'Keep typed name' })).toBeVisible();
  });

  test('successful create clears the autosaved draft', async ({ page }) => {
    await page.goto('/work-orders/new');
    await expect(page.getByRole('button', { name: 'Save draft now', exact: true })).toBeEnabled();
    const part = page.getByRole('combobox', { name: /^Part/ });
    await part.fill('WERCO-001');
    const option = page.getByRole('option').filter({ hasText: /WERCO-001/ }).first();
    test.skip(!(await option.isVisible({ timeout: 5000 }).catch(() => false)), 'seeded part WERCO-001 is missing');
    await option.click();
    await page.getByLabel('Notes', { exact: true }).fill(`Draft cleanup ${Date.now()}`);
    await page.getByRole('button', { name: 'Save draft now', exact: true }).click();
    await expect(page.getByText(/Draft saved \d/)).toBeVisible();
    await page.getByRole('button', { name: /create work order/i }).click();
    await page.waitForURL(/\/work-orders\/\d+/);
    await page.goto('/work-orders/new');
    await expect(page.getByRole('button', { name: 'Resume draft', exact: true })).toHaveCount(0);
  });

  test('laser nest import defaults to draft with an optional release toggle', async ({ page }) => {
    await page.goto('/work-orders');
    await page.getByRole('button', { name: /import nest package/i }).click();
    await expect(page.getByText(/creates a new draft laser cutting work order/i)).toBeVisible();
    await expect(page.getByRole('checkbox', { name: /release immediately/i })).not.toBeChecked();
  });

  test('unstarted released work order can return to draft', async ({ page }) => {
    await page.goto('/work-orders?status=released');
    const view = page.getByRole('link', { name: /^View / }).first();
    test.skip(!(await view.isVisible({ timeout: 5000 }).catch(() => false)), 'no released work order');
    await view.click();
    await page.waitForURL(/\/work-orders\/\d+/);
    const button = page.getByRole('button', { name: /return to draft/i });
    if (!(await button.isVisible().catch(() => false))) {
      test.skip(true, 'released job already has recorded work');
    }
    await button.click();
    await page.getByRole('dialog').getByRole('button', { name: /^Return to Draft$/ }).click();
    await expect(page.getByText(/draft/i).first()).toBeVisible();
  });
});
