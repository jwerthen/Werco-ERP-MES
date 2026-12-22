/**
 * Crew-station lost production reports: the board stays usable, and the
 * original Employee ID scan replays the original request id.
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

async function scanBadge(page: import('@playwright/test').Page, badge: string) {
  await page.keyboard.type(badge, { delay: 15 });
  await page.keyboard.press('Enter');
}

test('crew station does not trap operators behind a production confirmation banner', async ({ page }) => {
  const productionPosts: Array<{ operationId: string; body: unknown }> = [];

  await page.addInitScript(
    ({ station, report }) => {
      sessionStorage.setItem('kiosk_station_token', 'test-station-token');
      sessionStorage.setItem('kiosk_station_info', JSON.stringify(station));
      sessionStorage.setItem('kiosk_production_unconfirmed_crew', JSON.stringify(report));
    },
    { station: STATION, report: REPORT }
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
    if (path.includes('/shop-floor/my-active-job')) {
      await route.fulfill({ json: { active_jobs: [] } });
      return;
    }
    const production = path.match(/\/shop-floor\/operations\/(\d+)\/production$/);
    if (production && request.method() === 'POST') {
      productionPosts.push({ operationId: production[1], body: request.postDataJSON() });
      await route.fulfill({ json: { replayed: true, operation: { id: Number(production[1]), quantity_complete: 2 } } });
      return;
    }
    await route.fulfill({ status: 404, json: { detail: 'Not part of confirmation flow' } });
  });

  await page.goto('/kiosk?kiosk=1&station=3');
  await expect(page.getByText(/queue · \d+ job/i)).toBeVisible();
  await expect(page.getByRole('button', { name: 'Check original report' })).toHaveCount(0);
  await expect(page.getByText(/Production report needs confirmation/i)).toHaveCount(0);

  await scanBadge(page, 'EMP004');
  await expect.poll(() => productionPosts).toEqual([
    {
      operationId: '2299',
      body: REPORT.body,
    },
  ]);
});
