/**
 * Admin > Labor AI tab (spec §8.3).
 *
 * Pins:
 *  - Save sends every field plus the CAS `version`; a 409 shows the inline Reload notice;
 *  - a Save that turns automation ON opens a confirm fed by the live preview (with the
 *    stale-worker warning) and writes nothing until confirmed;
 *  - Run now is confirmed, reports its counts, and a 409 busy is information, not an error;
 *  - the unsaved-changes guard arms on an edit and disarms after a save;
 *  - a non-Admin sees the settings read-only.
 */
import React from 'react';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import api from '../../services/api';
import { ToastProvider } from '../ui/Toast';
import LaborAiSettingsTab, { describePreview, describeRunResult, learnSummaryText } from './LaborAiSettingsTab';
import type { LaborAiPreview, LaborAiSettingsResponse } from '../../types/laborAi';
import type { UserRole, WorkCenter } from '../../types';

jest.mock('../../services/api', () => ({
  __esModule: true,
  default: {
    getLaborAiSettings: jest.fn(),
    updateLaborAiSettings: jest.fn(),
    getLaborAiPreview: jest.fn(),
    runLaborAi: jest.fn(),
    getWorkCenters: jest.fn(),
  },
}));

let mockRole: UserRole = 'admin';
jest.mock('../../context/AuthContext', () => ({
  useAuth: () => ({ user: { id: 1, role: mockRole, is_superuser: false }, isAuthenticated: true, isLoading: false }),
}));

const mockedApi = api as jest.Mocked<typeof api>;

const settings = (overrides: Partial<LaborAiSettingsResponse> = {}): LaborAiSettingsResponse => ({
  enabled: true,
  operator_prompts: true,
  supervisor_alerts: true,
  fill_estimates: true,
  auto_approve: false,
  auto_close: false,
  single_job_work_center_ids: null,
  auto_close_grace_minutes: 240,
  still_working_hold_minutes: 120,
  auto_approve_after_hours: 24,
  learning_break_windows: [],
  version: 3,
  auto_close_enabled_at: null,
  updated_by: null,
  updated_by_name: null,
  updated_at: null,
  effective_single_job_work_centers: [],
  state: {
    last_learned_at: null,
    last_learn_summary: null,
    last_sweep_at: null,
    last_sweep_summary: null,
    sweep_stale: false,
  },
  cron_job_names: ['labor_ai_sweep_job', 'labor_ai_nightly_job'],
  ...overrides,
});

const preview: LaborAiPreview = {
  would_close_now: 2,
  would_close_hard: 1,
  would_approve_now: 5,
  backlog_open_due: 3,
  needs_review: 4,
  shadow_last_7_days: { close: 4, approve: 9 },
  close_accuracy: null,
  acceptance_rate: null,
};

const workCenters = [
  { id: 4, name: 'Laser One', code: 'LASER' },
  { id: 5, name: 'Press Brake', code: 'BRAKE' },
] as unknown as WorkCenter[];

const renderTab = () =>
  render(
    <ToastProvider>
      <LaborAiSettingsTab />
    </ToastProvider>
  );

const beforeUnloadPrevented = () => {
  const event = new Event('beforeunload', { cancelable: true });
  window.dispatchEvent(event);
  return event.defaultPrevented;
};

beforeEach(() => {
  jest.clearAllMocks();
  mockRole = 'admin';
  mockedApi.getLaborAiSettings.mockResolvedValue(settings());
  mockedApi.getWorkCenters.mockResolvedValue(workCenters);
  mockedApi.getLaborAiPreview.mockResolvedValue(preview);
});

describe('copy helpers', () => {
  it('words the preview with hard evidence, backlog and the stale warning', () => {
    const text = describePreview(preview, {
      sweepStale: true,
      previewError: null,
      turningOn: ['close forgotten clocks'],
    });
    expect(text).toContain(
      'Would close 2 now (1 with hard evidence) and approve 5. 3 older open clocks stay with you.'
    );
    expect(text).toContain('Nothing will happen until the Labor AI worker jobs run.');
    expect(text).not.toContain('median');
  });

  it('adds accuracy only when the server has it', () => {
    const text = describePreview(
      { ...preview, close_accuracy: { n_edited_or_independent: 25, median_abs_minutes: 6, p90_abs_minutes: 22 } },
      { sweepStale: false, previewError: null, turningOn: ['approve clean entries'] }
    );
    expect(text).toContain('median of 6 min');
  });

  it('reports run counts, and a disabled run plainly', () => {
    expect(
      describeRunResult({ learned: { standards_upserted: 12 }, fill: null, sweep: { closed: 0 }, disabled: false })
    ).toBe('Labor AI ran. Learned: standards upserted 12. Sweep: closed 0.');
    expect(describeRunResult({ learned: null, fill: null, sweep: null, disabled: true })).toMatch(/turned off/);
  });

  it('words the last learn summary from its counts', () => {
    expect(learnSummaryText({ keys: 214, samples: 1830, busy: false })).toBe('214 learned times from 1,830 samples');
    expect(learnSummaryText({ keys: 1, samples: 1 })).toBe('1 learned time from 1 sample');
    expect(learnSummaryText({ samples: 'many' })).toBe('');
    expect(learnSummaryText(null)).toBe('');
  });
});

describe('LaborAiSettingsTab', () => {
  it('shows the last learn summary beside Last learned', async () => {
    mockedApi.getLaborAiSettings.mockResolvedValue(
      settings({
        state: {
          last_learned_at: '2026-11-20T08:00:00Z',
          last_learn_summary: { keys: 214, samples: 1830, keys_by_kind: { laser_program: 40 } },
          last_sweep_at: null,
          last_sweep_summary: null,
          sweep_stale: false,
        },
      })
    );
    renderTab();
    expect(await screen.findByTestId('labor-ai-last-learn-summary')).toHaveTextContent(
      '(214 learned times from 1,830 samples)'
    );
  });

  it('saves every field with the version', async () => {
    mockedApi.updateLaborAiSettings.mockResolvedValue(settings({ version: 4, auto_close_grace_minutes: 300 }));
    renderTab();
    const grace = await screen.findByLabelText(/Grace before closing/);
    fireEvent.change(grace, { target: { value: '300' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save settings' }));
    await waitFor(() =>
      expect(mockedApi.updateLaborAiSettings).toHaveBeenCalledWith({
        enabled: true,
        operator_prompts: true,
        supervisor_alerts: true,
        fill_estimates: true,
        auto_approve: false,
        auto_close: false,
        single_job_work_center_ids: null,
        auto_close_grace_minutes: 300,
        still_working_hold_minutes: 120,
        auto_approve_after_hours: 24,
        learning_break_windows: [],
        version: 3,
      })
    );
    expect(mockedApi.getLaborAiPreview).not.toHaveBeenCalled();
  });

  it('refuses an out-of-range value before the server', async () => {
    renderTab();
    const grace = await screen.findByLabelText(/Grace before closing/);
    fireEvent.change(grace, { target: { value: '30' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save settings' }));
    expect(await screen.findByText('Enter a value from 60 to 720')).toBeInTheDocument();
    expect(mockedApi.updateLaborAiSettings).not.toHaveBeenCalled();
  });

  it('shows the Reload notice on a 409', async () => {
    mockedApi.updateLaborAiSettings.mockRejectedValue({
      response: { status: 409, data: { detail: 'These settings changed.' } },
    });
    renderTab();
    fireEvent.change(await screen.findByLabelText(/Grace before closing/), { target: { value: '300' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save settings' }));
    const notice = await screen.findByTestId('labor-ai-settings-conflict');
    expect(notice).toHaveTextContent('These settings changed.');
    expect(within(notice).getByRole('button', { name: 'Reload' })).toBeInTheDocument();
  });

  it('confirms turning automation on with the live preview, writing nothing until confirmed', async () => {
    mockedApi.getLaborAiSettings.mockResolvedValue(
      settings({
        state: {
          last_learned_at: null,
          last_learn_summary: null,
          last_sweep_at: null,
          last_sweep_summary: null,
          sweep_stale: true,
        },
      })
    );
    mockedApi.updateLaborAiSettings.mockResolvedValue(settings({ version: 4, auto_close: true }));
    renderTab();
    fireEvent.click(await screen.findByLabelText('Close forgotten clocks'));
    fireEvent.click(screen.getByRole('button', { name: 'Save settings' }));
    const dialog = await screen.findByRole('dialog');
    await waitFor(() =>
      expect(dialog).toHaveTextContent(
        'Would close 2 now (1 with hard evidence) and approve 5. 3 older open clocks stay with you.'
      )
    );
    expect(dialog).toHaveTextContent('Nothing will happen until the Labor AI worker jobs run.');
    expect(mockedApi.updateLaborAiSettings).not.toHaveBeenCalled();
    fireEvent.click(within(dialog).getByRole('button', { name: 'Turn on and save' }));
    await waitFor(() =>
      expect(mockedApi.updateLaborAiSettings).toHaveBeenCalledWith(
        expect.objectContaining({ auto_close: true, version: 3 })
      )
    );
  });

  it('runs now after a confirm and reports a busy run as information', async () => {
    mockedApi.runLaborAi.mockRejectedValue({
      response: { status: 409, data: { detail: 'Labor AI is already running for this company.' } },
    });
    renderTab();
    fireEvent.click(await screen.findByRole('button', { name: 'Run now' }));
    const dialog = await screen.findByRole('dialog');
    expect(mockedApi.runLaborAi).not.toHaveBeenCalled();
    fireEvent.click(within(dialog).getByRole('button', { name: 'Run now' }));
    expect(await screen.findByText('Labor AI is already running for this company.')).toBeInTheDocument();
    expect(mockedApi.runLaborAi).toHaveBeenCalledTimes(1);
  });

  it('arms the unsaved-changes guard on an edit and disarms it after saving', async () => {
    mockedApi.updateLaborAiSettings.mockResolvedValue(settings({ version: 4, auto_close_grace_minutes: 300 }));
    renderTab();
    const grace = await screen.findByLabelText(/Grace before closing/);
    expect(beforeUnloadPrevented()).toBe(false);
    fireEvent.change(grace, { target: { value: '300' } });
    await waitFor(() => expect(beforeUnloadPrevented()).toBe(true));
    fireEvent.click(screen.getByRole('button', { name: 'Save settings' }));
    await waitFor(() => expect(mockedApi.updateLaborAiSettings).toHaveBeenCalled());
    await waitFor(() => expect(beforeUnloadPrevented()).toBe(false));
  });

  it('says the default is no single-job work center, lasers included', async () => {
    renderTab();
    const select = await screen.findByLabelText('Which machines run one job at a time');
    expect(select).toHaveValue('default');
    expect(screen.getByRole('option', { name: 'Default — none' })).toBeInTheDocument();
    expect(screen.getByTestId('labor-ai-single-job-default')).toHaveTextContent(
      'None. Operators can keep several clocks open at once on any machine, lasers included.'
    );
    expect(screen.queryByText(/every laser work center/)).not.toBeInTheDocument();
  });

  it('chooses single-job work centers from the list', async () => {
    mockedApi.updateLaborAiSettings.mockResolvedValue(settings({ version: 4, single_job_work_center_ids: [4, 5] }));
    renderTab();
    fireEvent.change(await screen.findByLabelText('Which machines run one job at a time'), {
      target: { value: 'custom' },
    });
    // Nothing is pre-checked: the default list is empty.
    expect(await screen.findByLabelText('Laser One')).not.toBeChecked();
    fireEvent.click(screen.getByLabelText('Laser One'));
    fireEvent.click(await screen.findByLabelText('Press Brake'));
    fireEvent.click(screen.getByRole('button', { name: 'Save settings' }));
    await waitFor(() =>
      expect(mockedApi.updateLaborAiSettings).toHaveBeenCalledWith(
        expect.objectContaining({ single_job_work_center_ids: [4, 5] })
      )
    );
  });

  it('adds a break window', async () => {
    mockedApi.updateLaborAiSettings.mockResolvedValue(settings({ version: 4 }));
    renderTab();
    fireEvent.click(await screen.findByRole('button', { name: 'Add window' }));
    fireEvent.click(screen.getByRole('button', { name: 'Save settings' }));
    await waitFor(() =>
      expect(mockedApi.updateLaborAiSettings).toHaveBeenCalledWith(
        expect.objectContaining({ learning_break_windows: [{ start_minute: 720, minutes: 30 }] })
      )
    );
  });

  it('is read-only for a non-Admin', async () => {
    mockRole = 'manager';
    renderTab();
    expect(await screen.findByText('Only an Admin can change these settings.')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Save settings' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Run now' })).not.toBeInTheDocument();
    expect(screen.getByLabelText('Close forgotten clocks')).toBeDisabled();
  });
});
