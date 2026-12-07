/**
 * Admin → Labor AI settings form schema.
 *
 * Mirrors `LaborAiSettingsUpdate` in `backend/app/schemas/labor_ai.py` range for range, so a
 * value the server would answer 422 is refused here first. The server stays the enforcement:
 * this only saves a round trip and words the error next to the field.
 *
 * Form shape differs from the wire in two places, both converted by `settingsFromForm`:
 *   - single-job work centers carry a `mode`: `default` sends an explicit `null` (the server's
 *     default: no single-job work center, owner ruling 2026-12-07); `custom` sends the checked ids.
 *   - break windows are edited as a local "HH:MM" start, sent as `start_minute`.
 */
import { z } from 'zod';
import type { LaborAiSettingsFields, LaborAiSettingsResponse } from '../types/laborAi';

export const MAX_BREAK_WINDOWS = 6;
export const MAX_SINGLE_JOB_WORK_CENTERS = 200;

const numberField = (min: number, max: number, { integer }: { integer: boolean }) => {
  const base = z.number({ error: 'Enter a number' });
  const typed = integer ? base.int({ error: 'Enter a whole number' }) : base;
  return typed
    .min(min, { error: `Enter a value from ${min} to ${max}` })
    .max(max, { error: `Enter a value from ${min} to ${max}` });
};

const HH_MM = /^([01]\d|2[0-3]):([0-5]\d)$/;

export const breakWindowSchema = z.object({
  start: z.string().regex(HH_MM, { error: 'Enter a start time' }),
  minutes: numberField(1, 120, { integer: true }),
});

export const laborAiSettingsSchema = z
  .object({
    enabled: z.boolean(),
    operator_prompts: z.boolean(),
    supervisor_alerts: z.boolean(),
    fill_estimates: z.boolean(),
    auto_approve: z.boolean(),
    auto_close: z.boolean(),
    single_job_mode: z.enum(['default', 'custom']),
    single_job_work_center_ids: z.array(z.number().int()).max(MAX_SINGLE_JOB_WORK_CENTERS),
    auto_close_grace_minutes: numberField(60, 720, { integer: true }),
    still_working_hold_minutes: numberField(15, 480, { integer: true }),
    auto_approve_after_hours: numberField(0, 168, { integer: false }),
    learning_break_windows: z
      .array(breakWindowSchema)
      .max(MAX_BREAK_WINDOWS, { error: `At most ${MAX_BREAK_WINDOWS} break windows` }),
  })
  .superRefine((value, ctx) => {
    if (value.single_job_mode === 'custom' && value.single_job_work_center_ids.length === 0) {
      ctx.addIssue({
        code: 'custom',
        path: ['single_job_work_center_ids'],
        message: 'Pick at least one work center, or use the default (none)',
      });
    }
  });

export type LaborAiSettingsFormData = z.infer<typeof laborAiSettingsSchema>;

/** 0..1439 minutes after local midnight → "HH:MM". */
export function minuteToHhMm(minute: number): string {
  const safe = Math.min(1439, Math.max(0, Math.round(minute)));
  const h = Math.floor(safe / 60);
  const m = safe % 60;
  return `${String(h).padStart(2, '0')}:${String(m).padStart(2, '0')}`;
}

/** "HH:MM" → minutes after local midnight. Callers pass a value the schema accepted. */
export function hhMmToMinute(value: string): number {
  const match = HH_MM.exec(value);
  if (!match) return 0;
  return Number(match[1]) * 60 + Number(match[2]);
}

/** The server's settings as form values. */
export function formFromSettings(settings: LaborAiSettingsResponse): LaborAiSettingsFormData {
  const custom = settings.single_job_work_center_ids !== null && settings.single_job_work_center_ids !== undefined;
  return {
    enabled: settings.enabled,
    operator_prompts: settings.operator_prompts,
    supervisor_alerts: settings.supervisor_alerts,
    fill_estimates: settings.fill_estimates,
    auto_approve: settings.auto_approve,
    auto_close: settings.auto_close,
    single_job_mode: custom ? 'custom' : 'default',
    single_job_work_center_ids: custom
      ? [...(settings.single_job_work_center_ids ?? [])]
      : settings.effective_single_job_work_centers.map(wc => wc.id),
    auto_close_grace_minutes: settings.auto_close_grace_minutes,
    still_working_hold_minutes: settings.still_working_hold_minutes,
    auto_approve_after_hours: settings.auto_approve_after_hours,
    learning_break_windows: (settings.learning_break_windows ?? []).map(window => ({
      start: minuteToHhMm(window.start_minute),
      minutes: window.minutes,
    })),
  };
}

/** Form values as the PUT body fields (the caller adds `version`). */
export function settingsFromForm(values: LaborAiSettingsFormData): LaborAiSettingsFields {
  return {
    enabled: values.enabled,
    operator_prompts: values.operator_prompts,
    supervisor_alerts: values.supervisor_alerts,
    fill_estimates: values.fill_estimates,
    auto_approve: values.auto_approve,
    auto_close: values.auto_close,
    single_job_work_center_ids:
      values.single_job_mode === 'custom' ? [...values.single_job_work_center_ids].sort((a, b) => a - b) : null,
    auto_close_grace_minutes: values.auto_close_grace_minutes,
    still_working_hold_minutes: values.still_working_hold_minutes,
    auto_approve_after_hours: values.auto_approve_after_hours,
    learning_break_windows: values.learning_break_windows.map(window => ({
      start_minute: hhMmToMinute(window.start),
      minutes: window.minutes,
    })),
  };
}
