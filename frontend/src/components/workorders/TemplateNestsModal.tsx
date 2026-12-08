/**
 * The laser nests a work order template's stored plan carries (migration 138), each
 * with its revision, PDF and change history, and a Replace action per nest.
 *
 * A template keeps its own captured copy of a plan, so replacing a nest here changes
 * what the template produces from now on and nothing else: work orders already made
 * from it keep the nest they were built with. The replace is the shared
 * `ReplaceNestDialog` in template mode, guarded by the `plan_captured_at` this list
 * read (409 when the template changed since — the dialog offers a reload).
 *
 * Reads and writes are Admin/Manager/Supervisor, like the rest of the templates tab.
 * Mount only while open.
 */

import React, { useCallback, useEffect, useId, useState } from 'react';
import { DocumentTextIcon, XMarkIcon } from '@heroicons/react/24/outline';
import api from '../../services/api';
import { Button, EmptyState, ErrorState, Modal } from '../ui';
import { serverErrorDetail } from './copyPlanSkips';
import NestRevisionChip from '../laser/NestRevisionChip';
import NestRevisionHistory from '../laser/NestRevisionHistory';
import ReplaceNestDialog, { replaceNestLabel, type ReplaceNestTarget } from '../laser/ReplaceNestDialog';
import { laserNestSpecLine } from './LaserNestSummary';
import { formatCentralDateTime } from '../../utils/centralTime';
import { isRevisedNest } from '../../utils/nestRevision';
import type { TemplateNest, TemplateNestList, WorkOrderTemplate } from '../../types';

export interface TemplateNestsModalProps {
  template: WorkOrderTemplate;
  onClose: () => void;
  /** After a nest was replaced: the template's plan changed, so the catalog row is stale. */
  onChanged?: () => void;
}

function nestLabel(nest: TemplateNest): string {
  return replaceNestLabel({ cnc_number: nest.cnc_number, nest_name: nest.nest_name ?? `Nest ${nest.nest_key}` });
}

function replaceTarget(list: TemplateNestList, nest: TemplateNest): ReplaceNestTarget {
  return {
    kind: 'template',
    templateId: list.template_id,
    templateName: list.template_name,
    nestKey: nest.nest_key,
    planCapturedAt: list.plan_captured_at,
    planStored: list.plan_stored,
    nest: {
      cnc_number: nest.cnc_number,
      nest_name: nest.nest_name ?? '',
      planned_runs: nest.planned_runs ?? 1,
      material: nest.material,
      thickness: nest.thickness,
      sheet_size: nest.sheet_size,
      revision: nest.revision,
      has_document: nest.has_document,
      document_file_name: nest.document_file_name,
    },
  };
}

export default function TemplateNestsModal({ template, onClose, onChanged }: TemplateNestsModalProps) {
  const titleId = useId();
  const [list, setList] = useState<TemplateNestList | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [replaceKey, setReplaceKey] = useState<number | null>(null);
  const [historyKey, setHistoryKey] = useState<number | null>(null);

  const load = useCallback(async () => {
    setError(null);
    try {
      const result = await api.getWorkOrderTemplateNests(template.id);
      setList(result);
    } catch (err) {
      setError(serverErrorDetail(err, 'Could not load this template’s nests.'));
    }
  }, [template.id]);

  useEffect(() => {
    void load();
  }, [load]);

  const replacing = list?.nests.find(nest => nest.nest_key === replaceKey) ?? null;
  const historyNest = list?.nests.find(nest => nest.nest_key === historyKey) ?? null;

  return (
    <>
      <Modal open onClose={onClose} size="4xl" padded={false} scroll={false} ariaLabelledBy={titleId}>
        <div className="flex items-start justify-between gap-3 border-b border-fd-line px-4 py-3 sm:px-6">
          <div className="min-w-0">
            <h2 id={titleId} className="break-words text-lg font-semibold text-fd-ink">
              Nests — {template.name}
            </h2>
            <p className="text-sm text-fd-mute">
              The laser nests this template’s stored plan holds. Replacing one changes what the template builds from now
              on; work orders already made from it are not changed.
              {list?.plan_captured_at ? ` Plan last changed ${formatCentralDateTime(list.plan_captured_at)}.` : ''}
            </p>
          </div>
          <Button variant="secondary" size="sm" onClick={onClose} aria-label="Close template nests">
            <XMarkIcon className="h-5 w-5" aria-hidden="true" />
          </Button>
        </div>

        <div className="max-h-[70vh] overflow-y-auto p-4 sm:px-6">
          {error ? (
            <ErrorState title="Could not load the nests" message={error} onRetry={load} />
          ) : list === null ? (
            <div role="status" className="py-8 text-center text-sm text-fd-mute">
              Loading nests…
            </div>
          ) : list.nests.length === 0 ? (
            <EmptyState
              icon={DocumentTextIcon}
              title="No laser nests in this template"
              description="This template’s stored plan carries no laser nests."
            />
          ) : (
            <ul className="space-y-2" aria-label="Template nests">
              {list.nests.map(nest => {
                const label = nestLabel(nest);
                const spec = laserNestSpecLine(nest);
                return (
                  <li
                    key={nest.nest_key}
                    data-testid={`template-nest-${nest.nest_key}`}
                    className="flex flex-col gap-2 rounded-sm border border-fd-line bg-fd-sunken p-3 sm:flex-row sm:items-start sm:justify-between"
                  >
                    <div className="min-w-0">
                      <div className="flex flex-wrap items-center gap-2">
                        <span className="font-mono text-base font-bold text-fd-ink">{label}</span>
                        <NestRevisionChip
                          revision={nest.revision}
                          nestLabel={label}
                          onClick={() => setHistoryKey(nest.nest_key)}
                        />
                        {nest.cnc_number && nest.nest_name && nest.nest_name !== nest.cnc_number && (
                          <span className="text-sm text-fd-mute">{nest.nest_name}</span>
                        )}
                      </div>
                      <div className="mt-1 flex flex-wrap gap-x-4 gap-y-1 text-xs text-fd-mute">
                        <span>
                          Runs:{' '}
                          <span className="font-semibold tabular-nums text-fd-body">{nest.planned_runs ?? '—'}</span>
                        </span>
                        {spec && <span>{spec}</span>}
                        <span>
                          PDF:{' '}
                          <span className="break-all text-fd-body">
                            {nest.document_file_name || (nest.has_document ? 'not available' : 'none')}
                          </span>
                        </span>
                      </div>
                    </div>
                    <div className="flex shrink-0 flex-wrap items-center gap-1.5">
                      {(nest.revisions.length > 0 || isRevisedNest(nest.revision)) && (
                        <Button
                          variant="secondary"
                          size="sm"
                          onClick={() => setHistoryKey(nest.nest_key)}
                          aria-haspopup="dialog"
                          aria-label={`Change history for ${label}`}
                        >
                          History
                        </Button>
                      )}
                      <Button
                        size="sm"
                        onClick={() => setReplaceKey(nest.nest_key)}
                        aria-haspopup="dialog"
                        aria-label={`Replace ${label}`}
                      >
                        Replace
                      </Button>
                    </div>
                  </li>
                );
              })}
            </ul>
          )}
        </div>
      </Modal>

      <ReplaceNestDialog
        target={list && replacing ? replaceTarget(list, replacing) : null}
        onClose={() => setReplaceKey(null)}
        onReplaced={() => {
          setReplaceKey(null);
          void load();
          onChanged?.();
        }}
        onReloadRequested={load}
      />

      {historyNest && (
        <NestRevisionHistory
          title={nestLabel(historyNest)}
          revisions={historyNest.revisions}
          currentRevision={historyNest.revision}
          onClose={() => setHistoryKey(null)}
        />
      )}
    </>
  );
}
