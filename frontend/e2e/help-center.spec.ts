import { test, expect, TEST_USERS, loginAs } from './fixtures';

test.describe('Help Center and kiosk Help', () => {
  test('office Help Center opens from Help & Tours and shows refreshed login copy', async ({ page }) => {
    await loginAs(page, TEST_USERS.admin);
    await page.getByRole('button', { name: /help & tours/i }).click();
    await page.getByRole('button', { name: /open help center/i }).click();
    await expect(page.getByTestId('help-drawer')).toBeVisible();
    await expect(page.getByRole('heading', { name: 'Getting Started', exact: true })).toBeVisible();
    await expect(page.getByText('Employee ID', { exact: true }).first()).toBeVisible();
    await page.getByRole('link', { name: /open help center/i }).click();
    await expect(page).toHaveURL(/\/help/);
    await expect(page.getByTestId('help-center')).toBeVisible();
    await page.getByRole('link', { name: 'Administrator & IT' }).click();
    await expect(page.getByText(/Unlock/).first()).toBeVisible();
  });

  test('tablet shop-floor kiosk keeps a tappable Help button', async ({ page }) => {
    await page.setViewportSize({ width: 820, height: 1180 });
    await loginAs(page, TEST_USERS.operator);
    await expect(page.getByTestId('help-button')).toBeVisible();
    await page.getByTestId('help-button').click();
    await expect(page.getByTestId('help-drawer')).toBeVisible();
    await page.getByRole('button', { name: 'Five things the system will refuse' }).click();
    await expect(page.getByText(/Scrap needs a reason/).first()).toBeVisible();
  });

  test('operator kiosk badge screen keeps Help reachable', async ({ page }) => {
    await page.setViewportSize({ width: 1024, height: 768 });
    await page.goto('/kiosk');
    await expect(page.getByTestId('help-button')).toBeVisible();
    await page.getByTestId('help-button').click();
    await expect(page.getByTestId('help-drawer')).toBeVisible();
    await expect(page.getByRole('heading', { name: 'Five things the system will refuse', exact: true })).toBeVisible();
  });
});
