import React from 'react';
import { act, render, screen, fireEvent, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import OperatorKiosk from './OperatorKiosk';
import api from '../services/api';
import { useAuth } from '../context/AuthContext';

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
    raiseAndonCall: jest.fn(),
  },
}));

jest.mock('../context/AuthContext', () => ({
  useAuth: jest.fn(),
}));

const mockedApi = api as jest.Mocked<typeof api>;
const mockedUseAuth = useAuth as jest.Mock;

const QUEUE_ITEM = {
  operation_id: 31,
  work_order_id: 9,
  work_order_number: 'WO-2026-0142',
  part_number: 'PN-7731',
  part_name: 'Bracket, hinge',
  operation_number: '20',
  operation_name: 'Deburr',
  work_center_id: 7,
  status: 'ready',
  quantity_ordered: 50,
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
  work_order_number: 'WO-2026-0142',
  part_number: 'PN-7731',
  part_name: 'Bracket, hinge',
  operation_name: 'Deburr',
  operation_number: '20',
  quantity_ordered: 50,
  quantity_complete: 5,
};

function renderKiosk() {
  return render(
    <MemoryRouter initialEntries={['/kiosk?kiosk=1&work_center_id=7&work_center_code=DEBUR1']}>
      <OperatorKiosk />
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

describe('OperatorKiosk', () => {
  beforeEach(() => {
    jest.clearAllMocks();
    authAs({ id: 3, first_name: 'Rosa', last_name: 'Vega', employee_id: 'EMP-4217', role: 'operator', email: 'r@x.y' });
    mockedApi.getWorkCenters.mockResolvedValue([]);
    mockedApi.getMyActiveJob.mockResolvedValue({ active_jobs: [], active_job: null });
    mockedApi.getWorkCenterQueue.mockResolvedValue({ queue: [QUEUE_ITEM] });
  });

  it('clock-in is two taps and sends source:"kiosk"', async () => {
    mockedApi.clockIn.mockResolvedValue({ id: 501 });
    renderKiosk();

    // Tap 1: the queue card.
    fireEvent.click(await screen.findByRole('button', { name: /WO-2026-0142/i }));
    // Tap 2: confirm CLOCK IN.
    fireEvent.click(screen.getByRole('button', { name: /^clock in$/i }));

    await waitFor(() =>
      expect(mockedApi.clockIn).toHaveBeenCalledWith({
        work_order_id: 9,
        operation_id: 31,
        work_center_id: 7,
        entry_type: 'run',
        source: 'kiosk',
      })
    );
  });

  it('surfaces backend gating errors verbatim instead of suppressing them', async () => {
    mockedApi.clockIn.mockRejectedValue({
      response: { data: { detail: 'Previous operations must be completed first' } },
    });
    renderKiosk();

    fireEvent.click(await screen.findByRole('button', { name: /WO-2026-0142/i }));
    fireEvent.click(screen.getByRole('button', { name: /^clock in$/i }));

    expect(await screen.findByText('Previous operations must be completed first')).toBeInTheDocument();
  });

  it('GOOD tab reports an additive good delta with source:"kiosk"', async () => {
    mockedApi.getMyActiveJob.mockResolvedValue({ active_jobs: [ACTIVE_JOB], active_job: ACTIVE_JOB });
    mockedApi.reportOperationProduction.mockResolvedValue({});
    renderKiosk();

    // REPORT PRODUCTION opens the tabbed overlay on the GOOD tab.
    fireEvent.click(await screen.findByRole('button', { name: /record pieces/i }));
    fireEvent.click(screen.getByTestId('kiosk-key-3'));
    fireEvent.click(screen.getByTestId('kiosk-qty-confirm'));

    await waitFor(() =>
      expect(mockedApi.reportOperationProduction).toHaveBeenCalledWith(31, {
        request_id: expect.any(String),
        quantity_complete_delta: 3,
        quantity_scrapped_delta: 0,
        source: 'kiosk',
      })
    );
  });

  it('requires a scrap reason before scrap can be saved, then reports it structurally with source:"kiosk"', async () => {
    mockedApi.getMyActiveJob.mockResolvedValue({ active_jobs: [ACTIVE_JOB], active_job: ACTIVE_JOB });
    mockedApi.reportOperationProduction.mockResolvedValue({});
    renderKiosk();

    // SCRAP / NCR opens the same overlay directly on the scrap tab.
    fireEvent.click(await screen.findByTestId('kiosk-active-scrap'));
    fireEvent.click(screen.getByTestId('kiosk-key-2'));

    // Scrap entered but no reason chosen → save must be blocked.
    expect(screen.getByTestId('kiosk-qty-confirm')).toBeDisabled();
    expect(screen.getByText(/scrap reason — required/i)).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'Material defect' }));
    expect(screen.getByTestId('kiosk-qty-confirm')).toBeEnabled();
    fireEvent.click(screen.getByTestId('kiosk-qty-confirm'));

    await waitFor(() =>
      expect(mockedApi.reportOperationProduction).toHaveBeenCalledWith(31, {
        request_id: expect.any(String),
        quantity_complete_delta: 0,
        quantity_scrapped_delta: 2,
        // Structured field, not the old `notes: 'Scrap reason: …'` workaround.
        scrap_reason: 'Material defect',
        // "Material defect" is quality-related → the OPEN NCR toggle defaults ON.
        open_ncr: true,
        source: 'kiosk',
      })
    );
  });

  it('the OPEN NCR toggle can be switched off — the scrap report then omits open_ncr', async () => {
    mockedApi.getMyActiveJob.mockResolvedValue({ active_jobs: [ACTIVE_JOB], active_job: ACTIVE_JOB });
    mockedApi.reportOperationProduction.mockResolvedValue({});
    renderKiosk();

    fireEvent.click(await screen.findByTestId('kiosk-active-scrap'));
    fireEvent.click(screen.getByTestId('kiosk-key-2'));
    fireEvent.click(screen.getByRole('button', { name: 'Material defect' }));
    // Defaulted ON by the quality-related reason — the operator turns it off.
    const toggle = screen.getByTestId('kiosk-report-ncr-toggle');
    expect(toggle).toHaveAttribute('aria-checked', 'true');
    fireEvent.click(toggle);
    fireEvent.click(screen.getByTestId('kiosk-qty-confirm'));

    await waitFor(() =>
      expect(mockedApi.reportOperationProduction).toHaveBeenCalledWith(31, {
        request_id: expect.any(String),
        quantity_complete_delta: 0,
        quantity_scrapped_delta: 2,
        scrap_reason: 'Material defect',
        source: 'kiosk',
      })
    );
  });

  it('quotes the ncr_number from the response in the success toast', async () => {
    mockedApi.getMyActiveJob.mockResolvedValue({ active_jobs: [ACTIVE_JOB], active_job: ACTIVE_JOB });
    mockedApi.reportOperationProduction.mockResolvedValue({ ncr: { id: 9, ncr_number: 'NCR-000321' } });
    renderKiosk();

    fireEvent.click(await screen.findByTestId('kiosk-active-scrap'));
    fireEvent.click(screen.getByTestId('kiosk-key-2'));
    fireEvent.click(screen.getByRole('button', { name: 'Material defect' }));
    fireEvent.click(screen.getByTestId('kiosk-qty-confirm'));

    expect(await screen.findByText(/NCR-000321 filed/i)).toBeInTheDocument();
  });

  it('COMPLETE on a full count: the clock-out completes the operation, so no /complete is sent', async () => {
    mockedApi.getMyActiveJob.mockResolvedValue({ active_jobs: [ACTIVE_JOB], active_job: ACTIVE_JOB });
    // Owner ruling 1: the clock-out response says the operation is now complete.
    mockedApi.clockOut.mockResolvedValue({ operation_status: 'complete' });
    renderKiosk();

    fireEvent.click(await screen.findByRole('button', { name: /record pieces/i }));
    fireEvent.click(await screen.findByTestId('kiosk-qty-finish'));
    // GOOD prefills with what is still unaccounted for (50 - 5 = 45); confirm as-is.
    fireEvent.click(screen.getByTestId('kiosk-qty-confirm'));

    expect(await screen.findByText('Completed WO-2026-0142')).toBeInTheDocument();
    expect(mockedApi.clockOut).toHaveBeenCalledWith(501, {
      quantity_produced: 45,
      quantity_scrapped: 0,
      scrap_reason: undefined,
      source: 'kiosk',
    });
    // A /complete here would be refused "already complete" — the old error toast for a
    // successful outcome.
    expect(mockedApi.completeOperation).not.toHaveBeenCalled();
  });

  it('COMPLETE on a short covered by scrap clocks out the good, then closes with the scrap and NO quantity', async () => {
    mockedApi.getMyActiveJob.mockResolvedValue({ active_jobs: [ACTIVE_JOB], active_job: ACTIVE_JOB });
    mockedApi.clockOut.mockResolvedValue({ operation_status: 'in_progress' });
    mockedApi.completeOperation.mockResolvedValue({});
    renderKiosk();

    fireEvent.click(await screen.findByRole('button', { name: /record pieces/i }));
    fireEvent.click(await screen.findByTestId('kiosk-qty-finish'));
    // 43 good + 2 scrap covers the 45 still unaccounted for.
    fireEvent.click(screen.getByTestId('kiosk-qty-good'));
    fireEvent.click(screen.getByRole('button', { name: 'Clear' }));
    fireEvent.click(screen.getByTestId('kiosk-key-4'));
    fireEvent.click(screen.getByTestId('kiosk-key-3'));
    fireEvent.click(screen.getByTestId('kiosk-complete-report-scrap'));
    fireEvent.click(screen.getByRole('button', { name: 'Material defect' }));
    fireEvent.click(screen.getByTestId('kiosk-qty-confirm'));

    await waitFor(() => expect(mockedApi.completeOperation).toHaveBeenCalled());
    expect(mockedApi.clockOut).toHaveBeenCalledWith(
      501,
      expect.objectContaining({ quantity_produced: 43, quantity_scrapped: 0, source: 'kiosk' })
    );
    // The close books the good the floor recorded — the kiosk never asserts the target — and
    // carries the scrap that covers the short, which the server bounds by what is unaccounted.
    expect(mockedApi.completeOperation).toHaveBeenCalledWith(31, {
      source: 'kiosk',
      quantity_scrapped: 2,
      scrap_reason: 'Material defect',
    });
    const clockOutOrder = mockedApi.clockOut.mock.invocationCallOrder[0];
    const completeOrder = mockedApi.completeOperation.mock.invocationCallOrder[0];
    expect(clockOutOrder).toBeLessThan(completeOrder);
  });

  it('hold requires choosing a reason and files the matching blocker category', async () => {
    mockedApi.getMyActiveJob.mockResolvedValue({ active_jobs: [ACTIVE_JOB], active_job: ACTIVE_JOB });
    mockedApi.holdOperation.mockResolvedValue({});
    renderKiosk();

    fireEvent.click(await screen.findByRole('button', { name: /hold \/ need help/i }));
    expect(screen.getByTestId('kiosk-hold-confirm')).toBeDisabled();

    fireEvent.click(screen.getByRole('button', { name: 'Machine Down' }));
    fireEvent.click(screen.getByTestId('kiosk-hold-only'));
    // The confirm CTA echoes the selected reason.
    expect(screen.getByTestId('kiosk-hold-confirm')).toHaveTextContent(/hold only — machine down/i);
    fireEvent.click(screen.getByTestId('kiosk-hold-confirm'));

    await waitFor(() =>
      expect(mockedApi.holdOperation).toHaveBeenCalledWith(31, {
        category: 'machine_down',
        severity: 'medium',
        source: 'kiosk',
      })
    );
    // A non-Other category already files a blocker on its own — no stub note.
    expect(mockedApi.holdOperation.mock.calls[0][1]).not.toHaveProperty('note');
  });

  it('Machine Down defaults to paging lead and Jon through the Andon raise', async () => {
    mockedApi.getMyActiveJob.mockResolvedValue({ active_jobs: [ACTIVE_JOB], active_job: ACTIVE_JOB });
    mockedApi.raiseAndonCall.mockResolvedValue({});
    renderKiosk();

    fireEvent.click(await screen.findByRole('button', { name: /hold \/ need help/i }));
    fireEvent.click(screen.getByRole('button', { name: 'Machine Down' }));
    expect(screen.getByTestId('kiosk-hold-page')).toHaveAttribute('aria-pressed', 'true');
    fireEvent.click(screen.getByTestId('kiosk-hold-confirm'));

    await waitFor(() =>
      expect(mockedApi.raiseAndonCall).toHaveBeenCalledWith({
        operation_id: 31,
        button: 'tooling_machine',
        category: 'machine_down',
        raised_via: 'kiosk',
        source: 'kiosk',
      })
    );
    expect(mockedApi.holdOperation).not.toHaveBeenCalled();
  });

  it('the catch-all "Other" hold sends a stub note so the backend still files a blocker', async () => {
    // Backend only files a WorkOrderBlocker when the hold carries a note OR a
    // non-OTHER category; a category-only "other" hold would silently skip it.
    mockedApi.getMyActiveJob.mockResolvedValue({ active_jobs: [ACTIVE_JOB], active_job: ACTIVE_JOB });
    mockedApi.holdOperation.mockResolvedValue({});
    renderKiosk();

    fireEvent.click(await screen.findByRole('button', { name: /hold \/ need help/i }));
    fireEvent.click(screen.getByRole('button', { name: 'Other' }));
    fireEvent.click(screen.getByTestId('kiosk-hold-confirm'));

    await waitFor(() =>
      expect(mockedApi.holdOperation).toHaveBeenCalledWith(31, {
        category: 'other',
        severity: 'medium',
        note: 'Other (reported at kiosk)',
        source: 'kiosk',
      })
    );
  });

  it('over-count correction reports the entered quantity + reason with source:"kiosk"', async () => {
    mockedApi.getMyActiveJob.mockResolvedValue({ active_jobs: [ACTIVE_JOB], active_job: ACTIVE_JOB });
    mockedApi.reduceOperationProduction.mockResolvedValue({});
    renderKiosk();

    fireEvent.click(await screen.findByTestId('kiosk-active-correct'));

    // Enter 2 to remove on the digits-only keypad. Confirm is blocked until a reason.
    fireEvent.click(screen.getByTestId('kiosk-correct-key-2'));
    expect(screen.getByTestId('kiosk-correct-confirm')).toBeDisabled();

    fireEvent.click(screen.getByRole('button', { name: 'Double-counted' }));
    fireEvent.click(screen.getByTestId('kiosk-correct-confirm'));

    await waitFor(() =>
      expect(mockedApi.reduceOperationProduction).toHaveBeenCalledWith(31, {
        quantity_delta: 2,
        reason: 'Double-counted',
        source: 'kiosk',
      })
    );
    // The additive report is never called on the correction path.
    expect(mockedApi.reportOperationProduction).not.toHaveBeenCalled();
  });

  it('renders the backend refusal verbatim INLINE on the correction screen', async () => {
    const refusal = "Completed work can't be corrected here -- ask a supervisor";
    mockedApi.getMyActiveJob.mockResolvedValue({ active_jobs: [ACTIVE_JOB], active_job: ACTIVE_JOB });
    mockedApi.reduceOperationProduction.mockRejectedValue({
      response: { data: { detail: refusal } },
    });
    renderKiosk();

    fireEvent.click(await screen.findByTestId('kiosk-active-correct'));
    fireEvent.click(screen.getByTestId('kiosk-correct-key-1'));
    fireEvent.click(screen.getByRole('button', { name: 'Scanned twice' }));
    fireEvent.click(screen.getByTestId('kiosk-correct-confirm'));

    // The refusal renders INLINE next to the confirm button as role="alert"
    // (production feedback: a toast alone was unreadable on the floor) and the
    // screen stays open with the entered correction intact for a retry.
    const inline = await screen.findByTestId('kiosk-correct-error');
    expect(inline).toHaveTextContent(refusal);
    expect(inline).toHaveAttribute('role', 'alert');
    expect(screen.getByRole('region', { name: /correct over-count/i })).toBeInTheDocument();
    expect(screen.getByTestId('kiosk-correct-confirm')).toBeEnabled();
  });

  it('says so honestly (with the backend detail verbatim) when clock-out lands but complete is refused', async () => {
    mockedApi.getMyActiveJob.mockResolvedValue({ active_jobs: [ACTIVE_JOB], active_job: ACTIVE_JOB });
    mockedApi.clockOut.mockResolvedValue({});
    mockedApi.completeOperation.mockRejectedValue({
      response: { data: { detail: 'Final inspection has not been recorded' } },
    });
    renderKiosk();

    fireEvent.click(await screen.findByRole('button', { name: /record pieces/i }));
    fireEvent.click(await screen.findByTestId('kiosk-qty-finish'));
    fireEvent.click(screen.getByTestId('kiosk-qty-confirm'));

    expect(
      await screen.findByText(/^Clocked out, but completing failed: Final inspection has not been recorded — Op/)
    ).toBeInTheDocument();
  });

  it('disables Log out while a mutation is in flight', async () => {
    mockedApi.getMyActiveJob.mockResolvedValue({ active_jobs: [ACTIVE_JOB], active_job: ACTIVE_JOB });
    let resolveHold: (value: unknown) => void = () => undefined;
    mockedApi.holdOperation.mockImplementation(
      () =>
        new Promise(resolve => {
          resolveHold = resolve;
        })
    );
    renderKiosk();

    fireEvent.click(await screen.findByRole('button', { name: /hold \/ need help/i }));
    fireEvent.click(screen.getByRole('button', { name: 'Machine Down' }));
    fireEvent.click(screen.getByTestId('kiosk-hold-only'));
    fireEvent.click(screen.getByTestId('kiosk-hold-confirm'));

    // Mid-mutation: logging out now would 401 the in-flight write and bounce
    // the tablet off /kiosk.
    expect(screen.getByRole('button', { name: /log out/i })).toBeDisabled();

    resolveHold({});
    await waitFor(() => expect(screen.getByRole('button', { name: /log out/i })).toBeEnabled());
  });

  it('shows the badge login screen when unauthenticated', async () => {
    authAs(null);
    renderKiosk();
    expect(await screen.findByText(/enter Employee ID/i)).toBeInTheDocument();
    expect(mockedApi.getWorkCenterQueue).not.toHaveBeenCalled();
  });

  describe('offline gating (mutationsBlocked = busy || !online)', () => {
    // `online` flips to false when a poll refresh rejects, and to true when it
    // succeeds. To exercise the OFFLINE state with last-known data still on
    // screen, we let the FIRST refresh succeed (populating the active job +
    // queue, online=true), then make subsequent refreshes reject and advance the
    // 15s poll timer so the next tick trips offline while the data is retained.
    const POLL_MS = 15_000;

    beforeEach(() => jest.useFakeTimers());
    afterEach(() => {
      act(() => jest.runOnlyPendingTimers());
      jest.useRealTimers();
    });

    async function goOffline() {
      // Make the next refresh fail (both calls reject -> Promise.all rejects).
      mockedApi.getWorkCenterQueue.mockRejectedValue(new Error('network down'));
      mockedApi.getMyActiveJob.mockRejectedValue(new Error('network down'));
      // Fire the poll tick and let the rejected refresh settle.
      await act(async () => {
        jest.advanceTimersByTime(POLL_MS);
      });
    }

    it('disables the active-job mutation buttons (Report/Complete/Hold) when offline', async () => {
      mockedApi.getMyActiveJob.mockResolvedValue({ active_jobs: [ACTIVE_JOB], active_job: ACTIVE_JOB });
      renderKiosk();

      // Online first: the active-job actions are enabled.
      const report = await screen.findByRole('button', { name: /record pieces/i });
      expect(report).toBeEnabled();
      expect(screen.queryByRole('button', { name: /^complete op$/i })).not.toBeInTheDocument();
      expect(screen.getByRole('button', { name: /hold \/ need help/i })).toBeEnabled();

      await goOffline();

      // The OFFLINE banner appears and the mutation actions are hard-disabled.
      expect(await screen.findByText(/actions are disabled until the connection is restored/i)).toBeInTheDocument();
      expect(screen.getByRole('button', { name: /record pieces/i })).toBeDisabled();
      expect(screen.queryByRole('button', { name: /^complete op$/i })).not.toBeInTheDocument();
      expect(screen.getByRole('button', { name: /hold \/ need help/i })).toBeDisabled();
      expect(screen.getByTestId('kiosk-active-keep-open')).toBeDisabled();
    });

    it('disables the clock-in confirm button and labels it "Offline" while offline', async () => {
      // No active job: the queue card -> confirm screen is the clock-in path.
      mockedApi.getMyActiveJob.mockResolvedValue({ active_jobs: [], active_job: null });
      renderKiosk();

      // Online: open the confirm screen and verify Clock in is enabled.
      fireEvent.click(await screen.findByRole('button', { name: /WO-2026-0142/i }));
      const clockIn = screen.getByRole('button', { name: /^clock in$/i });
      expect(clockIn).toBeEnabled();

      await goOffline();

      // Same confirm screen (form state retained), but Clock in is now disabled
      // and relabelled "Offline" — the tap can't silently drop the record.
      const offlineBtn = await screen.findByRole('button', { name: /^offline$/i });
      expect(offlineBtn).toBeDisabled();
    });
  });
});
