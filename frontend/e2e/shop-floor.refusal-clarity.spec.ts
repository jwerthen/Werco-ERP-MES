/**
 * Operator floor/kiosk refusal clarity and supervisor qualification alerts.
 *
 * Needs a live seeded backend (same users as docs/DEVELOPMENT.md → Testing → E2E).
 * Reasons are the server gate texts, shown inline — not tooltip-only.
 */

import { test, expect, TEST_USERS, loginAs } from './fixtures';

const NOT_RELEASED =
  'This work order has not been released — release first. Work cannot start until a supervisor releases it.';
const PREDECESSORS = 'Previous operations must be completed first';
const ON_HOLD_COMPLETE = 'Operation is on hold and cannot be completed';

async function selectAllWorkCenters(page: import('@playwright/test').Page) {
  const workCenter = page.locator('select').first();
  if (await workCenter.isVisible().catch(() => false)) {
    await workCenter.selectOption({ label: 'All Work Centers' }).catch(() => {});
  }
}

test.describe('Shop floor refusal clarity', () => {
  test('operator sees inline Check In refusals and next steps', async ({ page }) => {
    await loginAs(page, TEST_USERS.operator);
    await page.goto('/shop-floor/operations');
    await expect(page.getByRole('heading', { name: /shop floor operations/i })).toBeVisible({ timeout: 15000 });
    await selectAllWorkCenters(page);

    await expect(page.getByText(NOT_RELEASED).first()).toBeVisible({ timeout: 15000 });
    await expect(page.getByText(/A supervisor releases this work order/i).first()).toBeVisible();
    await expect(page.getByRole('button', { name: /not released/i }).first()).toBeDisabled();

    await expect(page.getByText(PREDECESSORS).first()).toBeVisible();
    await expect(page.getByText(/Finish the earlier operations first/i).first()).toBeVisible();
  });

  test('operator sees a disabled Complete with the hold reason', async ({ page }) => {
    await loginAs(page, TEST_USERS.operator);
    await page.goto('/shop-floor/operations');
    await expect(page.getByRole('heading', { name: /shop floor operations/i })).toBeVisible({ timeout: 15000 });

    await page.getByRole('button', { name: 'On Hold', exact: true }).click();
    await expect(page.getByText(ON_HOLD_COMPLETE).first()).toBeVisible({ timeout: 10000 });
    await expect(page.getByRole('button', { name: /^Complete$/ }).first()).toBeDisabled();
  });

  test('kiosk held card shows Complete disabled with the hold reason', async ({ page }) => {
    await page.goto('/kiosk?kiosk=1&work_center_id=1&work_center_code=FAB-01');
    await expect(page.getByRole('heading', { name: /scan badge or enter id/i })).toBeVisible({ timeout: 15000 });
    await page.keyboard.type('EMP004');
    await page.keyboard.press('Enter');
    await expect(page.getByTestId('kiosk-held-complete-reason')).toBeVisible({ timeout: 15000 });
    await expect(page.getByTestId('kiosk-held-complete-reason')).toContainText(ON_HOLD_COMPLETE);
    await expect(page.getByTestId('kiosk-held-complete')).toBeDisabled();
  });
});

test.describe('Supervisor qualification alerts', () => {
  test('supervisor sees unqualified clock-in messages on the operations list', async ({ page }) => {
    await loginAs(page, TEST_USERS.operator);
    const token = await page.evaluate(() => sessionStorage.getItem('token'));
    const ops = await page.request.get('http://127.0.0.1:8000/api/v1/shop-floor/operations?work_center_id=1', {
      headers: { Authorization: `Bearer ${token}` },
    });
    expect(ops.ok()).toBeTruthy();
    const payload = await ops.json();
    const startable = (payload.operations || []).find(
      (row: { status?: string; start_blocked_reason?: string | null; can_check_in?: boolean; work_order_id?: number; id?: number }) =>
        (row.status === 'ready' || row.status === 'in_progress') && !row.start_blocked_reason && row.can_check_in !== false
    );
    if (startable) {
      await page.request.post('http://127.0.0.1:8000/api/v1/shop-floor/clock-in', {
        headers: { Authorization: `Bearer ${token}` },
        data: {
          work_order_id: startable.work_order_id,
          operation_id: startable.id,
          work_center_id: 1,
          entry_type: 'run',
        },
      });
    }

    await loginAs(page, TEST_USERS.manager);
    await page.goto('/shop-floor/operations');
    await expect(page.getByRole('heading', { name: /shop floor operations/i })).toBeVisible({ timeout: 15000 });
    await selectAllWorkCenters(page);

    const banner = page.getByTestId('qualification-alert-banner');
    await expect(banner).toBeVisible({ timeout: 15000 });
    await expect(banner).toContainText(/unqualified operator clock-in/i);
    await expect(page.getByTestId('qualification-job-chip').first()).toBeVisible();
  });
});
