/**
 * Import the legacy unit change log workbook (Unit Change Log PR 4d): upload → preview → commit.
 *
 * Admin / Manager only (owner decision Q1) — the caller gates the button, the server gates the
 * routes and refuses every API token. One workbook holds one sheet per unit drawing, so a sheet
 * can describe a unit other than the part this dialog was opened from; each sheet names its own
 * unit part.
 *
 * The preview writes nothing. It returns a `source_hash` for the file and a `plan_hash` per sheet,
 * plus every flag a person must judge (splice siblings with the same size, sub-items not marked
 * SPLICED, cell comments — flagged only, never imported (owner decision Q4) — blank statuses,
 * drawing / revision disagreements, an existing unit with no customer that the import will not
 * link), the skipped reminder cells and the unmapped initials. Nothing is auto-fixed.
 *
 * Initials are never inferred: each raw value is mapped to a user here, or stays legacy text on the
 * entry. The resolved users are part of the plan hash, so changing the map (or the customer) makes
 * the preview stale and the dialog requires a fresh preview before it will commit. No sheet is
 * selected by default — the person picks exactly which sheets to commit. Server-gated end to end, so
 * nothing here is optimistic: a 409 (file, map or database changed, or a sheet error) is shown
 * verbatim and asks for a new preview.
 */

import React, { useEffect, useMemo, useState } from 'react';
import { ArrowUpTrayIcon, CheckCircleIcon, DocumentMagnifyingGlassIcon } from '@heroicons/react/24/outline';
import api from '../../../services/api';
import { Button, ComboBox, FormField, LoadingButton, Modal, useToast, type ComboBoxOption } from '../../ui';
import { toDisplayString } from '../../../utils/apiError';
import { formatChangeDate, PART_CHANGE_STATUS_LABELS } from '../../../utils/partChangeLabels';
import type { CustomerNameOption } from '../../../types/api';
import type { User } from '../../../types';
import type {
  ChangeLogImportEntry,
  ChangeLogImportInitials,
  ChangeLogImportIssue,
  ChangeLogImportResponse,
  ChangeLogImportSheet,
  ChangeLogInitialsMap,
} from '../../../types/partChangeImport';

interface ChangeLogImportDialogProps {
  open: boolean;
  /** The customer the unit parts link to, pre-filled from the part the dialog opened on. */
  defaultCustomerId?: number | null;
  onClose: () => void;
  /** After a commit, so the tab and page re-read. */
  onCommitted: (result: ChangeLogImportResponse) => void;
}

type Step = 'upload' | 'preview' | 'done';

export const FLAG_LABELS: Record<string, string> = {
  splice_same_size: 'Splice siblings, same size',
  sub_item_not_spliced: 'Sub-item not marked SPLICED',
  cell_comment: 'Cell comment (not imported)',
  blank_status: 'Blank status (imported as Open)',
  drawing_mismatch: 'Drawing # disagreement',
  revision_mismatch: 'Revision disagreement',
  float_item_number: 'Item # stored as a decimal',
  unit_customer_not_set: 'Unit has no customer (not linked)',
};

const GROUP_LABELS: Record<string, string> = {
  eng: 'Engineering change',
  sug: 'Floor suggestion',
};

const ENTRY_OUTCOME: Record<string, { label: string; className: string }> = {
  new: { label: 'New', className: 'bg-blue-500/20 text-blue-300' },
  already_imported: { label: 'Already imported', className: 'bg-slate-800/50 text-slate-400' },
  already_recorded: { label: 'Already recorded', className: 'bg-slate-800/50 text-slate-400' },
};

const LINE_OUTCOME: Record<string, { label: string; className: string }> = {
  add: { label: 'Add to BOM', className: 'bg-blue-500/20 text-blue-300' },
  on_bom: { label: 'On BOM', className: 'bg-slate-800/50 text-slate-400' },
};

const NEUTRAL_CHIP = 'bg-slate-800/50 text-slate-400';
const CHIP_BASE = 'inline-flex rounded-sm px-2 py-0.5 text-xs font-medium';

/** Order-independent key of the inputs a preview was planned with. */
function planInputsKey(customerId: number | null, map: ChangeLogInitialsMap): string {
  const pairs = Object.keys(map)
    .sort()
    .map(key => [key, map[key]]);
  return JSON.stringify([customerId, pairs]);
}

function where(issue: { row?: number | null; column?: string | null; cell?: string | null }): string {
  if (issue.cell) return issue.cell;
  const parts: string[] = [];
  if (issue.row) parts.push(`Row ${issue.row}`);
  if (issue.column) parts.push(`col ${issue.column}`);
  return parts.join(' · ');
}

interface CommitRefusal {
  message: string;
  errors: ChangeLogImportIssue[];
}

/** A structured 409 (`{message, errors: [...]}`), or null for a plain detail string. */
function refusalFrom(err: unknown): CommitRefusal | null {
  const detail = (err as { response?: { data?: { detail?: unknown } } })?.response?.data?.detail;
  if (detail && typeof detail === 'object' && !Array.isArray(detail)) {
    const record = detail as { message?: unknown; errors?: unknown };
    if (Array.isArray(record.errors)) {
      const errors = record.errors.map(item => {
        const row = (item ?? {}) as Record<string, unknown>;
        return {
          sheet: typeof row.sheet === 'string' ? row.sheet : null,
          row: typeof row.row === 'number' ? row.row : null,
          column: typeof row.column === 'string' ? row.column : null,
          message: toDisplayString(row.message ?? row.error ?? row),
        };
      });
      return { message: toDisplayString(record.message) || 'The import was refused.', errors };
    }
  }
  return null;
}

function errorText(err: unknown, fallback: string): string {
  return toDisplayString((err as { response?: { data?: { detail?: unknown } } })?.response?.data?.detail) || fallback;
}

/** A sheet the person may choose: planned without errors, with a hash to echo. */
function isSelectable(sheet: ChangeLogImportSheet): boolean {
  return sheet.status === 'ok' && !!sheet.plan_hash && (sheet.errors ?? []).length === 0;
}

/** Every raw initials value across the sheets, counts summed, with the user it maps to (if any). */
function collectInitials(sheets: ChangeLogImportSheet[]): ChangeLogImportInitials[] {
  const byInitials = new Map<string, ChangeLogImportInitials>();
  for (const sheet of sheets) {
    for (const item of [...(sheet.mapped_initials ?? []), ...(sheet.unmapped_initials ?? [])]) {
      const current = byInitials.get(item.initials);
      if (current) {
        current.count += item.count;
        current.user_id = current.user_id ?? item.user_id;
        current.user_name = current.user_name ?? item.user_name;
      } else {
        byInitials.set(item.initials, { ...item });
      }
    }
  }
  return Array.from(byInitials.values()).sort((a, b) => a.initials.localeCompare(b.initials));
}

function userLabel(user: Pick<User, 'first_name' | 'last_name' | 'employee_id' | 'email'>): string {
  const name = `${user.first_name ?? ''} ${user.last_name ?? ''}`.trim();
  return name || user.email || user.employee_id;
}

function plural(count: number, one: string, many: string): string {
  return `${count} ${count === 1 ? one : many}`;
}

export function ChangeLogImportDialog({ open, defaultCustomerId, onClose, onCommitted }: ChangeLogImportDialogProps) {
  const { showToast } = useToast();
  const [step, setStep] = useState<Step>('upload');
  const [file, setFile] = useState<File | null>(null);
  const [customerId, setCustomerId] = useState<number | null>(defaultCustomerId ?? null);
  const [customers, setCustomers] = useState<CustomerNameOption[] | null>(null);
  const [users, setUsers] = useState<User[] | null>(null);
  const [initialsMap, setInitialsMap] = useState<ChangeLogInitialsMap>({});
  const [preview, setPreview] = useState<ChangeLogImportResponse | null>(null);
  const [previewKey, setPreviewKey] = useState('');
  const [selected, setSelected] = useState<string[]>([]);
  const [result, setResult] = useState<ChangeLogImportResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [refusal, setRefusal] = useState<CommitRefusal | null>(null);

  // A fresh start every time the dialog opens.
  useEffect(() => {
    if (!open) return;
    setStep('upload');
    setFile(null);
    setCustomerId(defaultCustomerId ?? null);
    setInitialsMap({});
    setPreview(null);
    setPreviewKey('');
    setSelected([]);
    setResult(null);
    setError('');
    setRefusal(null);
  }, [open, defaultCustomerId]);

  useEffect(() => {
    if (!open || customers !== null) return;
    let cancelled = false;
    api
      .getCustomerNames()
      .then(list => {
        if (!cancelled) setCustomers([...list].sort((a, b) => a.name.localeCompare(b.name)));
      })
      .catch(() => {
        if (!cancelled) setCustomers([]);
      });
    return () => {
      cancelled = true;
    };
  }, [open, customers]);

  // Users only matter once a preview lists initials; Admin / Manager may read the list. The server
  // accepts only active users of the company, so only those are offered.
  useEffect(() => {
    if (step !== 'preview' || users !== null) return;
    let cancelled = false;
    api
      .getUsers()
      .then((list: User[]) => {
        if (!cancelled) setUsers(list.filter(user => user.is_active !== false));
      })
      .catch(() => {
        if (!cancelled) setUsers([]);
      });
    return () => {
      cancelled = true;
    };
  }, [step, users]);

  const customerOptions: ComboBoxOption[] = useMemo(
    () => (customers ?? []).map(customer => ({ value: String(customer.id), label: customer.name })),
    [customers]
  );
  const userOptions: ComboBoxOption[] = useMemo(
    () =>
      (users ?? [])
        .map(user => ({ value: String(user.id), label: userLabel(user), hint: user.employee_id }))
        .sort((a, b) => a.label.localeCompare(b.label)),
    [users]
  );
  const initials = useMemo(() => collectInitials(preview?.sheets ?? []), [preview]);

  const stale = !!preview && planInputsKey(customerId, initialsMap) !== previewKey;

  const runPreview = async (event?: React.FormEvent) => {
    event?.preventDefault();
    if (!file || !customerId || loading) return;
    setLoading(true);
    setError('');
    setRefusal(null);
    try {
      const response = await api.previewPartChangeLogImport({
        file,
        customer_id: customerId,
        initials_map: initialsMap,
      });
      setPreview(response);
      setPreviewKey(planInputsKey(customerId, initialsMap));
      // Keep a choice only while the sheet is still committable.
      setSelected(current =>
        current.filter(name => response.sheets.some(sheet => sheet.sheet_name === name && isSelectable(sheet)))
      );
      setStep('preview');
    } catch (err) {
      setError(errorText(err, 'The workbook could not be previewed.'));
    } finally {
      setLoading(false);
    }
  };

  const commit = async () => {
    if (!file || !customerId || !preview || stale || selected.length === 0 || loading) return;
    const hashes: Record<string, string> = {};
    for (const sheet of preview.sheets) {
      if (selected.includes(sheet.sheet_name) && sheet.plan_hash) hashes[sheet.sheet_name] = sheet.plan_hash;
    }
    setLoading(true);
    setError('');
    setRefusal(null);
    try {
      const committed = await api.commitPartChangeLogImport({
        file,
        customer_id: customerId,
        initials_map: initialsMap,
        sheet_names: selected,
        expected_source_hash: preview.source_hash,
        expected_plan_hashes: hashes,
      });
      setResult(committed);
      setStep('done');
      const entries = committed.written?.entries ?? 0;
      showToast('success', `Change log imported: ${plural(entries, 'entry', 'entries')} written.`);
      onCommitted(committed);
    } catch (err) {
      const refused = refusalFrom(err);
      if (refused) setRefusal(refused);
      else setError(errorText(err, 'The import could not be committed.'));
    } finally {
      setLoading(false);
    }
  };

  const toggleSheet = (name: string, checked: boolean) =>
    setSelected(current => (checked ? [...current, name] : current.filter(item => item !== name)));

  const setInitial = (raw: string, value: string) =>
    setInitialsMap(current => {
      const next = { ...current };
      if (value) next[raw] = Number(value);
      else delete next[raw];
      return next;
    });

  const issueList = (items: ChangeLogImportIssue[] | undefined, tone: string) =>
    (items ?? []).length > 0 && (
      <ul className={`space-y-0.5 text-xs ${tone}`}>
        {(items ?? []).map((item, index) => (
          <li key={`${where(item)}-${index}`}>
            {where(item) && <span className="text-slate-500">{where(item)}: </span>}
            {item.message}
          </li>
        ))}
      </ul>
    );

  const person = (name: string | null | undefined, raw: string | null | undefined) => {
    if (name) return raw ? `${name} (${raw})` : name;
    if (raw) return `${raw} (legacy)`;
    return '—';
  };

  const entryDetails = (entry: ChangeLogImportEntry) => (
    <>
      <p className="[overflow-wrap:anywhere]">{entry.description || '—'}</p>
      {entry.verified_on && (
        <p className="text-slate-400">
          Verified {formatChangeDate(entry.verified_on)}
          {entry.verified_by_initials ? ` by ${entry.verified_by_initials}` : ''}
        </p>
      )}
      {entry.response_text && (
        <p className="text-slate-400 [overflow-wrap:anywhere]">
          Response{entry.response_on ? ` ${formatChangeDate(entry.response_on)}` : ''}
          {entry.response_by_initials ? ` by ${entry.response_by_initials}` : ''}: {entry.response_text}
        </p>
      )}
    </>
  );

  const sheetPanel = (sheet: ChangeLogImportSheet) => {
    const counts = sheet.counts ?? {};
    const selectable = isSelectable(sheet);
    const checkboxId = `cl-import-sheet-${sheet.sheet_name.replace(/[^A-Za-z0-9_-]/g, '_')}`;
    const flags = sheet.flags ?? [];
    const lines = sheet.lines ?? [];
    const entries = sheet.entries ?? [];
    const reminders = sheet.skipped_reminders ?? [];
    const errors = sheet.errors ?? [];
    const newEntries = counts.entries_new ?? entries.filter(entry => entry.outcome === 'new').length;
    const unitNumber = sheet.unit_part_number ?? sheet.drawing_number;
    return (
      <section
        key={sheet.sheet_name}
        aria-label={`Sheet ${sheet.sheet_name}`}
        className={`border ${sheet.status === 'ok' ? 'border-slate-700' : 'border-red-500/40'} bg-fd-panel`}
      >
        <header className="flex flex-wrap items-center gap-3 border-b border-slate-700 px-3 py-2">
          <label htmlFor={checkboxId} className="flex items-center gap-2 text-sm font-medium text-white">
            <input
              id={checkboxId}
              type="checkbox"
              checked={selected.includes(sheet.sheet_name)}
              disabled={!selectable || loading}
              onChange={e => toggleSheet(sheet.sheet_name, e.target.checked)}
            />
            Commit sheet “{sheet.sheet_name}”
          </label>
          {unitNumber && (
            <span className="text-xs text-slate-400">
              Unit <span className="font-mono text-slate-200">{unitNumber}</span>
              {sheet.revision ? ` Rev ${sheet.revision}` : ''}
              {sheet.status === 'ok' && (
                <>
                  {' · '}
                  {sheet.unit_part_exists ? (
                    <span>existing part</span>
                  ) : (
                    <span className="text-blue-300">new part</span>
                  )}
                  {sheet.bom_status ? ` · BOM ${sheet.bom_status}` : ''}
                </>
              )}
            </span>
          )}
          {sheet.status !== 'ok' && <span className={`${CHIP_BASE} bg-red-500/20 text-red-300`}>Cannot import</span>}
          <span className="ml-auto text-xs tabular-nums text-slate-400">
            {plural(counts.lines_to_add ?? 0, 'line', 'lines')} to add ·{' '}
            {plural(newEntries, 'new entry', 'new entries')} · {counts.entries_already_imported ?? 0} already imported ·{' '}
            {counts.entries_already_recorded ?? 0} already recorded ·{' '}
            {plural(reminders.length, 'reminder', 'reminders')} skipped · {plural(flags.length, 'flag', 'flags')}
          </span>
        </header>
        <div className="space-y-2 px-3 py-2">
          {issueList(errors, 'text-red-300')}
          {issueList(sheet.warnings, 'text-amber-300')}
          {flags.length > 0 && (
            <details open>
              <summary className="cursor-pointer text-xs uppercase tracking-wide text-slate-400">
                Flags to review ({flags.length})
              </summary>
              <ul className="mt-1 space-y-0.5 text-xs">
                {flags.map((flag, index) => (
                  <li key={`${flag.kind}-${where(flag)}-${index}`} data-flag-kind={flag.kind}>
                    <span className={`${CHIP_BASE} mr-1 bg-amber-500/15 text-amber-300`}>
                      {FLAG_LABELS[flag.kind] ?? flag.kind}
                    </span>
                    <span className="text-slate-200 [overflow-wrap:anywhere]">{flag.message}</span>
                  </li>
                ))}
              </ul>
            </details>
          )}
          {reminders.length > 0 && (
            <details>
              <summary className="cursor-pointer text-xs uppercase tracking-wide text-slate-400">
                Skipped reminders ({reminders.length})
              </summary>
              <ul className="mt-1 space-y-0.5 text-xs text-slate-300">
                {reminders.map(reminder => (
                  <li key={`${reminder.row}-${reminder.column}`}>
                    <span className="text-slate-500">
                      {reminder.column}
                      {reminder.row}
                      {reminder.find_number ? ` · item ${reminder.find_number}` : ''}:{' '}
                    </span>
                    <span className="[overflow-wrap:anywhere]">{reminder.text}</span>
                  </li>
                ))}
              </ul>
            </details>
          )}
          {lines.length > 0 && (
            <details open={sheet.status === 'ok' && (counts.lines_to_add ?? 0) > 0}>
              <summary className="cursor-pointer text-xs uppercase tracking-wide text-slate-400">
                BOM lines ({lines.length})
              </summary>
              <div className="mt-1 max-h-64 overflow-auto border border-slate-700">
                <table className="min-w-full text-xs">
                  <thead className="sticky top-0 bg-slate-800 text-left uppercase text-slate-400">
                    <tr>
                      <th className="px-2 py-1">Item</th>
                      <th className="px-2 py-1">Part #</th>
                      <th className="px-2 py-1">Name</th>
                      <th className="px-2 py-1">Qty</th>
                      <th className="px-2 py-1">Splice</th>
                      <th className="px-2 py-1">Sourcing</th>
                      <th className="px-2 py-1">Outcome</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-700">
                    {lines.map(line => {
                      const outcome = LINE_OUTCOME[line.outcome] ?? { label: line.outcome, className: NEUTRAL_CHIP };
                      return (
                        <tr key={line.find_number}>
                          <td className="px-2 py-1 tabular-nums">{line.find_number}</td>
                          <td className="px-2 py-1 font-mono">{line.part_number ?? '—'}</td>
                          <td className="px-2 py-1">{line.name ?? '—'}</td>
                          <td className="px-2 py-1 tabular-nums">{line.quantity ?? '—'}</td>
                          <td className="px-2 py-1">{line.splice_group || '—'}</td>
                          <td className="px-2 py-1">{line.sourcing || line.line_type || '—'}</td>
                          <td className="px-2 py-1">
                            <span className={`${CHIP_BASE} ${outcome.className}`}>{outcome.label}</span>
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            </details>
          )}
          {entries.length > 0 && (
            <details open={newEntries > 0}>
              <summary className="cursor-pointer text-xs uppercase tracking-wide text-slate-400">
                Change-log entries ({entries.length})
              </summary>
              <div className="mt-1 max-h-72 overflow-auto border border-slate-700">
                <table className="min-w-full text-xs">
                  <thead className="sticky top-0 bg-slate-800 text-left uppercase text-slate-400">
                    <tr>
                      <th className="px-2 py-1">Row</th>
                      <th className="px-2 py-1">Item</th>
                      <th className="px-2 py-1">Kind</th>
                      <th className="px-2 py-1">Status</th>
                      <th className="px-2 py-1">Date</th>
                      <th className="px-2 py-1">By</th>
                      <th className="px-2 py-1">Text</th>
                      <th className="px-2 py-1">Outcome</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-700">
                    {entries.map(entry => {
                      const outcome = ENTRY_OUTCOME[entry.outcome] ?? { label: entry.outcome, className: NEUTRAL_CHIP };
                      return (
                        <tr key={entry.import_source_ref}>
                          <td className="px-2 py-1 tabular-nums text-slate-400">{entry.row}</td>
                          <td className="px-2 py-1 tabular-nums">{entry.find_number ?? 'Unit'}</td>
                          <td className="px-2 py-1">{GROUP_LABELS[entry.group] ?? entry.group}</td>
                          <td className="px-2 py-1">
                            {entry.status ? (PART_CHANGE_STATUS_LABELS[entry.status] ?? entry.status) : '—'}
                          </td>
                          <td className="px-2 py-1 tabular-nums">{formatChangeDate(entry.occurred_on)}</td>
                          <td className="px-2 py-1">{person(entry.author_name, entry.author_initials)}</td>
                          <td className="px-2 py-1">{entryDetails(entry)}</td>
                          <td className="px-2 py-1">
                            <span className={`${CHIP_BASE} ${outcome.className}`}>{outcome.label}</span>
                            {entry.existing_entry_label && (
                              <p className="mt-0.5 text-slate-500">{entry.existing_entry_label}</p>
                            )}
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            </details>
          )}
        </div>
      </section>
    );
  };

  const written = result?.written ?? {};

  return (
    <Modal
      open={open}
      onClose={loading ? () => undefined : onClose}
      size={step === 'upload' ? 'lg' : '7xl'}
      closeOnBackdrop={false}
      ariaLabel="Import change log workbook"
    >
      <div className="space-y-4">
        <div>
          <h2 className="text-lg font-semibold text-white">
            {step === 'upload'
              ? 'Import change log workbook'
              : step === 'preview'
                ? 'Review the change log import'
                : 'Change log imported'}
          </h2>
          {step === 'preview' && (
            <p className="text-sm text-slate-400">
              Dry run — nothing has been saved. Review each sheet and its flags, map initials, then choose the sheets to
              commit.
            </p>
          )}
        </div>

        {error && (
          <p role="alert" className="border border-red-500/40 bg-red-500/10 px-3 py-2 text-sm text-red-200">
            {error}
          </p>
        )}
        {refusal && (
          <div role="alert" className="border border-red-500/40 bg-red-500/10 px-3 py-2 text-sm text-red-200">
            <p className="font-medium">{refusal.message}</p>
            {refusal.errors.length > 0 && (
              <ul className="mt-1 list-disc pl-5">
                {refusal.errors.map((item, index) => (
                  <li key={`${item.sheet}-${where(item)}-${index}`}>
                    {item.sheet ? `${item.sheet}: ` : ''}
                    {where(item) ? `${where(item)}: ` : ''}
                    {item.message}
                  </li>
                ))}
              </ul>
            )}
          </div>
        )}

        {step === 'upload' && (
          <form id="cl-import-form" onSubmit={runPreview} className="space-y-3">
            <p className="text-sm text-slate-300">
              Upload the unit change log workbook as it is. Each visible sheet is one unit drawing; the preview lists
              every sheet and writes nothing.
            </p>
            <ul className="list-disc space-y-1 pl-5 text-sm text-slate-400">
              <li>
                A missing unit part or BOM line is created (the BOM stays a draft); an existing part is never bumped.
              </li>
              <li>Rows already imported, or already typed into the app, are skipped. Nothing is ever updated.</li>
              <li>Cell comments and reminder notes are listed for review, not imported.</li>
            </ul>
            <FormField label="Workbook (.xlsx)" required>
              {field => (
                <input
                  {...field}
                  type="file"
                  className="input"
                  accept=".xlsx,application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
                  onChange={e => setFile(e.target.files?.[0] ?? null)}
                  required
                />
              )}
            </FormField>
            <FormField label="Customer" required help="Links every unit part and new component to this customer.">
              {field => (
                <ComboBox
                  id={field.id}
                  ariaDescribedBy={field['aria-describedby']}
                  options={customerOptions}
                  value={customerId ? String(customerId) : ''}
                  onChange={value => setCustomerId(value ? Number(value) : null)}
                  placeholder={customers === null ? 'Loading customers…' : 'Search customers'}
                  noResultsLabel="No matching customers"
                  className="input"
                />
              )}
            </FormField>
          </form>
        )}

        {step === 'preview' && preview && (
          <>
            <p className="text-xs text-slate-400">
              {preview.filename ? `${preview.filename} · ` : ''}
              {plural(preview.sheets.length, 'sheet', 'sheets')}
              {(preview.skipped_sheets ?? []).length > 0 &&
                ` · hidden, not read: ${(preview.skipped_sheets ?? []).join(', ')}`}
            </p>

            <section aria-labelledby="cl-import-initials" className="border border-slate-700 bg-fd-panel">
              <h3
                id="cl-import-initials"
                className="border-b border-slate-700 px-3 py-2 text-xs uppercase tracking-wide text-slate-400"
              >
                Initials ({initials.length})
              </h3>
              {initials.length === 0 ? (
                <p className="px-3 py-2 text-sm text-slate-500">No initials in this workbook.</p>
              ) : (
                <table className="min-w-full text-sm">
                  <thead className="text-left text-xs uppercase text-slate-500">
                    <tr>
                      <th className="px-3 py-1">Initials</th>
                      <th className="px-3 py-1">Uses</th>
                      <th className="px-3 py-1">Recorded as</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-700">
                    {initials.map(item => (
                      <tr key={item.initials}>
                        <td className="px-3 py-1 font-mono text-white">{item.initials}</td>
                        <td className="px-3 py-1 tabular-nums text-slate-400">{item.count}</td>
                        <td className="w-80 px-3 py-1">
                          <ComboBox
                            ariaLabel={`Map initials ${item.initials}`}
                            options={userOptions}
                            value={initialsMap[item.initials] ? String(initialsMap[item.initials]) : ''}
                            onChange={value => setInitial(item.initials, value)}
                            emptyOptionLabel="Keep as legacy initials"
                            placeholder={users === null ? 'Loading users…' : 'Keep as legacy initials'}
                            noResultsLabel="No matching user"
                            disabled={loading}
                          />
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              )}
            </section>

            {stale && (
              <p role="status" className="border border-amber-500/40 bg-amber-500/10 px-3 py-2 text-sm text-amber-200">
                The initials map or customer changed since this preview. Preview again before committing.
              </p>
            )}

            <div className="max-h-[55vh] space-y-3 overflow-auto">{preview.sheets.map(sheetPanel)}</div>
          </>
        )}

        {step === 'done' && result && (
          <div className="space-y-2 text-sm">
            <p className="flex items-center gap-2 text-emerald-300">
              <CheckCircleIcon className="h-5 w-5" aria-hidden="true" />
              Imported {plural(selected.length, 'sheet', 'sheets')}: {selected.join(', ')}.
            </p>
            <p className="text-slate-300">
              {plural(written.entries ?? 0, 'entry', 'entries')}, {plural(written.parts ?? 0, 'part', 'parts')} and{' '}
              {plural(written.bom_lines ?? 0, 'BOM line', 'BOM lines')} written.
            </p>
            <p className="text-slate-400">
              Each new entry has its own audit row (with the sheet and row), plus one summary row for the import. A
              re-run of an imported sheet writes nothing.
            </p>
          </div>
        )}

        <div className="flex flex-wrap justify-end gap-2 border-t border-slate-700 pt-3">
          {step === 'upload' && (
            <>
              <Button variant="secondary" onClick={onClose}>
                Cancel
              </Button>
              <LoadingButton
                type="button"
                onClick={() => void runPreview()}
                loading={loading}
                loadingText="Analyzing…"
                disabled={!file || !customerId}
                className="inline-flex items-center"
              >
                <DocumentMagnifyingGlassIcon className="mr-1 h-4 w-4" aria-hidden="true" />
                Preview (dry run)
              </LoadingButton>
            </>
          )}
          {step === 'preview' && (
            <>
              <Button
                variant="secondary"
                disabled={loading}
                onClick={() => {
                  setStep('upload');
                  setPreview(null);
                  setPreviewKey('');
                  setSelected([]);
                  setRefusal(null);
                }}
              >
                Back
              </Button>
              <LoadingButton
                variant={stale ? 'primary' : 'secondary'}
                onClick={() => void runPreview()}
                loading={loading && stale}
                loadingText="Analyzing…"
                disabled={loading}
              >
                Preview again
              </LoadingButton>
              <LoadingButton
                onClick={() => void commit()}
                loading={loading && !stale}
                loadingText="Importing…"
                disabled={stale || selected.length === 0}
                className="inline-flex items-center"
              >
                <ArrowUpTrayIcon className="mr-1 h-4 w-4" aria-hidden="true" />
                Commit {plural(selected.length, 'sheet', 'sheets')}
              </LoadingButton>
            </>
          )}
          {step === 'done' && <Button onClick={onClose}>Done</Button>}
        </div>
      </div>
    </Modal>
  );
}

export default ChangeLogImportDialog;
