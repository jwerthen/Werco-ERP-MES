import React, { useMemo } from 'react';
import { Link } from 'react-router-dom';
import type { WorkOrderDueDateRow, WorkOrderDueDatesResponse } from '../../types/workOrderDueDates';
import { type BoardColumn, boardColumns, bucketBoardRows, dueText, formatRange } from './dueDateMath';
import { ProgressBar, RISK_STYLE, RiskBadge, RiskLegend, formatQuantity, partLabel, woLinkClass } from './risk';

interface BoardViewProps {
  data: WorkOrderDueDatesResponse;
  hideComplete: boolean;
  onlyAtRisk: boolean;
  onHideCompleteChange: (value: boolean) => void;
  onOnlyAtRiskChange: (value: boolean) => void;
}

/** Apply the board's two checkboxes. */
export function filterBoardRows(
  rows: readonly WorkOrderDueDateRow[],
  hideComplete: boolean,
  onlyAtRisk: boolean
): WorkOrderDueDateRow[] {
  return rows.filter(
    row => !(hideComplete && row.risk === 'complete') && !(onlyAtRisk && row.risk !== 'late' && row.risk !== 'at_risk')
  );
}

function columnRangeText(column: BoardColumn): string {
  if (!column.range) return 'Past promise date';
  return formatRange(column.range.start, column.range.end);
}

export function BoardView({
  data,
  hideComplete,
  onlyAtRisk,
  onHideCompleteChange,
  onOnlyAtRiskChange,
}: BoardViewProps) {
  const columns = useMemo(() => boardColumns(data.today, data.end), [data.today, data.end]);
  const buckets = useMemo(
    () => bucketBoardRows(filterBoardRows(data.rows, hideComplete, onlyAtRisk), data.today),
    [data.rows, data.today, hideComplete, onlyAtRisk]
  );

  return (
    <div className="space-y-2">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap items-center gap-4 text-xs text-fd-body-2">
          <label className="inline-flex cursor-pointer items-center gap-1.5">
            <input
              type="checkbox"
              className="checkbox checkbox-xs"
              checked={hideComplete}
              onChange={event => onHideCompleteChange(event.target.checked)}
            />
            Hide complete
          </label>
          <label className="inline-flex cursor-pointer items-center gap-1.5">
            <input
              type="checkbox"
              className="checkbox checkbox-xs"
              checked={onlyAtRisk}
              onChange={event => onOnlyAtRiskChange(event.target.checked)}
            />
            Only late or at risk
          </label>
        </div>
        <RiskLegend />
      </div>

      <div className="overflow-x-auto pb-1" data-testid="board-scroll">
        <div className="grid min-w-[1100px] grid-cols-5 gap-2">
          {columns.map(column => {
            const rows = buckets[column.key];
            const headingId = `due-board-${column.key}`;
            return (
              <section
                key={column.key}
                aria-labelledby={headingId}
                data-testid={`board-column-${column.key}`}
                className={`flex min-w-0 flex-col border bg-fd-panel ${
                  column.key === 'overdue' ? 'border-fd-red/40' : 'border-fd-line'
                } rounded-[var(--fd-radius-lg)]`}
              >
                <header className="border-b border-fd-line px-2.5 py-2">
                  <div className="flex items-center justify-between gap-2">
                    <h2
                      id={headingId}
                      className={`text-xs font-semibold uppercase tracking-wider ${
                        column.key === 'overdue' ? 'text-fd-red' : 'text-fd-ink'
                      }`}
                    >
                      {column.label}
                    </h2>
                    <span className="font-mono text-xs tabular-nums text-fd-mute" data-testid="board-column-count">
                      {rows.length}
                    </span>
                  </div>
                  <p className="text-[11px] text-fd-mute">{columnRangeText(column)}</p>
                </header>
                <ul className="flex flex-col gap-1.5 p-1.5">
                  {rows.length === 0 && <li className="px-1 py-3 text-center text-[11px] text-fd-faint">None</li>}
                  {rows.map(row => (
                    <BoardCard key={row.id} row={row} today={data.today} />
                  ))}
                </ul>
              </section>
            );
          })}
        </div>
      </div>
    </div>
  );
}

function BoardCard({ row, today }: { row: WorkOrderDueDateRow; today: string }) {
  const workCenter = row.current_operation?.work_center_name;
  return (
    <li
      data-testid="board-card"
      className={`border border-fd-line border-l-2 bg-fd-raised/60 px-2 py-1.5 rounded-[2px] ${RISK_STYLE[row.risk].border}`}
    >
      <div className="flex items-center justify-between gap-2">
        <Link to={`/work-orders/${row.id}`} className={`${woLinkClass} text-xs`}>
          {row.work_order_number}
        </Link>
        <RiskBadge risk={row.risk} className="!px-1.5 !text-[10px]" />
      </div>
      <p className="mt-0.5 truncate text-xs text-fd-body-2">{row.customer_name || 'No customer'}</p>
      <p className="truncate text-[11px] text-fd-mute">
        {partLabel(row)} · qty {formatQuantity(row.quantity_ordered)}
      </p>
      <p className="mt-0.5 flex justify-between gap-2 text-[11px]">
        <span className={row.risk === 'late' ? 'font-semibold text-fd-red' : 'text-fd-body-2'}>
          {dueText(row, today)}
        </span>
        <span className="truncate text-fd-mute">{workCenter || '—'}</span>
      </p>
      <div className="mt-1">
        <ProgressBar value={row.progress_percent} label={`${row.work_order_number} percent complete`} />
      </div>
    </li>
  );
}
