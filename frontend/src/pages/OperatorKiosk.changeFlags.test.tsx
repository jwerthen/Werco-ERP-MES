/**
 * OperatorKiosk (single-operator /kiosk) — Unit Change Log PR 5b, the "Changed — verify" badge.
 *
 * The running job lists its unverified engineering changes (label + title only). A Supervisor /
 * Quality / Admin / Manager signed in HERE may verify on the running unit (owner decision Q2) —
 * the 4a dialog with the running work order pre-chosen; anyone else is told who verifies. The
 * server still refuses a badge-only sign-in (Q1) and the dialog shows that text. Fictitious data.
 */

import React from 'react';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import OperatorKiosk from './OperatorKiosk';
import api from '../services/api';
import { useAuth } from '../context/AuthContext';
import { ToastProvider } from '../components/ui';
import { makeEntry } from '../test-utils/partChangeFixtures';

jest.mock('../context/CompanyContext', () => ({ useCompany: () => ({ currentCompany: null }) }));

jest.mock('../services/api', () => ({
  __esModule: true,
  default: {
    getWorkCenterQueue: jest.fn(),
    getMyActiveJob: jest.fn(),
    getWorkCenters: jest.fn(),
    clockIn: jest.fn(),
    clockOut: jest.fn(),
    completeOperation: jest.fn(),
    reportOperationProduction: jest.fn(),
    reduceOperationProduction: jest.fn(),
    holdOperation: jest.fn(),
    getPartChangeEntry: jest.fn(),
    verifyPartChangeEntry: jest.fn(),
    getWorkOrders: jest.fn(),
  },
}));

jest.mock('../context/AuthContext', () => ({
  useAuth: jest.fn(),
}));

const mockedApi = api as jest.Mocked<typeof api>;
const mockedUseAuth = useAuth as jest.Mock;

const UNIT = 'TU-1001-A';
const FLAG = { entry_id: 11, label: 'CL-0011', title: 'Widen slot on item 7-1', find_number: '7-1' };

const QUEUE_ITEM = {
  operation_id: 31,
  work_order_id: 9,
  work_order_number: 'WO-ZZ-0142',
  part_number: 'ZZ-100-TEST-A',
  part_name: 'Test frame',
  operation_number: '20',
  operation_name: 'Weld out',
  work_center_id: 7,
  status: 'ready',
  quantity_ordered: 1,
  quantity_complete: 0,
  priority: 5,
  due_date: null,
};

const ACTIVE_JOB = {
  time_entry_id: 501,
  clock_in: new Date(Date.now() - 60_000).toISOString(),
  entry_type: 'run',
  work_order_id: 9,
  operation_id: 31,
  work_center_id: 7,
  work_order_number: 'WO-ZZ-0142',
  part_number: 'ZZ-100-TEST-A',
  part_name: 'Test frame',
  operation_name: 'Weld out',
  operation_number: '20',
  quantity_ordered: 1,
  quantity_complete: 0,
};

function renderKiosk() {
  return render(
    <MemoryRouter initialEntries={['/kiosk?kiosk=1&work_center_id=7&work_center_code=WELD1']}>
      <ToastProvider>
        <OperatorKiosk />
      </ToastProvider>
    </MemoryRouter>
  );
}

function authAs(user: object | null) {
  mockedUseAuth.mockReturnValue({
    user,
    isAuthenticated: !!user,
    isLoading: false,
    loginWithEmployeeId: jest.fn(),
    logout: jest.fn(),
  });
}

beforeEach(() => {
  jest.clearAllMocks();
  authAs({ id: 3, first_name: 'Op', last_name: 'Test', employee_id: '9001', role: 'operator', email: 'r@x.y' });
  mockedApi.getWorkCenters.mockResolvedValue([]);
  mockedApi.getMyActiveJob.mockResolvedValue({ active_jobs: [], active_job: null });
  mockedApi.getWorkCenterQueue.mockResolvedValue({ queue: [QUEUE_ITEM] });
});

describe('OperatorKiosk changed-verify badge', () => {
  const flaggedJob = { ...ACTIVE_JOB, unit_number: UNIT, part_id: 7, engineering_changes: [FLAG] };

  beforeEach(() => {
    mockedApi.getMyActiveJob.mockResolvedValue({ active_jobs: [flaggedJob], active_job: flaggedJob });
    mockedApi.getWorkOrders.mockResolvedValue([]);
    mockedApi.getPartChangeEntry.mockResolvedValue(makeEntry());
  });

  it('shows the change to an operator, with no verify control', async () => {
    renderKiosk();
    const list = await screen.findByTestId('kiosk-change-list');
    expect(list).toHaveTextContent('CL-0011');
    expect(list).toHaveTextContent('Widen slot on item 7-1');
    expect(screen.queryByRole('button', { name: /verify cl-0011/i })).not.toBeInTheDocument();
  });

  it('lets a Supervisor verify on the running unit, then re-reads the job', async () => {
    authAs({ id: 9, first_name: 'Sup', last_name: 'Test', employee_id: '9002', role: 'supervisor', email: 's@x.y' });
    mockedApi.verifyPartChangeEntry.mockResolvedValue(makeEntry({ status: 'verified' }));
    renderKiosk();

    fireEvent.click(await screen.findByRole('button', { name: 'Verify CL-0011 on this unit' }));
    await waitFor(() => expect(mockedApi.getPartChangeEntry).toHaveBeenCalledWith(11));
    const calls = mockedApi.getMyActiveJob.mock.calls.length;
    fireEvent.click(await screen.findByRole('button', { name: 'Mark verified' }));

    await waitFor(() =>
      expect(mockedApi.verifyPartChangeEntry).toHaveBeenCalledWith(11, {
        expected_version: 1,
        work_order_id: 9,
        unit_number: UNIT,
        note: null,
      })
    );
    await waitFor(() => expect(mockedApi.getMyActiveJob.mock.calls.length).toBeGreaterThan(calls));
  });

  it('shows the badge-only refusal verbatim and keeps the dialog open', async () => {
    authAs({ id: 9, first_name: 'Sup', last_name: 'Test', employee_id: '9002', role: 'quality', email: 's@x.y' });
    mockedApi.verifyPartChangeEntry.mockRejectedValue({
      response: { status: 403, data: { detail: 'Sign in with your PIN or password to do this.' } },
    });
    renderKiosk();

    fireEvent.click(await screen.findByRole('button', { name: 'Verify CL-0011 on this unit' }));
    fireEvent.click(await screen.findByRole('button', { name: 'Mark verified' }));

    expect(await screen.findByText('Sign in with your PIN or password to do this.')).toBeInTheDocument();
    expect(screen.getByRole('heading', { name: 'Mark verified in production' })).toBeInTheDocument();
  });

  it('flags the queue card and lists the change on the CLOCK IN? screen without a verify control', async () => {
    mockedApi.getMyActiveJob.mockResolvedValue({ active_jobs: [], active_job: null });
    mockedApi.getWorkCenterQueue.mockResolvedValue({ queue: [{ ...QUEUE_ITEM, engineering_changes: [FLAG] }] });
    authAs({ id: 9, first_name: 'Sup', last_name: 'Test', employee_id: '9002', role: 'supervisor', email: 's@x.y' });
    renderKiosk();

    expect(await screen.findByTestId('kiosk-changed-chip')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /WO-ZZ-0142/i }));
    expect(screen.getByTestId('kiosk-change-list')).toHaveTextContent('CL-0011');
    expect(screen.queryByRole('button', { name: /verify cl-0011/i })).not.toBeInTheDocument();
  });
});

describe('OperatorKiosk changed-verify badge — PR 13 old-revision jobs', () => {
  const OLD_FLAG = { ...FLAG, status: 'needs_reconfirmation' as const, revision: 'A' };
  const oldJob = { ...ACTIVE_JOB, unit_number: UNIT, part_id: 7, engineering_changes: [OLD_FLAG] };

  beforeEach(() => {
    mockedApi.getMyActiveJob.mockResolvedValue({ active_jobs: [oldJob], active_job: oldJob });
    mockedApi.getWorkOrders.mockResolvedValue([]);
    mockedApi.getPartChangeEntry.mockResolvedValue(makeEntry({ status: 'needs_reconfirmation', part_revision: 'A' }));
  });

  it('explains the old-revision case on the running job', async () => {
    renderKiosk();
    const list = await screen.findByTestId('kiosk-change-list');
    expect(list).toHaveTextContent('(rev A job)');
    expect(list).toHaveTextContent('Engineering is re-confirming it for the new revision');
  });

  it('lets a Supervisor verify it on the running old-revision unit; the toast says re-confirmation stays', async () => {
    authAs({ id: 9, first_name: 'Sup', last_name: 'Test', employee_id: '9002', role: 'supervisor', email: 's@x.y' });
    mockedApi.verifyPartChangeEntry.mockResolvedValue(
      makeEntry({ status: 'needs_reconfirmation', part_revision: 'A' })
    );
    renderKiosk();

    fireEvent.click(await screen.findByRole('button', { name: 'Verify CL-0011 on this unit' }));
    expect(await screen.findByTestId('verify-old-revision-help')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Mark verified' }));
    await waitFor(() =>
      expect(mockedApi.verifyPartChangeEntry).toHaveBeenCalledWith(11, {
        expected_version: 1,
        work_order_id: 9,
        unit_number: UNIT,
        note: null,
      })
    );
    expect(
      await screen.findByText('Verified on this job; re-confirmation still pending — CL-0011')
    ).toBeInTheDocument();
  });

  it('flags the queue card "(rev A job)"', async () => {
    mockedApi.getMyActiveJob.mockResolvedValue({ active_jobs: [], active_job: null });
    mockedApi.getWorkCenterQueue.mockResolvedValue({ queue: [{ ...QUEUE_ITEM, engineering_changes: [OLD_FLAG] }] });
    renderKiosk();
    expect(await screen.findByTestId('kiosk-changed-chip')).toHaveTextContent('Changed — verify (rev A job)');
  });
});
