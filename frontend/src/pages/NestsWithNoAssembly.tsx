/**
 * Nests with no assembly — office worklist of live laser nests whose resolved
 * assembly / unit is empty. Planners tag a nest from this page.
 */

import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import { RectangleStackIcon } from '@heroicons/react/24/outline';
import api from '../services/api';
import { ComboBox, DataTable, LoadingButton, useToast } from '../components/ui';
import type { ComboBoxOption, DataTableColumn, DataTableEmpty } from '../components/ui';
import { apiErrorDetail } from '../utils/apiError';
import type { Part } from '../types';

const PAGE_SIZE = 50;

interface NoAssemblyNestItem {
  laser_nest_id: number;
  nest_name: string;
  cnc_number: string | null;
  work_order_id: number | null;
  work_order_number: string | null;
  parent_work_order_id: number | null;
  unit_part_id: number | null;
  planned_runs: number;
  material: string | null;
  thickness: string | null;
}

interface NoAssemblyNestListResponse {
  total: number;
  limit: number;
  offset: number;
  items: NoAssemblyNestItem[];
}

function positiveInt(value: string | null): number | null {
  if (!value || !/^\d+$/.test(value)) return null;
  const parsed = Number(value);
  return parsed > 0 ? parsed : null;
}

export default function NestsWithNoAssembly() {
  const { showToast } = useToast();
  const [searchParams, setSearchParams] = useSearchParams();
  const workOrderId = positiveInt(searchParams.get('work_order_id'));
  const page = positiveInt(searchParams.get('page')) ?? 1;

  const updateParams = useCallback(
    (changes: Record<string, string | null>) => {
      setSearchParams(
        previous => {
          const next = new URLSearchParams(previous);
          Object.entries(changes).forEach(([key, value]) => {
            if (value == null || value === '') next.delete(key);
            else next.set(key, value);
          });
          if (!('page' in changes)) next.delete('page');
          return next;
        },
        { replace: true }
      );
    },
    [setSearchParams]
  );

  const [list, setList] = useState<NoAssemblyNestListResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [assemblyParts, setAssemblyParts] = useState<Part[]>([]);
  const [picks, setPicks] = useState<Record<number, string>>({});
  const [pendingId, setPendingId] = useState<number | null>(null);
  const request = useRef(0);

  const load = useCallback(async () => {
    const requestId = ++request.current;
    setLoading(true);
    setError(null);
    try {
      const value = (await api.getNestsWithNoAssembly({
        work_order_id: workOrderId ?? undefined,
        limit: PAGE_SIZE,
        offset: (page - 1) * PAGE_SIZE,
      })) as NoAssemblyNestListResponse;
      if (requestId !== request.current) return;
      setList(value);
      if (value.items.length === 0 && page > 1 && value.total > 0) {
        const lastPage = Math.max(1, Math.ceil(value.total / PAGE_SIZE));
        updateParams({ page: String(Math.min(page - 1, lastPage)) });
      } else if (value.items.length === 0 && page > 1 && value.total === 0) {
        updateParams({ page: null });
      }
    } catch (err) {
      if (requestId !== request.current) return;
      setError(apiErrorDetail(err, "Couldn't load nests with no assembly."));
    } finally {
      if (requestId === request.current) setLoading(false);
    }
  }, [workOrderId, page, updateParams]);

  useEffect(() => {
    void load();
  }, [load]);

  useEffect(() => {
    void api
      .getParts({ part_type: 'assembly', active_only: true, limit: 500 })
      .then(setAssemblyParts)
      .catch(() => setAssemblyParts([]));
  }, []);

  useEffect(() => {
    setPicks({});
  }, [list]);

  const unitOptions: ComboBoxOption[] = useMemo(
    () =>
      assemblyParts.map(part => ({
        value: String(part.id),
        label: `${part.part_number} — ${part.name}`,
      })),
    [assemblyParts]
  );

  const assign = useCallback(
    async (row: NoAssemblyNestItem) => {
      const unitPartId = Number(picks[row.laser_nest_id]);
      if (!unitPartId || pendingId != null) return;
      setPendingId(row.laser_nest_id);
      try {
        await api.setLaserNestUnit(row.laser_nest_id, unitPartId);
        showToast('success', `Assembly tagged on ${row.cnc_number || row.nest_name}.`);
        await load();
      } catch (err) {
        showToast('error', apiErrorDetail(err, 'The assembly could not be saved.'));
      } finally {
        setPendingId(null);
      }
    },
    [picks, pendingId, load, showToast]
  );

  const columns: Array<DataTableColumn<NoAssemblyNestItem>> = [
    {
      key: 'job',
      header: 'Job',
      accessor: row => row.work_order_number ?? '',
      render: row =>
        row.work_order_id != null ? (
          <Link to={`/work-orders/${row.work_order_id}`} className="font-mono text-sm text-fd-blue hover:underline">
            {row.work_order_number}
          </Link>
        ) : (
          '—'
        ),
    },
    {
      key: 'program',
      header: 'Program',
      accessor: row => row.cnc_number || row.nest_name,
      render: row => (
        <span className="font-mono text-sm text-fd-ink">{row.cnc_number ? `CNC# ${row.cnc_number}` : row.nest_name}</span>
      ),
    },
    {
      key: 'sheet',
      header: 'Sheet',
      accessor: row => [row.material, row.thickness].filter(Boolean).join(' '),
    },
    {
      key: 'runs',
      header: 'Runs',
      accessor: row => row.planned_runs,
    },
    {
      key: 'assembly',
      header: 'Assembly',
      accessor: () => '',
      render: row => (
        <span className="flex min-w-[16rem] items-center gap-2">
          <ComboBox
            ariaLabel={`Assembly for ${row.cnc_number || row.nest_name}`}
            options={unitOptions}
            value={picks[row.laser_nest_id] ?? ''}
            onChange={value => setPicks(previous => ({ ...previous, [row.laser_nest_id]: value }))}
            emptyOptionLabel="Pick assembly"
            placeholder="Pick assembly"
          />
          <LoadingButton
            type="button"
            loading={pendingId === row.laser_nest_id}
            disabled={!picks[row.laser_nest_id]}
            onClick={() => void assign(row)}
          >
            Set assembly
          </LoadingButton>
        </span>
      ),
    },
  ];

  const empty: DataTableEmpty = {
    icon: RectangleStackIcon,
    title: workOrderId ? 'No untagged nests on this job' : 'Every live nest has an assembly',
    description: 'Nests whose Job, parts table, or parent assembly already resolve a unit do not appear here.',
  };

  return (
    <div className="space-y-4">
      <div>
        <h1 className="text-2xl font-bold text-fd-ink">Nests with no assembly</h1>
        <p className="max-w-3xl text-sm text-fd-mute">
          Live laser nests with no resolved assembly / unit. Tag a nest so the work-order list and floor screens
          can show which assembly it is cutting for.
        </p>
      </div>
      {workOrderId != null && (
        <button type="button" className="btn-ghost btn-sm" onClick={() => updateParams({ work_order_id: null })}>
          Clear job filter
        </button>
      )}
      {error && (
        <p className="text-sm text-fd-red" role="alert">
          {error}
        </p>
      )}
      <DataTable
        columns={columns}
        data={list?.items ?? []}
        loading={loading}
        error={error ?? false}
        empty={empty}
        rowKey={row => row.laser_nest_id}
        onRetry={() => void load()}
      />
      {list && list.total > PAGE_SIZE && (
        <div className="flex items-center gap-2 text-sm">
          <button
            type="button"
            className="btn-secondary btn-sm"
            disabled={page <= 1}
            onClick={() => updateParams({ page: String(page - 1) })}
          >
            Previous
          </button>
          <span>
            Page {page} · {list.total} nests
          </span>
          <button
            type="button"
            className="btn-secondary btn-sm"
            disabled={list.offset + list.items.length >= list.total}
            onClick={() => updateParams({ page: String(page + 1) })}
          >
            Next
          </button>
        </div>
      )}
    </div>
  );
}
