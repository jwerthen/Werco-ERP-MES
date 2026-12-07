import { formFromSettings, hhMmToMinute, laborAiSettingsSchema, minuteToHhMm, settingsFromForm } from './laborAi';
import type { LaborAiSettingsResponse } from '../types/laborAi';

const base: LaborAiSettingsResponse = {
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
  learning_break_windows: [{ start_minute: 720, minutes: 30 }],
  version: 2,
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
  cron_job_names: [],
};

describe('labor AI settings form', () => {
  it('round-trips the server settings, with null = the default (no single-job work center)', () => {
    const form = formFromSettings(base);
    expect(form.single_job_mode).toBe('default');
    expect(form.single_job_work_center_ids).toEqual([]);
    expect(form.learning_break_windows).toEqual([{ start: '12:00', minutes: 30 }]);
    const body = settingsFromForm(form);
    expect(body.single_job_work_center_ids).toBeNull();
    expect(body.learning_break_windows).toEqual([{ start_minute: 720, minutes: 30 }]);
  });

  it('sends a sorted custom list', () => {
    const form = formFromSettings({ ...base, single_job_work_center_ids: [9, 4] });
    expect(form.single_job_mode).toBe('custom');
    expect(settingsFromForm(form).single_job_work_center_ids).toEqual([4, 9]);
  });

  it('mirrors the server ranges', () => {
    const ok = formFromSettings(base);
    expect(laborAiSettingsSchema.safeParse(ok).success).toBe(true);
    expect(laborAiSettingsSchema.safeParse({ ...ok, auto_close_grace_minutes: 59 }).success).toBe(false);
    expect(laborAiSettingsSchema.safeParse({ ...ok, still_working_hold_minutes: 481 }).success).toBe(false);
    expect(laborAiSettingsSchema.safeParse({ ...ok, auto_approve_after_hours: 168.5 }).success).toBe(false);
    expect(laborAiSettingsSchema.safeParse({ ...ok, auto_approve_after_hours: 0.5 }).success).toBe(true);
    expect(laborAiSettingsSchema.safeParse({ ...ok, auto_close_grace_minutes: Number.NaN }).success).toBe(false);
    expect(
      laborAiSettingsSchema.safeParse({
        ...ok,
        learning_break_windows: Array.from({ length: 7 }, () => ({ start: '12:00', minutes: 30 })),
      }).success
    ).toBe(false);
    expect(
      laborAiSettingsSchema.safeParse({ ...ok, learning_break_windows: [{ start: '12:00', minutes: 121 }] }).success
    ).toBe(false);
    expect(
      laborAiSettingsSchema.safeParse({ ...ok, single_job_mode: 'custom', single_job_work_center_ids: [] }).success
    ).toBe(false);
  });

  it('converts local times', () => {
    expect(minuteToHhMm(0)).toBe('00:00');
    expect(minuteToHhMm(1439)).toBe('23:59');
    expect(hhMmToMinute('09:15')).toBe(555);
  });
});
