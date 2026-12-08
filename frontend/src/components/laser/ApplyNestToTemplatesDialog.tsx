/**
 * "This nest is also in these templates — update them too?"
 *
 * Offered after a work-order nest replacement whose response lists
 * `matching_templates`. Every template starts UNCHECKED: a template is the plan the
 * shop re-runs, and changing it is a decision of its own, never a side effect. Each
 * checked template is updated with `POST /work-order-templates/{id}/nests/{key}/replace`
 * and `apply_revision_id` = the replacement just recorded — no file and no reason: the
 * server takes the new PDF, the changed values, and the reason and notes from that
 * revision.
 *
 * Each template is its own request, so a batch can come back PARTIAL. Nothing is
 * painted before the server answers; afterwards the dialog lists every template's
 * outcome (the server's refusal verbatim) and the toast says success, `warning` for a
 * partial success or for an update the server qualified (`warnings`, e.g. a material tie
 * on the template left as it was), or error when none went through.
 */

import React, { useEffect, useId, useState } from 'react';
import api from '../../services/api';
import { Button, LoadingButton, Modal, useToast } from '../ui';
import { serverErrorDetail } from '../workorders/copyPlanSkips';
import type { LaserNestRevision, MatchingTemplateNest } from '../../types';

export interface ApplyNestToTemplatesDialogProps {
  /** The work-order replacement just recorded; `null` while closed. */
  revision: LaserNestRevision | null;
  templates: MatchingTemplateNest[];
  onClose: () => void;
  /** Called once after any template was updated (the caller may re-read). */
  onApplied?: () => void;
}

export interface TemplateApplyOutcome {
  template: MatchingTemplateNest;
  ok: boolean;
  /** The new revision label on success; the server's refusal otherwise. */
  message: string;
  /** The server's warnings on a success (e.g. the template's material tie needs review). */
  warnings: string[];
}

const templateKey = (template: MatchingTemplateNest) => `${template.template_id}:${template.nest_key}`;

/** The summary toast for a batch: success / warning (partial, or a success the server qualified) / error (none). */
export function applyOutcomeToast(outcomes: TemplateApplyOutcome[]): {
  type: 'success' | 'warning' | 'error';
  message: string;
} {
  const updated = outcomes.filter(outcome => outcome.ok);
  const failed = outcomes.filter(outcome => !outcome.ok);
  const names = (list: TemplateApplyOutcome[]) => list.map(outcome => `“${outcome.template.template_name}”`).join(', ');
  const qualified = updated
    .filter(outcome => outcome.warnings.length > 0)
    .map(outcome => `“${outcome.template.template_name}”: ${outcome.warnings.join(' ')}`)
    .join(' ');
  const review = qualified ? ` Needs review — ${qualified}` : '';
  if (failed.length === 0) {
    return {
      type: qualified ? 'warning' : 'success',
      message: `Updated ${updated.length} template${updated.length === 1 ? '' : 's'}: ${names(updated)}.${review}`,
    };
  }
  const failures = failed.map(outcome => `“${outcome.template.template_name}”: ${outcome.message}`).join(' ');
  if (updated.length === 0) {
    return { type: 'error', message: `No template was updated. ${failures}` };
  }
  return {
    type: 'warning',
    message: `Updated ${updated.length} of ${outcomes.length} templates (${names(updated)}). Not updated — ${failures}${review}`,
  };
}

export default function ApplyNestToTemplatesDialog({
  revision,
  templates,
  onClose,
  onApplied,
}: ApplyNestToTemplatesDialogProps) {
  const { showToast } = useToast();
  const titleId = useId();
  const idBase = useId();
  const [checked, setChecked] = useState<Set<string>>(new Set());
  const [pending, setPending] = useState(false);
  const [outcomes, setOutcomes] = useState<TemplateApplyOutcome[] | null>(null);

  const revisionId = revision?.id ?? null;
  useEffect(() => {
    setChecked(new Set());
    setPending(false);
    setOutcomes(null);
  }, [revisionId]);

  const close = () => {
    if (pending) return;
    onClose();
  };

  const toggle = (key: string, value: boolean) => {
    setChecked(previous => {
      const next = new Set(previous);
      if (value) next.add(key);
      else next.delete(key);
      return next;
    });
  };

  const apply = async () => {
    if (!revision || pending || checked.size === 0) return;
    setPending(true);
    const results: TemplateApplyOutcome[] = [];
    // One at a time: each is a required-audit write against the same nest revision,
    // and the outcomes are reported per template in the order they are listed.
    for (const template of templates.filter(item => checked.has(templateKey(item)))) {
      try {
        const result = await api.replaceWorkOrderTemplateNest(template.template_id, template.nest_key, {
          apply_revision_id: revision.id,
        });
        results.push({
          template,
          ok: true,
          message: `Updated to Rev ${result.revision.revision_label}.`,
          warnings: result.warnings ?? [],
        });
      } catch (err) {
        results.push({
          template,
          ok: false,
          message: serverErrorDetail(err, 'Failed to update this template.'),
          warnings: [],
        });
      }
    }
    setOutcomes(results);
    setPending(false);
    const toast = applyOutcomeToast(results);
    showToast(toast.type, toast.message);
    if (results.some(outcome => outcome.ok)) onApplied?.();
  };

  return (
    <Modal
      open={revision !== null}
      onClose={close}
      size="lg"
      padded={false}
      scroll={false}
      closeOnBackdrop={!pending}
      closeOnEscape={!pending}
      ariaLabelledBy={titleId}
    >
      {revision && (
        <>
          <div className="modal-header">
            <div>
              <h3 id={titleId} className="text-lg font-semibold">
                Update templates too?
              </h3>
              <p className="mt-0.5 text-sm text-fd-mute">
                Nest {revision.nest_label} is also in {templates.length === 1 ? 'this template' : 'these templates'}.
                Check any that should take the same change (Rev {revision.revision_label}, its PDF and values). Work
                orders already made from a template are not changed.
              </p>
            </div>
          </div>

          <div className="modal-body max-h-[60vh] space-y-2 overflow-y-auto">
            {outcomes === null ? (
              <fieldset>
                <legend className="sr-only">Templates holding this nest</legend>
                <ul className="space-y-1.5">
                  {templates.map(template => {
                    const key = templateKey(template);
                    const inputId = `${idBase}-${key}`;
                    return (
                      <li key={key} className="flex items-start gap-2 rounded-sm border border-fd-line px-3 py-2">
                        <input
                          id={inputId}
                          type="checkbox"
                          checked={checked.has(key)}
                          disabled={pending}
                          onChange={event => toggle(key, event.target.checked)}
                          className="mt-0.5 h-4 w-4 shrink-0"
                        />
                        <label htmlFor={inputId} className="min-w-0 text-sm text-fd-body">
                          <span className="font-semibold text-fd-ink">{template.template_name}</span>
                          <span className="block text-xs text-fd-mute">Nest {template.nest_label}</span>
                        </label>
                      </li>
                    );
                  })}
                </ul>
              </fieldset>
            ) : (
              <ul className="space-y-1.5" aria-label="Template update results">
                {outcomes.map(outcome => (
                  <li
                    key={templateKey(outcome.template)}
                    data-testid={`apply-template-outcome-${outcome.template.template_id}`}
                    className={`rounded-sm border px-3 py-2 text-sm ${
                      outcome.ok ? 'border-fd-green/40 bg-fd-green/10' : 'border-red-500/60 bg-red-500/10'
                    }`}
                  >
                    <span className="font-semibold text-fd-ink">{outcome.template.template_name}</span>
                    <span className={`block text-xs ${outcome.ok ? 'text-fd-green' : 'text-red-300'}`}>
                      {outcome.ok ? outcome.message : `Not updated: ${outcome.message}`}
                    </span>
                    {outcome.warnings.map(warning => (
                      <span key={warning} className="mt-1 block text-xs text-fd-amber">
                        {warning}
                      </span>
                    ))}
                  </li>
                ))}
              </ul>
            )}
          </div>

          <div className="modal-footer">
            {outcomes === null ? (
              <>
                <Button variant="secondary" onClick={close} disabled={pending}>
                  Skip
                </Button>
                <LoadingButton loading={pending} loadingText="Updating…" onClick={apply} disabled={checked.size === 0}>
                  Update {checked.size > 0 ? checked.size : ''} template{checked.size === 1 ? '' : 's'}
                </LoadingButton>
              </>
            ) : (
              <Button onClick={close}>Done</Button>
            )}
          </div>
        </>
      )}
    </Modal>
  );
}
