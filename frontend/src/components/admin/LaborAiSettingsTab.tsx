/**
 * Admin > Labor AI tab.
 *
 * Edits the company's Labor AI settings (`/labor-ai/settings`): which automatic verbs run,
 * how long Labor AI waits before it closes a forgotten clock, the single-job work centers,
 * and the lunch / break windows learning leaves out. Every threshold and confidence cut-off
 * is a server code constant — nothing here can widen them.
 *
 * Writes are server-GATED, so nothing here is optimistic:
 *   - Save sends every field with the CAS `version`. A 409 shows an inline notice with Reload
 *     (someone saved in between); a 422 / 503 shows the server's reason in a toast.
 *   - A Save that turns auto-close or auto-approve ON first opens a ConfirmDialog fed by the
 *     live preview (`GET /labor-ai/preview`), so the Admin sees what Labor AI would do right
 *     now before it starts writing labor records.
 *   - Run now (learn → fill → sweep, alerts skipped) is confirmed, then reports the counts.
 *     A run already in progress answers 409 and is reported as information, not a failure.
 *
 * RBAC mirrors the server: saving and Run now are Admin only (an API token is refused 403
 * server-side); the preview is Admin / Manager. The tab sits inside the Admin-only
 * AdminSettings route, so these checks are defense in depth.
 */
import React, { useCallback, useEffect, useMemo, useState } from 'react';
import { useFieldArray, useForm, type UseFormRegisterReturn } from 'react-hook-form';
import { zodResolver } from '@hookform/resolvers/zod';
import { ExclamationTriangleIcon, PlusIcon, TrashIcon } from '@heroicons/react/24/outline';
import api from '../../services/api';
import { useAuth } from '../../context/AuthContext';
import { useUnsavedChanges } from '../../hooks/useUnsavedChanges';
import { Button, ConfirmDialog, ErrorState, FormField, LoadingButton, useToast } from '../ui';
import { apiErrorDetail, apiErrorStatus } from '../../utils/apiError';
import { formatCentralDateTime } from '../../utils/centralTime';
import type { UserRole, WorkCenter } from '../../types';
import type {
  LaborAiCounts,
  LaborAiPreview,
  LaborAiRunResponse,
  LaborAiSettingsResponse,
  LaborAiWorkCenterRef,
} from '../../types/laborAi';
import {
  MAX_BREAK_WINDOWS,
  formFromSettings,
  laborAiSettingsSchema,
  settingsFromForm,
  type LaborAiSettingsFormData,
} from '../../validation/laborAi';

type Actor = { role?: UserRole; is_superuser?: boolean } | null | undefined;

const isPrivileged = (actor: Actor) => !!actor && (actor.is_superuser === true || actor.role === 'platform_admin');
/** PUT /labor-ai/settings and POST /labor-ai/run are ADMIN only. */
export const canEditLaborAi = (actor: Actor): boolean => isPrivileged(actor) || actor?.role === 'admin';
/** GET /labor-ai/preview is ADMIN / MANAGER. */
export const canPreviewLaborAi = (actor: Actor): boolean =>
  isPrivileged(actor) || actor?.role === 'admin' || actor?.role === 'manager';

const COUNT_LIMIT = 4;

/** One count dict as "standards learned 12 · entries filled 3" (numeric entries only). */
export function formatCounts(counts: LaborAiCounts | null | undefined): string {
  if (!counts) return '';
  return Object.entries(counts)
    .filter((entry): entry is [string, number] => typeof entry[1] === 'number' && Number.isFinite(entry[1]))
    .slice(0, COUNT_LIMIT)
    .map(([key, value]) => `${key.replace(/_/g, ' ')} ${value}`)
    .join(' · ');
}

const countOf = (counts: Record<string, unknown>, key: string): number | null => {
  const value = counts[key];
  return typeof value === 'number' && Number.isFinite(value) ? value : null;
};

/**
 * The last learn's headline (`state.last_learn_summary`): "214 learned times from 1,830
 * samples". Empty when there is no summary or it carries neither count.
 */
export function learnSummaryText(summary: Record<string, unknown> | null | undefined): string {
  if (!summary) return '';
  const keys = countOf(summary, 'keys');
  const samples = countOf(summary, 'samples');
  const parts: string[] = [];
  if (keys !== null) parts.push(`${keys.toLocaleString('en-US')} learned ${keys === 1 ? 'time' : 'times'}`);
  if (samples !== null) {
    const text = `${samples.toLocaleString('en-US')} ${samples === 1 ? 'sample' : 'samples'}`;
    parts.push(parts.length ? `from ${text}` : text);
  }
  return parts.join(' ');
}

/** The Run now toast text. */
export function describeRunResult(result: LaborAiRunResponse): string {
  if (result.disabled) return 'Labor AI is turned off for this company, so nothing ran.';
  const parts = [
    ['Learned', formatCounts(result.learned)],
    ['Filled', formatCounts(result.fill)],
    ['Sweep', formatCounts(result.sweep)],
  ]
    .filter(([, text]) => text)
    .map(([label, text]) => `${label}: ${text}`);
  return parts.length ? `Labor AI ran. ${parts.join('. ')}.` : 'Labor AI ran.';
}

/** The confirm text for turning automation on, built from the live preview. */
export function describePreview(
  preview: LaborAiPreview | null,
  options: { sweepStale: boolean; previewError: string | null; turningOn: string[] }
): string {
  const lines: string[] = [];
  lines.push(
    `Labor AI will start to ${options.turningOn.join(' and ')} on its own. Every change it makes is audited and can be reverted.`
  );
  if (preview) {
    lines.push(
      `Would close ${preview.would_close_now} now (${preview.would_close_hard} with hard evidence) and approve ${preview.would_approve_now}. ${preview.backlog_open_due} older open clocks stay with you.`
    );
    if (preview.close_accuracy) {
      lines.push(
        `Past suggested clock-outs were off by a median of ${preview.close_accuracy.median_abs_minutes} min (90% within ${preview.close_accuracy.p90_abs_minutes} min, ${preview.close_accuracy.n_edited_or_independent} compared).`
      );
    }
  } else if (options.previewError) {
    lines.push(`The preview could not be loaded: ${options.previewError}`);
  } else {
    lines.push('Loading what Labor AI would do right now…');
  }
  if (options.sweepStale) {
    lines.push('Nothing will happen until the Labor AI worker jobs run.');
  }
  return lines.join('\n\n');
}

const SECTION_CLASS = 'rounded-sm border border-surface-200 bg-fd-panel p-4 space-y-4';
const SECTION_TITLE_CLASS = 'text-sm font-semibold uppercase tracking-wide text-slate-200';

interface ToggleFieldProps {
  label: string;
  help: string;
  disabled: boolean;
  checkbox: UseFormRegisterReturn;
  checked: boolean;
}

function ToggleField({ label, help, disabled, checkbox, checked }: ToggleFieldProps) {
  return (
    <FormField label={label} help={help}>
      {field => (
        <div className="flex items-center gap-2">
          <input type="checkbox" className="checkbox checkbox-sm" disabled={disabled} {...field} {...checkbox} />
          <span aria-hidden="true" className="text-xs text-slate-400">
            {checked ? 'On' : 'Off'}
          </span>
        </div>
      )}
    </FormField>
  );
}

const EMPTY_FORM: LaborAiSettingsFormData = {
  enabled: true,
  operator_prompts: true,
  supervisor_alerts: true,
  fill_estimates: true,
  auto_approve: false,
  auto_close: false,
  single_job_mode: 'default',
  single_job_work_center_ids: [],
  auto_close_grace_minutes: 240,
  still_working_hold_minutes: 120,
  auto_approve_after_hours: 24,
  learning_break_windows: [],
};

export default function LaborAiSettingsTab() {
  const { user } = useAuth();
  const { showToast } = useToast();
  const canEdit = canEditLaborAi(user);
  const canPreview = canPreviewLaborAi(user);

  const [settings, setSettings] = useState<LaborAiSettingsResponse | null>(null);
  const [workCenters, setWorkCenters] = useState<WorkCenter[]>([]);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [conflictDetail, setConflictDetail] = useState<string | null>(null);

  // Save-time automation confirm.
  const [pendingSave, setPendingSave] = useState<LaborAiSettingsFormData | null>(null);
  const [preview, setPreview] = useState<LaborAiPreview | null>(null);
  const [previewLoading, setPreviewLoading] = useState(false);
  const [previewError, setPreviewError] = useState<string | null>(null);

  // Run now.
  const [confirmRun, setConfirmRun] = useState(false);
  const [running, setRunning] = useState(false);

  const form = useForm<LaborAiSettingsFormData>({
    resolver: zodResolver(laborAiSettingsSchema),
    defaultValues: EMPTY_FORM,
    mode: 'onBlur',
  });
  const {
    register,
    handleSubmit,
    reset,
    watch,
    setValue,
    control,
    formState: { errors, isDirty },
  } = form;
  const { fields, append, remove } = useFieldArray({ control, name: 'learning_break_windows' });
  const { markSaved, confirmDiscard } = useUnsavedChanges(isDirty);

  const applySettings = useCallback(
    (next: LaborAiSettingsResponse) => {
      setSettings(next);
      reset(formFromSettings(next));
      setConflictDetail(null);
    },
    [reset]
  );

  const load = useCallback(async () => {
    setLoading(true);
    setLoadError(null);
    const [settingsRes, workCentersRes] = await Promise.allSettled([
      api.getLaborAiSettings(),
      api.getWorkCenters(true),
    ]);
    if (settingsRes.status === 'fulfilled') {
      applySettings(settingsRes.value);
    } else {
      setLoadError(apiErrorDetail(settingsRes.reason, 'Could not load the Labor AI settings.'));
    }
    if (workCentersRes.status === 'fulfilled') setWorkCenters(workCentersRes.value);
    setLoading(false);
  }, [applySettings]);

  useEffect(() => {
    void load();
  }, [load]);

  const values = watch();

  /** Active work centers plus any in force the active list does not carry, by name. */
  const workCenterChoices = useMemo<LaborAiWorkCenterRef[]>(() => {
    const byId = new Map<number, LaborAiWorkCenterRef>();
    for (const wc of workCenters) byId.set(wc.id, { id: wc.id, name: wc.name });
    for (const wc of settings?.effective_single_job_work_centers ?? []) {
      if (!byId.has(wc.id)) byId.set(wc.id, wc);
    }
    return Array.from(byId.values()).sort((a, b) => a.name.localeCompare(b.name));
  }, [workCenters, settings]);

  const toggleWorkCenter = (id: number, checked: boolean) => {
    const current = values.single_job_work_center_ids ?? [];
    const next = checked ? Array.from(new Set([...current, id])) : current.filter(value => value !== id);
    setValue('single_job_work_center_ids', next, { shouldDirty: true, shouldValidate: true });
  };

  const save = async (data: LaborAiSettingsFormData) => {
    if (!settings) return;
    setSaving(true);
    try {
      const next = await api.updateLaborAiSettings({ ...settingsFromForm(data), version: settings.version });
      markSaved();
      applySettings(next);
      setPendingSave(null);
      showToast('success', 'Labor AI settings saved.');
    } catch (err) {
      const detail = apiErrorDetail(err, 'Could not save the Labor AI settings.');
      setPendingSave(null);
      if (apiErrorStatus(err) === 409) {
        setConflictDetail(detail);
      } else {
        showToast('error', detail);
      }
    } finally {
      setSaving(false);
    }
  };

  const turningOn = (data: LaborAiSettingsFormData): string[] => {
    if (!settings) return [];
    const labels: string[] = [];
    if (data.auto_close && !settings.auto_close) labels.push('close forgotten clocks');
    if (data.auto_approve && !settings.auto_approve) labels.push('approve clean entries');
    return labels;
  };

  const onSubmit = async (data: LaborAiSettingsFormData) => {
    if (turningOn(data).length === 0) {
      await save(data);
      return;
    }
    setPendingSave(data);
    setPreview(null);
    setPreviewError(null);
    if (!canPreview) return;
    setPreviewLoading(true);
    try {
      setPreview(await api.getLaborAiPreview());
    } catch (err) {
      setPreviewError(apiErrorDetail(err, 'Unknown error.'));
    } finally {
      setPreviewLoading(false);
    }
  };

  const handleReload = () => {
    if (!confirmDiscard()) return;
    void load();
  };

  const runNow = async () => {
    setRunning(true);
    try {
      const result = await api.runLaborAi();
      showToast(result.disabled ? 'info' : 'success', describeRunResult(result));
      try {
        const fresh = await api.getLaborAiSettings();
        if (isDirty) setSettings(fresh);
        else applySettings(fresh);
      } catch {
        // The status block keeps its previous times; the run itself succeeded.
      }
    } catch (err) {
      const detail = apiErrorDetail(err, 'Labor AI could not run.');
      if (apiErrorStatus(err) === 409) showToast('info', detail);
      else showToast('error', detail);
    } finally {
      setRunning(false);
      setConfirmRun(false);
    }
  };

  if (loading) {
    return (
      <div className="flex items-center justify-center py-12">
        <div className="spinner h-8 w-8" aria-label="Loading Labor AI settings" role="status" />
      </div>
    );
  }
  if (loadError || !settings) {
    return <ErrorState message={loadError ?? 'Could not load the Labor AI settings.'} onRetry={() => void load()} />;
  }

  const inputsDisabled = !canEdit || saving;
  const state = settings.state;
  const singleJobError =
    errors.single_job_work_center_ids?.message ?? errors.single_job_work_center_ids?.root?.message ?? null;
  const pendingLabels = pendingSave ? turningOn(pendingSave) : [];

  return (
    <div className="space-y-4" data-testid="labor-ai-settings">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h2 className="text-lg font-semibold text-slate-100">Labor AI</h2>
          <p className="text-sm text-slate-400">
            Learns how long work takes, reviews clock-ins, reminds operators and can close forgotten clocks. Payroll
            hours are never changed without an audit row.
          </p>
        </div>
        {canEdit && (
          <LoadingButton variant="secondary" size="sm" loading={running} onClick={() => setConfirmRun(true)}>
            Run now
          </LoadingButton>
        )}
      </div>

      {!canEdit && (
        <p className="rounded-sm border border-surface-200 bg-fd-panel px-3 py-2 text-xs text-slate-400" role="note">
          Only an Admin can change these settings.
        </p>
      )}

      {state.sweep_stale && (
        <div
          className="flex items-start gap-2 rounded-sm border border-fd-amber/50 bg-fd-amber/10 px-3 py-2 text-sm text-amber-200"
          role="status"
          data-testid="labor-ai-settings-stale"
        >
          <ExclamationTriangleIcon className="mt-0.5 h-4 w-4 shrink-0" aria-hidden="true" />
          <span>
            The Labor AI background sweep has not run in the last hour. Nothing automatic happens until the worker jobs
            listed below are enabled.
          </span>
        </div>
      )}

      {conflictDetail && (
        <div
          className="flex flex-wrap items-center justify-between gap-2 rounded-sm border border-fd-red/50 bg-fd-red/10 px-3 py-2 text-sm text-red-200"
          role="alert"
          data-testid="labor-ai-settings-conflict"
        >
          <span>{conflictDetail} Someone else saved these settings. Reload to see their changes.</span>
          <Button variant="secondary" size="sm" onClick={handleReload}>
            Reload
          </Button>
        </div>
      )}

      <form onSubmit={handleSubmit(onSubmit)} className="space-y-4" noValidate>
        <section className={SECTION_CLASS} aria-labelledby="labor-ai-automatic">
          <h3 id="labor-ai-automatic" className={SECTION_TITLE_CLASS}>
            Automatic actions
          </h3>
          <div className="grid gap-4 md:grid-cols-2">
            <ToggleField
              label="Labor AI"
              help="Learning, suggestions and reviews. Off stops every Labor AI action."
              disabled={inputsDisabled}
              checked={values.enabled}
              checkbox={register('enabled')}
            />
            <ToggleField
              label="Fill blank estimates"
              help="Fills zero setup / run estimates from learned times. A person's edit always wins."
              disabled={inputsDisabled}
              checked={values.fill_estimates}
              checkbox={register('fill_estimates')}
            />
            <ToggleField
              label="Close forgotten clocks"
              help="Off = shadow mode: Labor AI only says what it would close. On closes them after the grace period."
              disabled={inputsDisabled}
              checked={values.auto_close}
              checkbox={register('auto_close')}
            />
            <ToggleField
              label="Approve clean entries"
              help="Off = shadow mode. On approves entries that look right after the approval delay."
              disabled={inputsDisabled}
              checked={values.auto_approve}
              checkbox={register('auto_approve')}
            />
          </div>
        </section>

        <section className={SECTION_CLASS} aria-labelledby="labor-ai-prompts">
          <h3 id="labor-ai-prompts" className={SECTION_TITLE_CLASS}>
            Prompts and alerts
          </h3>
          <div className="grid gap-4 md:grid-cols-2">
            <ToggleField
              label="Operator prompts"
              help="Reminders on the kiosk, crew station, Time Clock and Check In when a clock looks forgotten."
              disabled={inputsDisabled}
              checked={values.operator_prompts}
              checkbox={register('operator_prompts')}
            />
            <ToggleField
              label="Supervisor alerts"
              help="In-app digests of entries that need a person."
              disabled={inputsDisabled}
              checked={values.supervisor_alerts}
              checkbox={register('supervisor_alerts')}
            />
          </div>
        </section>

        <section className={SECTION_CLASS} aria-labelledby="labor-ai-single-job">
          <h3 id="labor-ai-single-job" className={SECTION_TITLE_CLASS}>
            Single-job work centers
          </h3>
          <FormField
            label="Which machines run one job at a time"
            help="Clocking in to a new job on one of these asks the operator to clock out of the old one first."
          >
            {field => (
              <select className="input max-w-md" disabled={inputsDisabled} {...field} {...register('single_job_mode')}>
                <option value="default">Default — none</option>
                <option value="custom">Choose work centers</option>
              </select>
            )}
          </FormField>
          {values.single_job_mode === 'default' ? (
            <p className="text-xs text-slate-400" data-testid="labor-ai-single-job-default">
              {settings.effective_single_job_work_centers.length
                ? `In force now: ${settings.effective_single_job_work_centers.map(wc => wc.name).join(', ')}`
                : 'None. Operators can keep several clocks open at once on any machine, lasers included.'}
            </p>
          ) : (
            <fieldset
              className="space-y-2"
              aria-describedby={singleJobError ? 'labor-ai-single-job-error' : undefined}
              aria-invalid={singleJobError ? true : undefined}
            >
              <legend className="sr-only">Single-job work centers</legend>
              {workCenterChoices.length === 0 ? (
                <p className="text-xs text-slate-400">No active work centers.</p>
              ) : (
                <div className="grid gap-1 sm:grid-cols-2 lg:grid-cols-3">
                  {workCenterChoices.map(wc => {
                    const checked = values.single_job_work_center_ids.includes(wc.id);
                    return (
                      <label key={wc.id} className="flex items-center gap-2 text-sm text-slate-200">
                        <input
                          type="checkbox"
                          className="checkbox checkbox-xs"
                          checked={checked}
                          disabled={inputsDisabled}
                          onChange={event => toggleWorkCenter(wc.id, event.target.checked)}
                        />
                        {wc.name}
                      </label>
                    );
                  })}
                </div>
              )}
              {singleJobError && (
                <p id="labor-ai-single-job-error" role="alert" className="text-xs text-fd-red">
                  {singleJobError}
                </p>
              )}
            </fieldset>
          )}
        </section>

        <section className={SECTION_CLASS} aria-labelledby="labor-ai-timing">
          <h3 id="labor-ai-timing" className={SECTION_TITLE_CLASS}>
            Timing
          </h3>
          <div className="grid gap-4 md:grid-cols-3">
            <FormField
              label="Grace before closing (minutes)"
              help="60 to 720. How long after the shift ends Labor AI waits before it closes a forgotten clock."
              error={errors.auto_close_grace_minutes?.message}
            >
              {field => (
                <input
                  type="number"
                  className="input tabular-nums"
                  min={60}
                  max={720}
                  step={1}
                  disabled={inputsDisabled}
                  {...field}
                  {...register('auto_close_grace_minutes', { valueAsNumber: true })}
                />
              )}
            </FormField>
            <FormField
              label="Still working quiets for (minutes)"
              help="15 to 480. How long one Still working tap quiets prompts and automatic closing."
              error={errors.still_working_hold_minutes?.message}
            >
              {field => (
                <input
                  type="number"
                  className="input tabular-nums"
                  min={15}
                  max={480}
                  step={1}
                  disabled={inputsDisabled}
                  {...field}
                  {...register('still_working_hold_minutes', { valueAsNumber: true })}
                />
              )}
            </FormField>
            <FormField
              label="Approval delay (hours)"
              help="0 to 168. How long a clean entry waits before Labor AI approves it."
              error={errors.auto_approve_after_hours?.message}
            >
              {field => (
                <input
                  type="number"
                  className="input tabular-nums"
                  min={0}
                  max={168}
                  step="any"
                  disabled={inputsDisabled}
                  {...field}
                  {...register('auto_approve_after_hours', { valueAsNumber: true })}
                />
              )}
            </FormField>
          </div>
        </section>

        <section className={SECTION_CLASS} aria-labelledby="labor-ai-breaks">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h3 id="labor-ai-breaks" className={SECTION_TITLE_CLASS}>
              Lunch and break windows
            </h3>
            {canEdit && (
              <Button
                variant="secondary"
                size="sm"
                disabled={inputsDisabled || fields.length >= MAX_BREAK_WINDOWS}
                onClick={() => append({ start: '12:00', minutes: 30 })}
              >
                <PlusIcon className="mr-1 h-4 w-4" aria-hidden="true" />
                Add window
              </Button>
            )}
          </div>
          <p className="text-xs text-slate-400">
            Central time. Learned times leave these windows out. Payroll and hour totals are not affected. Up to{' '}
            {MAX_BREAK_WINDOWS}.
          </p>
          {fields.length === 0 ? (
            <p className="text-sm text-slate-400" data-testid="labor-ai-no-breaks">
              No break windows.
            </p>
          ) : (
            <ul className="space-y-2">
              {fields.map((row, index) => (
                <li key={row.id} className="flex flex-wrap items-end gap-3" data-testid={`labor-ai-break-${index}`}>
                  <FormField
                    label={`Window ${index + 1} start`}
                    error={errors.learning_break_windows?.[index]?.start?.message}
                  >
                    {field => (
                      <input
                        type="time"
                        className="input input-sm w-32 tabular-nums"
                        disabled={inputsDisabled}
                        {...field}
                        {...register(`learning_break_windows.${index}.start` as const)}
                      />
                    )}
                  </FormField>
                  <FormField
                    label={`Window ${index + 1} length (minutes)`}
                    error={errors.learning_break_windows?.[index]?.minutes?.message}
                  >
                    {field => (
                      <input
                        type="number"
                        className="input input-sm w-28 tabular-nums"
                        min={1}
                        max={120}
                        step={1}
                        disabled={inputsDisabled}
                        {...field}
                        {...register(`learning_break_windows.${index}.minutes` as const, { valueAsNumber: true })}
                      />
                    )}
                  </FormField>
                  {canEdit && (
                    <Button
                      variant="ghost"
                      size="sm"
                      disabled={inputsDisabled}
                      aria-label={`Remove break window ${index + 1}`}
                      onClick={() => remove(index)}
                    >
                      <TrashIcon className="h-4 w-4" aria-hidden="true" />
                    </Button>
                  )}
                </li>
              ))}
            </ul>
          )}
          {errors.learning_break_windows?.message && (
            <p role="alert" className="text-xs text-fd-red">
              {errors.learning_break_windows.message}
            </p>
          )}
        </section>

        {canEdit && (
          <div className="flex flex-wrap items-center justify-end gap-2">
            {isDirty && <span className="text-xs text-amber-200">Unsaved changes</span>}
            <LoadingButton type="submit" variant="primary" loading={saving} disabled={!isDirty}>
              Save settings
            </LoadingButton>
          </div>
        )}
      </form>

      <section className={SECTION_CLASS} aria-labelledby="labor-ai-status" data-testid="labor-ai-status">
        <h3 id="labor-ai-status" className={SECTION_TITLE_CLASS}>
          Status
        </h3>
        <dl className="grid gap-x-6 gap-y-2 text-sm sm:grid-cols-[max-content_1fr]">
          <dt className="text-slate-400">Last learned</dt>
          <dd className="tabular-nums text-slate-200">
            {state.last_learned_at ? formatCentralDateTime(state.last_learned_at) : 'Never'}
            {learnSummaryText(state.last_learn_summary) && (
              <span data-testid="labor-ai-last-learn-summary" className="ml-2 text-slate-400">
                ({learnSummaryText(state.last_learn_summary)})
              </span>
            )}
          </dd>
          <dt className="text-slate-400">Last sweep</dt>
          <dd className="tabular-nums text-slate-200">
            {state.last_sweep_at ? formatCentralDateTime(state.last_sweep_at) : 'Never'}
          </dd>
          <dt className="text-slate-400">Auto-close on since</dt>
          <dd className="tabular-nums text-slate-200">
            {settings.auto_close_enabled_at ? formatCentralDateTime(settings.auto_close_enabled_at) : '—'}
          </dd>
          <dt className="text-slate-400">Last saved</dt>
          <dd className="text-slate-200">
            {settings.updated_at
              ? `${formatCentralDateTime(settings.updated_at)}${settings.updated_by_name ? ` by ${settings.updated_by_name}` : ''}`
              : 'Never — the defaults are in force'}
          </dd>
          <dt className="text-slate-400">Worker jobs to enable</dt>
          <dd className="text-slate-200">
            {settings.cron_job_names.length ? (
              <span className="flex flex-wrap gap-1">
                {settings.cron_job_names.map(name => (
                  <code key={name} className="rounded-sm border border-surface-200 px-1 text-xs">
                    {name}
                  </code>
                ))}
              </span>
            ) : (
              '—'
            )}
          </dd>
        </dl>
        <p className="text-xs text-slate-400">Add these names to the worker&apos;s WORKER_CRON_JOBS setting.</p>
      </section>

      <ConfirmDialog
        open={pendingSave !== null}
        title="Turn on automatic Labor AI actions?"
        message={describePreview(preview, {
          sweepStale: state.sweep_stale,
          previewError: canPreview ? previewError : null,
          turningOn: pendingLabels,
        })}
        confirmLabel="Turn on and save"
        variant="warning"
        pending={saving || previewLoading}
        onConfirm={() => {
          if (pendingSave) void save(pendingSave);
        }}
        onCancel={() => setPendingSave(null)}
      />

      <ConfirmDialog
        open={confirmRun}
        title="Run Labor AI now?"
        message={
          'Labor AI learns from completed work, fills blank estimates and runs one review sweep now. Supervisor alerts are skipped.\n\nIt closes or approves entries only where those actions are turned on.'
        }
        confirmLabel="Run now"
        variant="info"
        pending={running}
        onConfirm={() => void runNow()}
        onCancel={() => setConfirmRun(false)}
      />
    </div>
  );
}
