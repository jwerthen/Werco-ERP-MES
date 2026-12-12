/**
 * Link a part as the same physical item as this one (Unit Change Log PR 10a).
 *
 * "Same" means the identical physical item on a different unit, ASSERTED BY A PERSON with a
 * required reason (owner decision Q1, 2026-12-11). The candidates list shows which hints match —
 * same customer, name, find #, splice group or customer P/N — as hints only: rows come back ordered
 * by part number, nothing is pre-selected, and the person picks. A part search covers anything the
 * hints miss.
 *
 * Server-gated, so non-optimistic: the dialog stays open on a refusal and shows the server's text
 * verbatim (409 for a different customer, a shared assembly, two different groups, a stale
 * version), and the caller is handed the SERVER's group on success.
 */

import React, { useEffect, useMemo, useState } from 'react';
import { ExclamationTriangleIcon } from '@heroicons/react/24/outline';
import api from '../../../services/api';
import { Button, FormField, LoadingButton, Modal } from '../../ui';
import useUnsavedChanges from '../../../hooks/useUnsavedChanges';
import { toDisplayString } from '../../../utils/apiError';
import type { Part } from '../../../types';
import {
  PART_SAME_AS_SIGNAL_LABELS,
  type PartSameAsCandidate,
  type PartSameAsCandidateList,
  type PartSameAsGroup,
  type PartSameAsRead,
} from '../../../types/partSameAs';

export const CANDIDATE_LIMIT = 25;
const SEARCH_LIMIT = 20;

interface LinkSameAsDialogProps {
  open: boolean;
  part: Pick<Part, 'id' | 'part_number'>;
  /** This part's current group, if any: its version is sent back as the CAS. */
  group: PartSameAsGroup | null;
  onClose: () => void;
  /** Receives the SERVER's group read for this part. */
  onLinked: (read: PartSameAsRead) => void;
}

interface Choice {
  part_id: number;
  part_number: string;
  /** Known for a candidate row (null = ungrouped); a searched part's is read at submit (undefined). */
  group_version?: number | null;
}

const errorDetail = (err: unknown): string =>
  toDisplayString((err as { response?: { data?: { detail?: unknown } } })?.response?.data?.detail);

function CandidateHints({ candidate }: { candidate: PartSameAsCandidate }) {
  const signals = candidate.signals ?? [];
  const finds = candidate.matching_find_numbers ?? [];
  return (
    <span className="mt-0.5 flex flex-wrap gap-1">
      {signals.map(signal => (
        <span
          key={signal}
          className="rounded-sm border border-fd-line px-1 text-[10px] uppercase tracking-wide text-slate-300"
        >
          {PART_SAME_AS_SIGNAL_LABELS[signal] ?? signal}
          {signal === 'find_number' && finds.length > 0 ? ` ${finds.join(', ')}` : ''}
        </span>
      ))}
      {candidate.same_as_group_id != null && (
        <span className="rounded-sm border border-amber-500/50 px-1 text-[10px] uppercase tracking-wide text-amber-300">
          Already in group #{candidate.same_as_group_id}
        </span>
      )}
    </span>
  );
}

export function LinkSameAsDialog({ open, part, group, onClose, onLinked }: LinkSameAsDialogProps) {
  const [candidates, setCandidates] = useState<PartSameAsCandidateList | null>(null);
  const [candidatesError, setCandidatesError] = useState('');
  const [loadingCandidates, setLoadingCandidates] = useState(false);
  const [search, setSearch] = useState('');
  const [searching, setSearching] = useState(false);
  const [searchResults, setSearchResults] = useState<Part[] | null>(null);
  const [choice, setChoice] = useState<Choice | null>(null);
  const [reason, setReason] = useState('');
  const [saving, setSaving] = useState(false);
  const [serverError, setServerError] = useState('');

  useEffect(() => {
    if (!open) {
      setCandidates(null);
      setCandidatesError('');
      setSearch('');
      setSearchResults(null);
      setChoice(null);
      setReason('');
      setServerError('');
      return;
    }
    let cancelled = false;
    setLoadingCandidates(true);
    api
      .getPartSameAsCandidates(part.id, { limit: CANDIDATE_LIMIT })
      .then(list => {
        if (!cancelled) setCandidates(list);
      })
      .catch(err => {
        if (!cancelled) setCandidatesError(errorDetail(err) || 'The candidate list could not be loaded.');
      })
      .finally(() => {
        if (!cancelled) setLoadingCandidates(false);
      });
    return () => {
      cancelled = true;
    };
  }, [open, part.id]);

  const isDirty = open && !saving && (reason.trim().length > 0 || choice !== null);
  const { confirmDiscard } = useUnsavedChanges(isDirty, 'Discard this link without saving?');

  const requestClose = () => {
    if (saving) return;
    if (!confirmDiscard()) return;
    onClose();
  };

  const memberIds = useMemo(() => new Set((group?.members ?? []).map(member => member.part_id)), [group]);

  const runSearch = async () => {
    const term = search.trim();
    if (!term || searching) return;
    setSearching(true);
    try {
      const parts = await api.getParts({
        search: term,
        part_type: 'manufactured',
        active_only: true,
        limit: SEARCH_LIMIT,
      });
      setSearchResults((Array.isArray(parts) ? parts : []).filter(row => row.id !== part.id && !memberIds.has(row.id)));
    } catch (err) {
      setSearchResults([]);
      setServerError(errorDetail(err) || 'The part search failed.');
    } finally {
      setSearching(false);
    }
  };

  const canSubmit = choice !== null && reason.trim().length > 0 && !saving && !candidates?.blocked_reason;

  const handleSubmit = async (event: React.FormEvent) => {
    event.preventDefault();
    if (!choice || !canSubmit) return;
    setSaving(true);
    setServerError('');
    try {
      // Joining a group needs that group's version (the server refuses a join without one). A part
      // picked from the search carries none, so read its group first when this part is ungrouped.
      let expected = group?.version ?? choice.group_version ?? undefined;
      if (choice.group_version === undefined && !group) {
        const theirs = await api.getPartSameAs(choice.part_id);
        expected = theirs.group?.version ?? undefined;
      }
      const read = await api.linkPartSameAs(part.id, {
        other_part_id: choice.part_id,
        reason: reason.trim(),
        ...(expected != null ? { expected_group_version: expected } : {}),
      });
      onLinked(read);
    } catch (err) {
      // Kept open: the refusal names the condition, and the reason typed so far is not lost.
      setServerError(errorDetail(err) || 'The parts could not be linked.');
    } finally {
      setSaving(false);
    }
  };

  const radioName = `same-as-choice-${part.id}`;
  const candidateItems = candidates?.items ?? [];

  return (
    <Modal
      open={open}
      onClose={requestClose}
      closeOnBackdrop={!saving}
      closeOnEscape={!saving}
      size="3xl"
      ariaLabelledBy="same-as-link-title"
    >
      <form onSubmit={handleSubmit} className="space-y-4">
        <div>
          <h3 id="same-as-link-title" className="text-lg font-semibold text-white">
            Link a same-as part — {part.part_number}
          </h3>
          <p className="mt-1 text-sm text-slate-400">
            Link only a part that is the <strong>identical physical item</strong> on a different unit (same drawing
            geometry, cut from the same DXF, interchangeable on the bench). The hints below are matches, not proof — you
            decide.
          </p>
        </div>

        {candidates?.blocked_reason ? (
          <div
            role="alert"
            className="rounded-sm border border-amber-500/60 bg-amber-500/10 px-3 py-2 text-sm text-amber-200"
            data-testid="same-as-blocked"
          >
            {candidates.blocked_reason}
          </div>
        ) : (
          <fieldset className="space-y-1">
            <legend className="text-xs font-semibold uppercase tracking-wide text-slate-400">Candidates</legend>
            {loadingCandidates && <p className="text-xs text-slate-500">Loading candidates…</p>}
            {candidatesError && (
              <p role="alert" className="text-xs text-red-300">
                {candidatesError}
              </p>
            )}
            {!loadingCandidates && !candidatesError && candidateItems.length === 0 && (
              <p className="text-xs text-slate-500" data-testid="same-as-no-candidates">
                No part matches any hint. Search for the part below.
              </p>
            )}
            {candidateItems.length > 0 && (
              <ul className="max-h-64 divide-y divide-fd-line overflow-y-auto border border-fd-line">
                {candidateItems.map(candidate => {
                  const id = `${radioName}-c${candidate.part_id}`;
                  return (
                    <li key={candidate.part_id} className="flex items-start gap-2 px-2 py-1.5">
                      <input
                        id={id}
                        type="radio"
                        name={radioName}
                        className="mt-1"
                        checked={choice?.part_id === candidate.part_id}
                        onChange={() =>
                          setChoice({
                            part_id: candidate.part_id,
                            part_number: candidate.part_number,
                            group_version: candidate.same_as_group_version,
                          })
                        }
                        disabled={saving}
                      />
                      <label htmlFor={id} className="min-w-0 flex-1 text-sm">
                        <span className="font-mono font-semibold text-white">{candidate.part_number}</span>
                        {candidate.revision && (
                          <span className="ml-1.5 font-mono text-xs text-slate-400">Rev {candidate.revision}</span>
                        )}
                        <span className="ml-2 text-slate-300">{candidate.name}</span>
                        <span className="block text-xs text-slate-500">
                          {[
                            (candidate.units ?? []).length > 0
                              ? `On ${(candidate.units ?? []).map(unit => unit.part_number).join(', ')}`
                              : 'Not on any BOM',
                            candidate.customer_name,
                          ]
                            .filter(Boolean)
                            .join(' · ')}
                        </span>
                        <CandidateHints candidate={candidate} />
                      </label>
                    </li>
                  );
                })}
              </ul>
            )}
            {candidates?.truncated && (
              <p className="text-xs text-slate-500">
                Showing the first {candidateItems.length} of {candidates.total}. Search for a part not listed.
              </p>
            )}
          </fieldset>
        )}

        {!candidates?.blocked_reason && (
          <div className="space-y-1">
            <div className="flex items-end gap-2">
              <div className="flex-1">
                <FormField label="Search all manufactured parts">
                  {field => (
                    <input
                      {...field}
                      type="search"
                      className="input input-sm"
                      value={search}
                      onChange={event => setSearch(event.target.value)}
                      onKeyDown={event => {
                        if (event.key === 'Enter') {
                          event.preventDefault();
                          void runSearch();
                        }
                      }}
                      placeholder="Part number or name"
                      disabled={saving}
                    />
                  )}
                </FormField>
              </div>
              <LoadingButton
                type="button"
                size="sm"
                variant="secondary"
                loading={searching}
                loadingText="Searching…"
                onClick={() => void runSearch()}
                disabled={!search.trim() || saving}
              >
                Search
              </LoadingButton>
            </div>
            {searchResults !== null &&
              (searchResults.length === 0 ? (
                <p className="text-xs text-slate-500">No other manufactured part matches.</p>
              ) : (
                <ul className="max-h-40 divide-y divide-fd-line overflow-y-auto border border-fd-line">
                  {searchResults.map(row => {
                    const id = `${radioName}-s${row.id}`;
                    return (
                      <li key={row.id} className="flex items-center gap-2 px-2 py-1">
                        <input
                          id={id}
                          type="radio"
                          name={radioName}
                          checked={choice?.part_id === row.id}
                          onChange={() => setChoice({ part_id: row.id, part_number: row.part_number })}
                          disabled={saving}
                        />
                        <label htmlFor={id} className="text-sm">
                          <span className="font-mono font-semibold text-white">{row.part_number}</span>
                          <span className="ml-2 text-slate-300">{row.name}</span>
                        </label>
                      </li>
                    );
                  })}
                </ul>
              ))}
          </div>
        )}

        <FormField
          label="Reason"
          required
          help="Why they are the same item. Recorded on the audit trail with your name."
        >
          {field => (
            <textarea
              {...field}
              rows={2}
              className="input"
              value={reason}
              onChange={event => setReason(event.target.value)}
              maxLength={2000}
              placeholder="e.g. Same DXF, rev 2 drawing"
              disabled={saving}
              data-testid="same-as-link-reason"
              required
            />
          )}
        </FormField>

        {serverError && (
          <div
            role="alert"
            data-testid="same-as-link-error"
            className="flex items-start gap-2 rounded-sm border border-red-500/60 bg-red-500/10 px-4 py-3 text-sm font-semibold text-red-300"
          >
            <ExclamationTriangleIcon className="mt-0.5 h-4 w-4 flex-shrink-0" aria-hidden="true" />
            <span>{serverError}</span>
          </div>
        )}

        <div className="flex items-center justify-end gap-2 pt-1">
          {choice && (
            <span className="mr-auto text-xs text-slate-400">
              Link <span className="font-mono text-slate-200">{choice.part_number}</span> with{' '}
              <span className="font-mono text-slate-200">{part.part_number}</span>
            </span>
          )}
          <Button type="button" variant="secondary" onClick={requestClose} disabled={saving}>
            Cancel
          </Button>
          <LoadingButton
            type="submit"
            loading={saving}
            loadingText="Linking…"
            disabled={!canSubmit}
            data-testid="same-as-link-submit"
          >
            Link as same item
          </LoadingButton>
        </div>
      </form>
    </Modal>
  );
}

export default LinkSameAsDialog;
