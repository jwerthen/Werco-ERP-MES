import { test, expect, TEST_USERS, loginAs } from './fixtures';

const API = process.env.E2E_API_URL || 'http://127.0.0.1:8000/api/v1';

async function adminToken(request: { post: Function }) {
  const login = await request.post(`${API}/auth/login`, {
    form: { username: TEST_USERS.admin.email, password: TEST_USERS.admin.secret },
  });
  expect(login.ok()).toBeTruthy();
  return (await login.json()).access_token as string;
}

async function discardLeftoverDraft(page: import('@playwright/test').Page) {
  const resume = page.getByRole('button', { name: 'Resume draft', exact: true });
  const saveNow = page.getByRole('button', { name: 'Save draft now', exact: true });
  await expect(resume.or(saveNow)).toBeVisible({ timeout: 10000 });
  if (await resume.isVisible()) {
    await page.getByRole('button', { name: 'Remove saved draft', exact: true }).click();
    await page.getByRole('button', { name: 'Confirm removal', exact: true }).click();
  }
  await expect(saveNow).toBeEnabled();
}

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
    const token = await adminToken(request);
    const unique = `W12 Near ${Date.now()}`;
    const created = await request.post(`${API}/customers/`, {
      headers: { Authorization: `Bearer ${token}` },
      data: { name: unique },
    });
    expect(created.ok()).toBeTruthy();

    await page.goto('/work-orders/new');
    await discardLeftoverDraft(page);
    const customer = page.getByLabel('Customer Name', { exact: true });
    await expect(customer).toBeVisible();
    await customer.fill(unique.toLowerCase());
    await expect(page.getByText(/Nearly matches/)).toBeVisible({ timeout: 5000 });
    await expect(customer).toHaveValue(unique.toLowerCase());
    await expect(page.getByRole('status').getByRole('button', { name: unique })).toBeVisible();
    await expect(page.getByRole('button', { name: 'Keep typed name' })).toBeVisible();
  });

  test('successful create clears the autosaved draft', async ({ page }) => {
    await page.goto('/work-orders/new');
    await discardLeftoverDraft(page);
    const part = page.getByRole('combobox', { name: /^Part/ });
    await part.fill('WERCO-001-02');
    const option = page.getByRole('option', { name: /WERCO-001-02/ }).first();
    await expect(option).toBeVisible({ timeout: 5000 });
    await option.click();
    await page.getByRole('button', { name: /add first operation/i }).click();
    await page.getByLabel('Operation name').fill('Cut blank');
    await page.getByLabel('Work center').click();
    await page.getByRole('option').first().click();
    await page.getByLabel('Notes', { exact: true }).fill(`Draft cleanup ${Date.now()}`);
    await page.getByRole('button', { name: 'Save draft now', exact: true }).click();
    await expect(page.getByText(/Draft saved \d/)).toBeVisible();
    await page.getByRole('button', { name: /create work order/i }).click();
    await page.waitForURL(/\/work-orders\/\d+/);
    await page.goto('/work-orders/new');
    await expect(page.getByRole('button', { name: 'Resume draft', exact: true })).toHaveCount(0);
    await expect(page.getByText(/Draft saved \d/)).toHaveCount(0);
    await expect(page.getByRole('button', { name: 'Save draft now', exact: true })).toBeVisible();
  });

  test('laser nest import defaults to draft with an optional release toggle', async ({ page }) => {
    await page.goto('/work-orders');
    await page.getByRole('button', { name: /import nest package/i }).click();
    await expect(page.getByText(/creates a new draft laser cutting work order/i)).toBeVisible();
    await expect(page.getByRole('checkbox', { name: /release immediately/i })).not.toBeChecked();
  });

  test('unstarted released work order can return to draft', async ({ page, request }) => {
    const token = await adminToken(request);
    const headers = { Authorization: `Bearer ${token}` };
    const workCenters = await request.get(`${API}/work-centers/?limit=5`, { headers });
    expect(workCenters.ok()).toBeTruthy();
    const wcBody = await workCenters.json();
    const wcItems = Array.isArray(wcBody) ? wcBody : wcBody.items ?? [];
    expect(wcItems.length).toBeGreaterThan(0);
    const created = await request.post(`${API}/work-orders/`, {
      headers,
      data: {
        part_id: 3,
        quantity_ordered: 1,
        notes: `W1.2 return-to-draft ${Date.now()}`,
        operations: [
          {
            sequence: 10,
            operation_number: '10',
            name: 'Cut blank',
            work_center_id: wcItems[0].id,
            setup_time_hours: 0,
            run_time_hours: 0,
            status: 'pending',
          },
        ],
      },
    });
    expect(created.ok()).toBeTruthy();
    const workOrder = await created.json();
    const released = await request.post(`${API}/work-orders/${workOrder.id}/release`, { headers });
    expect(released.ok()).toBeTruthy();

    await page.goto(`/work-orders/${workOrder.id}`);
    const button = page.getByRole('button', { name: /return to draft/i });
    await expect(button).toBeVisible();
    await button.click();
    await page.getByRole('dialog').getByRole('button', { name: /^Return to Draft$/ }).click();
    await expect(page.getByRole('button', { name: /^Release$/ })).toBeVisible();
    await expect(page.getByRole('button', { name: /return to draft/i })).toHaveCount(0);
    await expect(page.locator('h1').filter({ hasText: workOrder.work_order_number })).toBeVisible();
    await expect(page.getByText('draft', { exact: true }).first()).toBeVisible();
  });
});
