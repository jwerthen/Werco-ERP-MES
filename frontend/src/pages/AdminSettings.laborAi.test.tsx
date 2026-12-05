/**
 * Admin Settings > Labor AI: the tab is in the tab list, the ?tab=laborai deep link (Labor
 * Review's "Turn on in Admin → Labor AI") opens it, and the tab loads its own data — a failure
 * is its own ErrorState, never the page-level "Could not load this settings tab" (it is on the
 * loadError-exempt list).
 */
import React from 'react';
import { render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import api from '../services/api';
import AdminSettings from './AdminSettings';
import { ToastProvider } from '../components/ui/Toast';
import type { LaborAiSettingsResponse } from '../types/laborAi';

jest.mock('../services/api', () => ({
  __esModule: true,
  default: { getLaborAiSettings: jest.fn(), getWorkCenters: jest.fn() },
}));
jest.mock('../context/AuthContext', () => ({
  useAuth: () => ({ user: { id: 1, role: 'admin', is_superuser: false }, isAuthenticated: true, isLoading: false }),
}));
const mockedApi = api as jest.Mocked<typeof api>;

const settings: LaborAiSettingsResponse = {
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
  learning_break_windows: null,
  version: 0,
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
    sweep_stale: true,
  },
  cron_job_names: ['labor_ai_sweep_job'],
};

const renderAt = (path: string) =>
  render(
    <MemoryRouter initialEntries={[path]}>
      <ToastProvider>
        <AdminSettings />
      </ToastProvider>
    </MemoryRouter>
  );

beforeEach(() => {
  jest.clearAllMocks();
  mockedApi.getWorkCenters.mockResolvedValue([]);
});

it('lists the Labor AI tab and opens it from the deep link', async () => {
  mockedApi.getLaborAiSettings.mockResolvedValue(settings);
  renderAt('/admin/settings?tab=laborai');
  expect(await screen.findByTestId('labor-ai-settings')).toBeInTheDocument();
  expect(screen.getByRole('button', { name: /Labor AI/ })).toHaveAttribute('aria-current', 'page');
  expect(screen.getByText('labor_ai_sweep_job')).toBeInTheDocument();
});

it('a failed settings read is the tab error state, not the page-level one', async () => {
  mockedApi.getLaborAiSettings.mockRejectedValue({
    response: { status: 500, data: { detail: 'Settings unavailable.' } },
  });
  renderAt('/admin/settings?tab=laborai');
  expect(await screen.findByText('Settings unavailable.')).toBeInTheDocument();
  expect(screen.queryByText('Could not load this settings tab.')).not.toBeInTheDocument();
});
