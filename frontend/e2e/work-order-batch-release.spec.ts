import { test, expect, TEST_USERS, loginAs } from './fixtures';

test.describe('Batch release entry points', () => {
  test.beforeEach(async ({ page }) => {
    await loginAs(page, TEST_USERS.admin);
  });

  test('Work Orders opens Batch Release on the new work order page', async ({ page }) => {
    await page.goto('/work-orders');
    await page.getByRole('link', { name: 'Batch Release' }).click();
    await expect(page).toHaveURL(/\/work-orders\/new\?batch=1/);
    await expect(page.getByRole('heading', { name: 'Batch release preview' })).toBeVisible();
  });

  test('a selected customer PO offers Batch Release with that customer and PO', async ({ page }) => {
    await page.goto('/work-orders/customer-pos');
    await expect(page.getByRole('heading', { name: 'Customer Purchase Orders' })).toBeVisible();
    const poLink = page.locator('a[href*="customer_po="]').first();
    await expect(poLink).toBeVisible({ timeout: 15000 });
    await poLink.click();
    const batchRelease = page.getByRole('link', { name: 'Batch Release' });
    await expect(batchRelease).toBeVisible();
    await expect(batchRelease).toHaveAttribute('href', /\/work-orders\/new\?.*batch=1/);
    await batchRelease.click();
    await expect(page.getByRole('heading', { name: 'Batch release preview' })).toBeVisible();
  });
});
