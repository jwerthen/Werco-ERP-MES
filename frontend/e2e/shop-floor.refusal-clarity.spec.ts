/**
 * Operator floor/kiosk refusal clarity and supervisor qualification alerts.
 *
 * Needs a live seeded backend (same users as docs/DEVELOPMENT.md → Testing → E2E).
 * Reasons are the server gate texts, shown inline — not tooltip-only.
 *
 * Seed data has no held operations. The hold-reason tests put a FAB-01
 * operation on hold through the same PUT the floor uses, then resume it so
 * later specs still see a startable job on that station.
 *
 * Serial: both hold tests mutate the same FAB-01 job, and Playwright runs
 * this file fully parallel outside CI.
 */

import { test, expect, TEST_USERS, loginAs } from './fixtures';
import type { APIRequestContext, Page } from '@playwright/test';

test.describe.configure({ mode: 'serial' });

const NOT_RELEASED =
  'This work order has not been released — release first. Work cannot start until a supervisor releases it.';
const PREDECESSORS = 'Previous operations must be completed first';
const ON_HOLD_COMPLETE = 'Operation is on hold and cannot be completed';
const API_URL = process.env.E2E_API_URL || 'http://127.0.0.1:8000/api/v1';
const FAB_WORK_CENTER_ID = 1;

type FloorOperation = {
  id?: number;
  status?: string;
  work_center_id?: number | null;
  work_order_id?: number;
  start_blocked_reason?: string | null;
  can_check_in?: boolean;
  complete_blockers?: string[];
};

type FabHold = { token: string; operationId: number; created: boolean };

async function selectAllWorkCenters(page: Page) {
  const workCenter = page.getByLabel('Work center');
  if (await workCenter.isVisible().catch(() => false)) {
    await workCenter.selectOption({ label: 'All Work Centers' });
  }
}

async function apiLogin(request: APIRequestContext): Promise<string> {
  const res = await request.post(`${API_URL}/auth/login`, {
    form: { username: TEST_USERS.operator.email, password: TEST_USERS.operator.secret },
  });
  if (!res.ok()) throw new Error(`API login failed: ${res.status()}`);
  return (await res.json()).access_token as string;
}

async function listFloorOperations(
  request: APIRequestContext,
  token: string,
  params: string,
): Promise<FloorOperation[]> {
  const res = await request.get(`${API_URL}/shop-floor/operations?${params}`, {
    headers: { Authorization: `Bearer ${token}` },
  });
  if (!res.ok()) throw new Error(`shop-floor operations failed: ${res.status()}`);
  const payload = await res.json();
  return (payload.operations || []) as FloorOperation[];
}

async function resumeHold(request: APIRequestContext, token: string, operationId: number) {
  const res = await request.put(`${API_URL}/shop-floor/operations/${operationId}/resume`, {
    headers: { Authorization: `Bearer ${token}` },
  });
  if (!res.ok()) {
    throw new Error(`resume of operation ${operationId} failed: ${res.status()} ${await res.text()}`);
  }
}

/**
 * Ensure FAB-01 has an ON_HOLD operation whose complete_blockers carry the
 * server hold text. Returns the operation id and whether this helper created
 * the hold (so the caller can resume only what it changed).
 *
 * If the hold write succeeds and a later check throws, resume before
 * rethrowing so the caller never sees a hold it cannot clean up.
 */
async function ensureFabHold(request: APIRequestContext): Promise<FabHold> {
  const token = await apiLogin(request);
  const held = await listFloorOperations(
    request,
    token,
    `status=on_hold&work_center_id=${FAB_WORK_CENTER_ID}`,
  );
  const existing = held.find((row) => row.id && (row.complete_blockers || []).includes(ON_HOLD_COMPLETE));
  if (existing?.id) {
    return { token, operationId: existing.id, created: false };
  }

  const open = await listFloorOperations(request, token, `work_center_id=${FAB_WORK_CENTER_ID}`);
  const candidate = open.find(
    (row) =>
      row.id &&
      (row.status === 'ready' || row.status === 'in_progress' || row.status === 'pending'),
  );
  if (!candidate?.id) {
    throw new Error('No FAB-01 operation available to put on hold for the refusal-clarity spec');
  }

  const hold = await request.put(`${API_URL}/shop-floor/operations/${candidate.id}/hold`, {
    headers: { Authorization: `Bearer ${token}` },
  });
  if (!hold.ok()) {
    throw new Error(`hold failed: ${hold.status()} ${await hold.text()}`);
  }

  try {
    const after = await listFloorOperations(
      request,
      token,
      `status=on_hold&work_center_id=${FAB_WORK_CENTER_ID}`,
    );
    const heldRow = after.find((row) => row.id === candidate.id);
    if (!heldRow || !(heldRow.complete_blockers || []).includes(ON_HOLD_COMPLETE)) {
      throw new Error(
        `held FAB-01 operation ${candidate.id} did not carry complete_blockers hold text: ${JSON.stringify(heldRow?.complete_blockers)}`,
      );
    }
    return { token, operationId: candidate.id, created: true };
  } catch (error) {
    await resumeHold(request, token, candidate.id);
    throw error;
  }
}

async function resumeIfCreated(request: APIRequestContext, hold: FabHold | null) {
  if (!hold?.created) return;
  await resumeHold(request, hold.token, hold.operationId);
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
    let hold: FabHold | null = null;
    try {
      hold = await ensureFabHold(page.request);
      await loginAs(page, TEST_USERS.operator);
      await page.goto('/shop-floor/operations');
      await expect(page.getByRole('heading', { name: /shop floor operations/i })).toBeVisible({ timeout: 15000 });
      await selectAllWorkCenters(page);

      await page.getByRole('button', { name: 'On Hold', exact: true }).click();
      await expect(page.getByTestId(`shop-floor-complete-reason-${hold.operationId}`)).toBeVisible({ timeout: 10000 });
      await expect(page.getByTestId(`shop-floor-complete-reason-${hold.operationId}`)).toContainText(ON_HOLD_COMPLETE);
      await expect(page.getByTestId(`shop-floor-complete-blocked-${hold.operationId}`)).toBeDisabled();
    } finally {
      await resumeIfCreated(page.request, hold);
    }
  });

  test('kiosk held card shows Complete disabled with the hold reason', async ({ page }) => {
    let hold: FabHold | null = null;
    try {
      hold = await ensureFabHold(page.request);
      await page.goto('/kiosk?kiosk=1&work_center_id=1&work_center_code=FAB-01');
      await expect(page.getByRole('heading', { name: /scan badge or enter id/i })).toBeVisible({ timeout: 15000 });
      await page.keyboard.type('EMP004');
      await page.keyboard.press('Enter');
      await expect(page.getByTestId('kiosk-held-complete-reason')).toBeVisible({ timeout: 15000 });
      await expect(page.getByTestId('kiosk-held-complete-reason')).toContainText(ON_HOLD_COMPLETE);
      await expect(page.getByTestId('kiosk-held-complete')).toBeDisabled();
    } finally {
      await resumeIfCreated(page.request, hold);
    }
  });
});

test.describe('Supervisor qualification alerts', () => {
  test('supervisor sees unqualified clock-in messages on the operations list', async ({ page }) => {
    await loginAs(page, TEST_USERS.operator);
    const token = await page.evaluate(() => sessionStorage.getItem('token'));
    const ops = await page.request.get(`${API_URL}/shop-floor/operations?work_center_id=1`, {
      headers: { Authorization: `Bearer ${token}` },
    });
    expect(ops.ok()).toBeTruthy();
    const payload = await ops.json();
    const startable = (payload.operations || []).find(
      (row: FloorOperation) =>
        (row.status === 'ready' || row.status === 'in_progress') && !row.start_blocked_reason && row.can_check_in !== false
    );
    if (startable) {
      await page.request.post(`${API_URL}/shop-floor/clock-in`, {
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
