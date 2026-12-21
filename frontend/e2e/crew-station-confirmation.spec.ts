/**
 * Crew-station confirmation banners against the real kiosk UI.
 * Backend calls are mocked so the flow runs without a provisioned station.
 */
import { expect, test } from '@playwright/test';

const STATION = {
  id: 3,
  label: 'LAS-01',
  work_center_id: 7,
  work_center_code: 'LAS-01',
  work_center_name: 'Ermaksan 6KW',
};

const REPORT = {
  operatorId: 11,
  operationId: 2299,
  body: { request_id: 'e2e-original-report-2299', quantity_complete_delta: 2, quantity_scrapped_delta: 0, source: 'kiosk' },
};

const PIECES = {
  key: 'user:11|op:2300',
  label: 'Levi Barnes · WO-20261209-002 · Nest 30 Laser Cut - 06768',
  pieces: 1,
  requestId: 'e2e-original-pieces-2300',
  lockedPieces: 1,
  identity: { operatorId: 11, operationId: 2300 },
};

async function scanBadge(page: import('@playwright/test').Page, badge: string) {
  await page.keyboard.type(badge, { delay: 15 });
  await page.keyboard.press('Enter');
}

test('crew confirmation targets the clicked banner and can clear a completed operation', async ({ page }) => {
  const productionPosts: Array<{ operationId: string; body: unknown }> = [];

  await page.addInitScript(
    ({ station, report, pieces }) => {
      sessionStorage.setItem('kiosk_station_token', 'test-station-token');
      sessionStorage.setItem('kiosk_station_info', JSON.stringify(station));
      sessionStorage.setItem('kiosk_production_unconfirmed_crew', JSON.stringify(report));
      sessionStorage.setItem('kiosk_onetap_pending_crew', JSON.stringify(pieces));
    },
    { station: STATION, report: REPORT, pieces: PIECES }
  );

  await page.route('**/api/v1/**', async (route) => {
    const request = route.request();
    const path = new URL(request.url()).pathname;
    if (path.includes('/work-center-queue/')) {
      await route.fulfill({
        json: { queue: [], held: [], station: STATION, server_time: new Date().toISOString() },
      });
      return;
    }
    if (path.endsWith('/auth/kiosk-badge-token')) {
      await route.fulfill({
        json: { access_token: 'op-token-bob', token_type: 'bearer', expires_in: 300, user: { id: 11, full_name: 'Bob Williams', employee_id: 'EMP004' } },
      });
      return;
    }
    const production = path.match(/\/shop-floor\/operations\/(\d+)\/production$/);
    if (production && request.method() === 'POST') {
      productionPosts.push({ operationId: production[1], body: request.postDataJSON() });
      if (production[1] === '2300') {
        await route.fulfill({ json: { replayed: false, operation: { id: 2300, quantity_complete: 1 } } });
        return;
      }
      await route.fulfill({
        status: 400,
        json: { detail: 'Operation must be in progress to add completed quantity' },
      });
      return;
    }
    const details = path.match(/\/shop-floor\/operations\/(\d+)$/);
    if (details && request.method() === 'GET') {
      await route.fulfill({ json: { operation: { id: Number(details[1]), status: 'complete', name: 'Laser Cut' } } });
      return;
    }
    await route.fulfill({ status: 404, json: { detail: 'Not part of confirmation flow' } });
  });

  await page.goto('/kiosk?kiosk=1&station=3');
  await expect(page.getByRole('button', { name: 'Check original report' })).toBeVisible();
  await expect(page.getByRole('button', { name: 'Check original pieces' })).toBeVisible();

  await page.getByRole('button', { name: 'Check original pieces' }).click();
  await expect(page.getByRole('button', { name: 'Check original report' })).toBeDisabled();
  await expect(page.getByText(/operation 2300/)).toBeVisible();
  await scanBadge(page, 'EMP004');
  await expect(page.getByRole('button', { name: 'Check original pieces' })).toHaveCount(0);
  expect(productionPosts).toEqual([
    {
      operationId: '2300',
      body: {
        request_id: 'e2e-original-pieces-2300',
        quantity_complete_delta: 1,
        quantity_scrapped_delta: 0,
        source: 'kiosk',
      },
    },
  ]);

  await page.getByRole('button', { name: 'Check original report' }).click();
  await scanBadge(page, 'EMP004');
  await expect(page.getByText('Operation must be in progress to add completed quantity')).toBeVisible();
  await expect(page.getByText(/Operation 2299 is complete/)).toBeVisible();
  await page.getByRole('button', { name: 'Clear unconfirmed report' }).click();
  await expect(page.getByRole('button', { name: 'Check original report' })).toHaveCount(0);
  expect(productionPosts.filter((post) => post.operationId === '2299')).toHaveLength(1);
});
