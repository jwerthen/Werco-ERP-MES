import React, { useEffect, useId, useState } from 'react';
import { WrenchScrewdriverIcon } from '@heroicons/react/24/outline';
import api from '../../services/api';
import { FormField, LoadingButton, Modal, useToast } from '../ui';
import { apiErrorDetail } from '../../utils/apiError';
import { formatCentralDateTime } from '../../utils/centralTime';
import type { UserRole } from '../../types';

/** The user fields the engineering-authorization UI reads (all on UserResponse). */
export interface EngineeringAuthorizationUser {
  id: number;
  first_name: string;
  last_name: string;
  role?: UserRole | string;
  employee_id?: string | null;
  engineering_authorized?: boolean;
  engineering_authorized_at?: string | null;
  engineering_authorized_by?: number | null;
}

/** Resolves the granting user's id to a display name; the caller knows the user list. */
export type GrantorName = (userId: number) => string | undefined;

/**
 * Admin and Manager (and a platform admin) already do every engineering verb by role, so the
 * grant adds nothing for them. The cell says so instead of offering a meaningless Grant.
 */
const ENGINEERING_BY_ROLE = new Set<string>(['admin', 'manager', 'platform_admin']);

export function engineeringByRole(user: EngineeringAuthorizationUser): boolean {
  return !!user.role && ENGINEERING_BY_ROLE.has(user.role);
}

/**
 * Who granted Engineering and when (Central time), as far as the record says. A grantor outside
 * the loaded list (inactive, or a platform principal) reads as their user id.
 */
export function engineeringAuthorizationGrant(
  user: EngineeringAuthorizationUser,
  grantorName?: GrantorName
): { by: string | null; at: string | null } {
  const grantor = user.engineering_authorized_by;
  return {
    by: grantor == null ? null : (grantorName?.(grantor) ?? `user #${grantor}`),
    at: user.engineering_authorized_at ? formatCentralDateTime(user.engineering_authorized_at) : null,
  };
}

/**
 * The Users-table cell: whether the person holds the Engineering grant, who granted it and when,
 * and the one action that opens `EngineeringAuthorizationDialog`. Admin only; the caller gates it.
 */
export function EngineeringAuthorizationCell({
  user,
  grantorName,
  onManage,
}: {
  user: EngineeringAuthorizationUser;
  grantorName?: GrantorName;
  onManage: (user: EngineeringAuthorizationUser) => void;
}) {
  const name = `${user.first_name} ${user.last_name}`;
  const granted = !!user.engineering_authorized;
  const byRole = engineeringByRole(user);
  const verb = granted ? 'Revoke' : 'Grant';
  const { by, at } = engineeringAuthorizationGrant(user, grantorName);
  const grant = [by ? `by ${by}` : null, at].filter(Boolean).join(' · ');
  return (
    <div className="flex items-center gap-2">
      <div className="min-w-0 text-sm">
        {granted ? (
          <>
            <span className="font-medium text-emerald-300">Granted</span>
            {grant && <span className="block text-xs text-slate-400">{grant}</span>}
          </>
        ) : byRole ? (
          <span className="text-slate-300">Via role</span>
        ) : (
          <span className="text-slate-400">Not granted</span>
        )}
      </div>
      {/* A grant left over from before a promotion can still be revoked; otherwise the role covers it. */}
      {(granted || !byRole) && (
        <button
          type="button"
          onClick={() => onManage(user)}
          className="ml-auto shrink-0 rounded-[3px] border border-slate-600 px-2 py-1 text-xs font-medium text-slate-200 hover:border-blue-400 hover:text-blue-300"
          aria-label={`${verb} engineering authorization for ${name}`}
        >
          {verb}
        </button>
      )}
    </div>
  );
}

interface EngineeringAuthorizationDialogProps {
  /** The user being granted or revoked; null = closed. */
  user: EngineeringAuthorizationUser | null;
  grantorName?: GrantorName;
  onClose: () => void;
  /** Called after the server accepted the change — reload the list. */
  onChanged: () => void | Promise<void>;
}

/**
 * Users → Engineering authorization. Admin only (PUT /users/{id}/engineering-authorization),
 * never through an API token.
 *
 * The grant lets a person do engineering work on top of their role — part revisions, every ECO
 * write, document upload and new document revision — without the Manager role. It only ever adds,
 * never widens which documents the person can see, and is cleared when the user is deactivated.
 * Granting or revoking needs a reason, which lands on the audit row. Non-optimistic: the server's
 * refusal is shown verbatim, and the list reflects only what the reload returns.
 */
export default function EngineeringAuthorizationDialog({
  user,
  grantorName,
  onClose,
  onChanged,
}: EngineeringAuthorizationDialogProps) {
  const { showToast } = useToast();
  const titleId = useId();
  const [reason, setReason] = useState('');
  const [reasonError, setReasonError] = useState<string | null>(null);
  const [serverError, setServerError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);

  // A fresh, empty form every time the dialog opens (or switches person).
  useEffect(() => {
    setReason('');
    setReasonError(null);
    setServerError(null);
  }, [user?.id]);

  if (!user) return null;

  const name = `${user.first_name} ${user.last_name}`;
  const granted = !!user.engineering_authorized;
  const grant = engineeringAuthorizationGrant(user, grantorName);

  const close = () => {
    if (!saving) onClose();
  };

  const handleSubmit = async (event: React.FormEvent) => {
    event.preventDefault();
    if (saving) return;
    const trimmed = reason.trim();
    if (!trimmed) {
      setReasonError('Give a reason. It is recorded on the audit trail.');
      return;
    }
    setReasonError(null);
    setSaving(true);
    setServerError(null);
    try {
      await api.updateEngineeringAuthorization(user.id, { engineering_authorized: !granted, reason: trimmed });
      showToast(
        'success',
        granted ? `Engineering authorization revoked for ${name}` : `${name} can now do engineering work`
      );
      await onChanged();
      onClose();
    } catch (err) {
      // 403 is a role / credential refusal; 409 an unchanged flag or a user this caller may not manage.
      const detail = apiErrorDetail(err, 'Could not change engineering authorization.');
      setServerError(detail);
      showToast('error', detail);
    } finally {
      setSaving(false);
    }
  };

  return (
    <Modal open onClose={close} size="md" ariaLabelledBy={titleId} closeOnBackdrop={false} closeOnEscape={!saving}>
      <h3 id={titleId} className="mb-1 flex items-center gap-2 text-lg font-semibold">
        <WrenchScrewdriverIcon className="h-5 w-5 text-slate-300" aria-hidden="true" />
        Engineering authorization — {name}
      </h3>
      <p className="mb-4 text-sm text-slate-400">
        Engineering lets this person bump part revisions, write engineering change orders, and upload documents or new
        document revisions, on top of their role. It does not change which documents they can see, and deactivating the
        account clears it.
      </p>

      <dl className="mb-4 grid grid-cols-[auto_1fr] gap-x-4 gap-y-1.5 rounded-[4px] border border-slate-700 px-3 py-2.5 text-sm">
        {user.employee_id ? (
          <>
            <dt className="text-slate-400">Employee ID</dt>
            <dd className="font-mono text-slate-200">{user.employee_id}</dd>
          </>
        ) : null}
        <dt className="text-slate-400">Status</dt>
        <dd className={granted ? 'font-medium text-emerald-300' : 'text-slate-200'}>
          {granted ? 'Engineering granted' : 'Not granted'}
        </dd>
        {granted && grant.by && (
          <>
            <dt className="text-slate-400">Granted by</dt>
            <dd className="text-slate-200">{grant.by}</dd>
          </>
        )}
        {granted && grant.at && (
          <>
            <dt className="text-slate-400">Granted</dt>
            <dd className="text-slate-200">{grant.at}</dd>
          </>
        )}
      </dl>

      {serverError && (
        <div role="alert" className="alert alert-danger mb-4 text-sm">
          <span>{serverError}</span>
        </div>
      )}

      <form onSubmit={handleSubmit} className="space-y-4" noValidate>
        <FormField
          label={granted ? 'Reason for revoking' : 'Reason for granting'}
          required
          error={reasonError}
          help="Recorded on the audit trail."
        >
          {field => (
            <textarea
              {...field}
              rows={3}
              maxLength={500}
              value={reason}
              onChange={e => setReason(e.target.value)}
              className={reasonError ? 'input-error' : 'input'}
              disabled={saving}
            />
          )}
        </FormField>
        {granted && (
          <p className="text-xs text-slate-400">
            {name} loses engineering access as soon as this is saved, unless their role already carries it.
          </p>
        )}
        <div className="flex flex-wrap items-center justify-end gap-2 pt-2">
          <button type="button" onClick={close} disabled={saving} className="btn-secondary">
            Cancel
          </button>
          <LoadingButton type="submit" loading={saving} loadingText="Saving…" variant={granted ? 'danger' : 'primary'}>
            {granted ? 'Revoke engineering' : 'Grant engineering'}
          </LoadingButton>
        </div>
      </form>
    </Modal>
  );
}
