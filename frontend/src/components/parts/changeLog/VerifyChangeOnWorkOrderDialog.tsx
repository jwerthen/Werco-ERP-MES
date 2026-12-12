/**
 * "Verify on this WO" / "Verify on this unit" (Unit Change Log PR 5b): opens the 4a verify dialog
 * for ONE flagged engineering change with the work order already chosen.
 *
 * The flag the floor and the work-order page carry is label + title only, so this reads the full
 * entry first (`GET /part-change-log/{id}`, for its `version`, scope and events), then hands it to
 * `ChangeActionDialog` — the one verify form, never a second copy. Where it may be offered (owner
 * decision Q2): the office work-order page and the single-operator `/kiosk`, never the crew station,
 * whose badge token cannot reach `/part-change-log` at all.
 *
 * NON-OPTIMISTIC. Everything here is decided again by the server: role, not-the-author, the work
 * order qualifying, the entry still `recorded` (or, PR 13, `needs_reconfirmation` on a job of its
 * old revision — a new-revision job or a second old-job verification is a 409), and a badge-only
 * `/kiosk` sign-in (owner decision Q1, 403 "sign in with PIN or password") — whose text the dialog
 * shows verbatim, keeping the form open.
 */

import React, { useEffect, useState } from 'react';
import { useToast } from '../../ui';
import api from '../../../services/api';
import type { User } from '../../../types';
import type { PartChangeEntryDetail } from '../../../types/partChange';
import { toDisplayString } from '../../../utils/apiError';
import { partChangeVerifyConflict } from '../../../utils/recordWriteAccess';
import type { WorkOrderForPartOption } from '../../workorders/WorkOrderForPartPicker';
import { ChangeActionDialog } from './ChangeActionDialog';

/** The statuses the verify verb accepts; the server decides whether THIS work order qualifies. */
const VERIFIABLE_STATUSES = new Set<string>(['recorded', 'needs_reconfirmation']);

interface VerifyChangeOnWorkOrderDialogProps {
  /** The flagged entry to verify; null renders nothing. */
  entryId: number | null;
  /** The work order to verify it on — the page's work order, or the running job's. */
  workOrder: WorkOrderForPartOption;
  user: User | null | undefined;
  onClose: () => void;
  /** After a successful verify, or when the entry turned out already settled — re-read the flags. */
  onDone: (entry: PartChangeEntryDetail | null) => void;
}

export function VerifyChangeOnWorkOrderDialog({
  entryId,
  workOrder,
  user,
  onClose,
  onDone,
}: VerifyChangeOnWorkOrderDialogProps) {
  const { showToast } = useToast();
  const [entry, setEntry] = useState<PartChangeEntryDetail | null>(null);

  useEffect(() => {
    setEntry(null);
    if (entryId == null) return;
    let cancelled = false;
    api
      .getPartChangeEntry(entryId)
      .then(detail => {
        if (cancelled) return;
        if (detail.kind !== 'engineering_change' || !VERIFIABLE_STATUSES.has(detail.status)) {
          // The flag was read before someone verified, withdrew or superseded it.
          showToast('info', `${detail.label} no longer needs verifying.`);
          onDone(null);
          return;
        }
        const conflict = partChangeVerifyConflict(user, detail);
        if (conflict) {
          showToast('error', conflict);
          onClose();
          return;
        }
        setEntry(detail);
      })
      .catch((err: any) => {
        if (cancelled) return;
        showToast('error', toDisplayString(err?.response?.data?.detail) || 'Could not open the change.');
        onClose();
      });
    return () => {
      cancelled = true;
    };
    // Re-read only when a different entry is asked for; the callbacks are not inputs.
  }, [entryId]);

  if (entryId == null || !entry) return null;

  return (
    <ChangeActionDialog
      action="verify"
      entry={entry}
      presetWorkOrder={workOrder}
      onClose={onClose}
      onDone={saved => onDone(saved)}
    />
  );
}

export default VerifyChangeOnWorkOrderDialog;
