/**
 * Nests with no assembly — office worklist of laser nest work orders that still
 * have a live nest with no resolved assembly. One row per work order.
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

interface NoAssemblyProgram {
  laser_nest_id: number;
  nest_name: string;
  cnc_number: string | null;
  unit_part_id: number | null;
  planned_runs: number;
  material: string | null;
  thickness: string | null;
  sheet_size: string | null;
}

interface NoAssemblyJob {
  laser_nest_id: number;
  work_order_id: number | null;
  work_order_number: string | null;
  parent_work_order_id: number | null;
  nest_count: number;
  untagged_count: number;
  total_planned_runs: number;
  sheet_summary: string | null;
  programs: NoAssemblyProgram[];
}

interface NoAssemblyNestListResponse {
  total: number;
  limit: number;
  offset: number;
  items: NoAssemblyJob[];
}

function positiveInt(value: string | null): number | null {
  if (!value || !/^\d+$/.test(value)) return null;
  const parsed = Number(value);
  return parsed > 0 ? parsed : null;
}

function programLabel(program: NoAssemblyProgram): string {
  return program.cnc_number ? `CNC# ${program.cnc_number}` : program.nest_name;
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
      .getParts({ part_type: 'assembly', active_only: true, top_level_only: true, limit: 500 })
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
    async (row: NoAssemblyJob) => {
      const unitPartId = Number(picks[row.laser_nest_id]);
      if (!unitPartId || pendingId != null) return;
      setPendingId(row.laser_nest_id);
      try {
        await api.setLaserNestUnit(row.laser_nest_id, unitPartId);
        showToast(
          'success',
          `Assembly tagged on ${row.work_order_number || 'this laser work order'} (${row.nest_count} program${
            row.nest_count === 1 ? '' : 's'
          }).`
        );
        await load();
      } catch (err) {
        showToast('error', apiErrorDetail(err, 'The assembly could not be saved.'));
      } finally {
        setPendingId(null);
      }
    },
    [picks, pendingId, load, showToast]
  );

  const columns: Array<DataTableColumn<NoAssemblyJob>> = [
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
      key: 'programs',
      header: 'Programs',
      accessor: row => row.nest_count,
      render: row => (
        <details className="text-sm">
          <summary className="cursor-pointer font-medium text-fd-ink">
            {row.nest_count} program{row.nest_count === 1 ? '' : 's'}
            {row.untagged_count !== row.nest_count ? ` · ${row.untagged_count} untagged` : ''}
          </summary>
          <ul className="mt-1 space-y-0.5 font-mono text-xs text-fd-mute">
            {row.programs.map(program => (
              <li key={program.laser_nest_id}>{programLabel(program)}</li>
            ))}
          </ul>
        </details>
      ),
    },
    {
      key: 'sheet',
      header: 'Sheet',
      accessor: row => row.sheet_summary ?? '',
    },
    {
      key: 'runs',
      header: 'Runs',
      accessor: row => row.total_planned_runs,
    },
    {
      key: 'assembly',
      header: 'Assembly',
      accessor: () => '',
      render: row => (
        <span className="flex min-w-[28rem] items-center gap-2">
          <ComboBox
            ariaLabel={`Assembly for ${row.work_order_number || 'this laser work order'}`}
            options={unitOptions}
            value={picks[row.laser_nest_id] ?? ''}
            onChange={value => setPicks(previous => ({ ...previous, [row.laser_nest_id]: value }))}
            emptyOptionLabel="Pick assembly"
            placeholder="Search assemblies"
            noResultsLabel="No matching main assembly."
            minPopupWidth={560}
            nowrapLabels
            className="min-w-[22rem]"
          />
          <LoadingButton
            type="button"
            className="whitespace-nowrap"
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
    description:
      'Laser work orders whose Job, parts table, or parent assembly already resolve a unit do not appear here.',
  };

  return (
    <div className="space-y-4">
      <div>
        <h1 className="text-2xl font-bold text-fd-ink">Nests with no assembly</h1>
        <p className="max-w-3xl text-sm text-fd-mute">
          Each laser nest work order appears once. Setting the assembly tags every live program on that job so the
          work-order list and floor screens show one assembly. The picker lists main assemblies only — not a
          sub-assembly that belongs on another assembly's BOM.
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
        rowKey={row => row.work_order_id ?? row.laser_nest_id}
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
            Page {page} · {list.total} jobs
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
