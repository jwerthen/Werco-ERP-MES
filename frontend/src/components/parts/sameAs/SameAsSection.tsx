/**
 * Part Detail → Related → Same as (Unit Change Log PR 10a): the parts a person asserted are the
 * identical physical item as this one, on different units (`GET /parts/{id}/same-as`).
 *
 * A deactivated or deleted member stays in the group with an Inactive / Deleted chip (owner
 * decision Q12). Link and Unlink are Admin / Manager or the Engineering grant (never an API token or
 * a badge-only sign-in — the server enforces it; the buttons are hidden here only to keep the UI
 * honest), each with a required reason, and both are NON-optimistic: nothing changes on screen
 * until the server answers, a refusal is shown verbatim, and the group is re-read only on success.
 */

import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import { LinkIcon } from '@heroicons/react/24/outline';
import api from '../../../services/api';
import { Button, DataTable, InputDialog, useToast, type DataTableColumn } from '../../ui';
import { canEngineer } from '../../../utils/recordWriteAccess';
import { formatCentralDate } from '../../../utils/centralTime';
import { toDisplayString } from '../../../utils/apiError';
import type { Part, User } from '../../../types';
import type { PartSameAsMember, PartSameAsRead } from '../../../types/partSameAs';
import { LinkSameAsDialog } from './LinkSameAsDialog';

const errorDetail = (err: unknown): string =>
  toDisplayString((err as { response?: { data?: { detail?: unknown } } })?.response?.data?.detail);

function Chip({ tone, children }: { tone: 'amber' | 'red' | 'navy'; children: React.ReactNode }) {
  const toneClass =
    tone === 'red'
      ? 'border-red-500/60 text-red-300'
      : tone === 'amber'
        ? 'border-amber-500/60 text-amber-300'
        : 'border-werco-navy-400/60 text-blue-200';
  return (
    <span className={`rounded-sm border px-1 text-[10px] font-semibold uppercase tracking-wide ${toneClass}`}>
      {children}
    </span>
  );
}

export interface SameAsSectionProps {
  part: Pick<Part, 'id' | 'part_number'>;
  user: User | null | undefined;
  canOpenParts: boolean;
  /** After a successful link or unlink, so the page can refresh what it derives from the group. */
  onChanged?: () => void;
}

export function SameAsSection({ part, user, canOpenParts, onChanged }: SameAsSectionProps) {
  const { showToast } = useToast();
  const [read, setRead] = useState<PartSameAsRead | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(false);
  const [linkOpen, setLinkOpen] = useState(false);
  const [unlinkTarget, setUnlinkTarget] = useState<PartSameAsMember | null>(null);
  const [unlinking, setUnlinking] = useState(false);
  const canEdit = canEngineer(user);

  const requestSeq = useRef(0);
  const load = useCallback(async () => {
    const seq = ++requestSeq.current;
    setLoading(true);
    setError(false);
    try {
      const data = await api.getPartSameAs(part.id);
      if (seq === requestSeq.current) setRead(data);
    } catch {
      if (seq === requestSeq.current) setError(true);
    } finally {
      if (seq === requestSeq.current) setLoading(false);
    }
  }, [part.id]);

  useEffect(() => {
    void load();
  }, [load]);

  const group = read?.group ?? null;
  const members = useMemo(() => group?.members ?? [], [group]);

  const unlink = async (reason: string) => {
    if (!unlinkTarget || !group || unlinking) return;
    setUnlinking(true);
    try {
      await api.unlinkPartSameAs(unlinkTarget.part_id, { reason, expected_version: group.version });
      showToast(
        'success',
        unlinkTarget.part_id === part.id
          ? `${part.part_number} is no longer linked to any same-as part.`
          : `${unlinkTarget.part_number} was unlinked from ${part.part_number}.`
      );
      setUnlinkTarget(null);
      void load();
      onChanged?.();
    } catch (err) {
      // Kept open: the refusal (stale version, permissions) is shown as the server wrote it.
      showToast('error', errorDetail(err) || 'The part could not be unlinked.');
    } finally {
      setUnlinking(false);
    }
  };

  const columns = useMemo<Array<DataTableColumn<PartSameAsMember>>>(() => {
    const base: Array<DataTableColumn<PartSameAsMember>> = [
      {
        key: 'part',
        header: 'Part',
        render: member => (
          <div className="min-w-0">
            <span className="inline-flex flex-wrap items-center gap-1.5">
              {canOpenParts && member.part_id !== part.id ? (
                <Link
                  to={`/parts/${member.part_id}?tab=related`}
                  className="font-mono text-sm font-semibold text-blue-300 hover:underline"
                >
                  {member.part_number}
                </Link>
              ) : (
                <span className="font-mono text-sm font-semibold text-white">{member.part_number}</span>
              )}
              {member.part_id === part.id && <Chip tone="navy">This part</Chip>}
              {member.is_deleted && <Chip tone="red">Deleted</Chip>}
              {!member.is_deleted && !member.is_active && <Chip tone="amber">Inactive</Chip>}
            </span>
            <div className="truncate text-xs text-slate-400" title={member.name}>
              {member.name}
            </div>
          </div>
        ),
        csv: member => member.part_number,
      },
      {
        key: 'rev',
        header: 'Rev',
        render: member => <span className="tabular-nums">{member.revision || '—'}</span>,
      },
      {
        key: 'units',
        header: 'Unit',
        render: member => {
          const units = member.units ?? [];
          return (
            <span className="font-mono text-sm">
              {units.length > 0 ? units.map(unit => unit.part_number).join(', ') : '—'}
            </span>
          );
        },
        csv: member => (member.units ?? []).map(unit => unit.part_number).join(', '),
      },
      {
        key: 'customer',
        header: 'Customer',
        render: member => <span className="text-sm">{member.customer_name || '—'}</span>,
      },
      {
        key: 'reason',
        header: 'Linked because',
        render: member => (
          <div className="min-w-0">
            <span className="block max-w-sm text-sm [overflow-wrap:anywhere]">{member.reason}</span>
            <span className="block text-xs text-slate-500">
              {[member.added_by_name, member.added_at ? formatCentralDate(member.added_at) : null]
                .filter(Boolean)
                .join(' · ')}
            </span>
          </div>
        ),
        csv: member => member.reason,
      },
    ];
    if (canEdit) {
      base.push({
        key: 'actions',
        header: <span className="sr-only">Actions</span>,
        align: 'right',
        csv: () => '',
        render: member => (
          <Button
            size="sm"
            variant="ghost"
            onClick={() => setUnlinkTarget(member)}
            aria-label={`Unlink ${member.part_number}`}
          >
            Unlink
          </Button>
        ),
      });
    }
    return base;
  }, [canEdit, canOpenParts, part.id]);

  return (
    <section aria-labelledby="part-related-same-as" className="space-y-2">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-fd-line pb-1.5">
        <h2 id="part-related-same-as" className="text-xs font-semibold uppercase tracking-wide text-slate-400">
          Same as
        </h2>
        {canEdit && !error && !loading && (
          <Button size="sm" variant="secondary" onClick={() => setLinkOpen(true)}>
            Link same-as part
          </Button>
        )}
      </div>
      <p className="text-xs text-slate-500">
        Parts a person linked as the identical physical item on a different unit. Display only: changes, verification
        and nests stay per part; the Change Log and Nests tabs can include these parts.
      </p>
      <DataTable
        columns={columns}
        data={members}
        rowKey={member => member.member_id}
        loading={loading}
        error={error}
        onRetry={() => void load()}
        dense
        empty={{
          icon: LinkIcon,
          title: 'Not linked to any part',
          description: `No part is linked as the same physical item as ${part.part_number}.`,
        }}
      />
      {canEdit && (
        <>
          <LinkSameAsDialog
            open={linkOpen}
            part={part}
            group={group}
            onClose={() => setLinkOpen(false)}
            onLinked={result => {
              setLinkOpen(false);
              setRead(result);
              showToast('success', `Linked as the same item as ${part.part_number}.`);
              onChanged?.();
            }}
          />
          <InputDialog
            open={unlinkTarget !== null}
            title={unlinkTarget ? `Unlink ${unlinkTarget.part_number}` : 'Unlink'}
            message={
              members.length <= 2
                ? 'This group has two parts, so unlinking one dissolves it.'
                : 'The other parts stay linked to each other.'
            }
            label="Reason"
            placeholder="e.g. Different hole pattern on rev 3"
            submitLabel="Unlink"
            pending={unlinking}
            onSubmit={value => void unlink(value)}
            onCancel={() => setUnlinkTarget(null)}
          />
        </>
      )}
    </section>
  );
}

export default SameAsSection;
