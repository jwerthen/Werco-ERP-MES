/**
 * Due Dates — a read-only page with three views of work-order due dates:
 * a month Calendar, a Timeline (Gantt) and a Due board of week columns.
 * Nothing here changes a work order; every row links to the work order.
 *
 * View state lives in the URL (`?view=calendar|timeline|board&month=YYYY-MM&
 * basis=promise|due|ship&customer=…`, plus `day`, `group`, `complete`, `only`)
 * so a reload or a shared link reopens the same view.
 *
 * Date-only values are compared as `YYYY-MM-DD` strings through
 * `components/dueDates/dueDateMath.ts`; "today" is the server's company-local
 * `today` from the response.
 */
import React, { useEffect, useMemo, useState } from 'react';
import { useSearchParams } from 'react-router-dom';
import {
  CalendarDaysIcon,
  ChartBarIcon,
  ChevronLeftIcon,
  ChevronRightIcon,
  ExclamationTriangleIcon,
  ViewColumnsIcon,
} from '@heroicons/react/24/outline';
import { Button, EmptyState, ErrorState, Skeleton, Tabs } from '../components/ui';
import type { Tab } from '../components/ui';
import { PageHeader } from '../components/ui/PageHeader';
import { CalendarView } from '../components/dueDates/CalendarView';
import { TimelineView, type TimelineGrouping } from '../components/dueDates/TimelineView';
import { BoardView } from '../components/dueDates/BoardView';
import { useDueDates } from '../components/dueDates/useDueDates';
import { BASIS_LABEL, RiskLegend } from '../components/dueDates/risk';
import {
  addMonths,
  boardFetchRange,
  firstOfMonth,
  formatMonthLabel,
  formatRange,
  isIsoDate,
  isIsoMonth,
  lastOfMonth,
  monthGridRange,
  monthOf,
} from '../components/dueDates/dueDateMath';
import { workspaceIdentity } from '../hooks/useWorkspaceRecords';
import { getCentralTodayISODate } from '../utils/centralTime';
import type { DueDateBasis, WorkOrderDueDateParams } from '../types/workOrderDueDates';

export type DueDatesView = 'calendar' | 'timeline' | 'board';

const VIEWS: DueDatesView[] = ['calendar', 'timeline', 'board'];
const BASES: DueDateBasis[] = ['promise', 'due', 'ship'];
const panelId = (view: DueDatesView) => `due-dates-panel-${view}`;

const TABS: Tab[] = [
  { id: 'calendar', label: 'Calendar', icon: CalendarDaysIcon, panelId: panelId('calendar') },
  { id: 'timeline', label: 'Timeline', icon: ChartBarIcon, panelId: panelId('timeline') },
  { id: 'board', label: 'Due board', icon: ViewColumnsIcon, panelId: panelId('board') },
];

const pick = <T extends string>(value: string | null, allowed: readonly T[], fallback: T): T =>
  value !== null && (allowed as readonly string[]).includes(value) ? (value as T) : fallback;

/** The server's customer rule: case-insensitive, surrounding spaces ignored. */
const sameCustomer = (a: string, b: string) => a.trim().toLowerCase() === b.trim().toLowerCase();

/** The request each view makes. Exported for the tests. */
export function dueDatesRequest(
  view: DueDatesView,
  month: string,
  centralToday: string,
  basis: DueDateBasis,
  customer: string
): WorkOrderDueDateParams {
  const range =
    view === 'board'
      ? boardFetchRange(centralToday)
      : view === 'timeline'
        ? { start: firstOfMonth(month), end: lastOfMonth(month) }
        : monthGridRange(month);
  return {
    start: range.start,
    end: range.end,
    basis,
    // The timeline draws only rows placed inside the month; the calendar's KPIs
    // and the board's Overdue column need every late job.
    include_overdue: view !== 'timeline',
    include_complete: true,
    ...(customer ? { customer } : {}),
  };
}

export default function DueDates() {
  const [searchParams, setSearchParams] = useSearchParams();
  const centralToday = getCentralTodayISODate();

  const view = pick(searchParams.get('view'), VIEWS, 'calendar');
  const basis = pick(searchParams.get('basis'), BASES, 'promise');
  const monthParam = searchParams.get('month');
  const month = isIsoMonth(monthParam) ? monthParam : monthOf(centralToday);
  const customer = (searchParams.get('customer') ?? '').trim();
  const dayParam = searchParams.get('day');
  const grouping: TimelineGrouping = searchParams.get('group') === 'none' ? 'none' : 'customer';
  const hideComplete = searchParams.get('complete') !== 'show';
  const onlyAtRisk = searchParams.get('only') === 'risk';

  const update = (changes: Record<string, string | null>) => {
    setSearchParams(
      previous => {
        const next = new URLSearchParams(previous);
        Object.entries(changes).forEach(([key, value]) => {
          if (value === null || value === '') next.delete(key);
          else next.set(key, value);
        });
        return next;
      },
      { replace: true }
    );
  };

  // ONE "today" for the board: its fetch window and its columns must agree. The
  // columns follow the server's `today`, so the window does too, from the last
  // server `today` seen (the browser's Central date only until the first answer).
  const [serverToday, setServerToday] = useState<string | null>(null);
  const requestToday = serverToday ?? centralToday;
  const request = useMemo(
    () => dueDatesRequest(view, month, requestToday, basis, customer),
    [view, month, requestToday, basis, customer]
  );
  const { data, loading, error, reload } = useDueDates(request);
  useEffect(() => {
    if (data && isIsoDate(data.today) && data.today !== serverToday) setServerToday(data.today);
  }, [data, serverToday]);
  // A board answer whose server `today` falls in a different week than the one
  // the request was built from is held back while the corrected read runs.
  const boardSkewed = view === 'board' && !!data && boardFetchRange(data.today).start !== request.start;

  // Customer options come from the rows the server returned. With a customer
  // selected the response only carries that customer, so the names seen during
  // this visit (for this login and company) are kept rather than collapsing.
  const identity = workspaceIdentity();
  const [knownCustomers, setKnownCustomers] = useState<{ identity: string; names: string[] }>({
    identity,
    names: [],
  });
  useEffect(() => {
    if (!data) return;
    setKnownCustomers(previous => {
      const names = new Set(previous.identity === identity ? previous.names : []);
      let changed = previous.identity !== identity;
      for (const row of data.rows) {
        const name = row.customer_name?.trim();
        if (name && !names.has(name)) {
          names.add(name);
          changed = true;
        }
      }
      return changed ? { identity, names: Array.from(names).sort((a, b) => a.localeCompare(b)) } : previous;
    });
  }, [data, identity]);
  const customerOptions = useMemo(() => {
    const names = new Set(knownCustomers.identity === identity ? knownCustomers.names : []);
    data?.rows.forEach(row => {
      const name = row.customer_name?.trim();
      if (name) names.add(name);
    });
    const list = Array.from(names);
    if (customer && !list.some(name => sameCustomer(name, customer))) list.push(customer);
    return list.sort((a, b) => a.localeCompare(b));
  }, [knownCustomers, identity, customer, data]);
  // The server matches case-insensitively and ignores surrounding spaces, so a URL
  // value that differs from a listed name only in those ways selects that name.
  const selectedCustomer = customer ? (customerOptions.find(name => sameCustomer(name, customer)) ?? customer) : '';

  const today = data?.today ?? requestToday;
  const grid = monthGridRange(month);
  const inGrid = (day: string) => day >= grid.start && day <= grid.end;
  // A `?day=` off the visible grid is ignored: fall back to today when it is on the grid.
  const selectedDay = isIsoDate(dayParam) && inGrid(dayParam) ? dayParam : inGrid(today) ? today : null;

  const showMonthNav = view !== 'board';
  const boardRange = { start: request.start, end: request.end };

  return (
    <div className="space-y-3">
      <PageHeader
        title="Due Dates"
        description="Read-only view of work-order due dates. Risk is always judged on the promise date (must ship by, else due date)."
      />

      <div className="flex flex-wrap items-end gap-3">
        <div className="flex flex-col gap-1">
          <span id="due-dates-basis-label" className="text-[10px] font-mono uppercase tracking-wider text-fd-mute">
            Date basis
          </span>
          <div
            role="group"
            aria-labelledby="due-dates-basis-label"
            className="inline-flex border border-fd-line rounded-sm"
          >
            {BASES.map(option => (
              <button
                key={option}
                type="button"
                aria-pressed={basis === option}
                onClick={() => update({ basis: option === 'promise' ? null : option })}
                className={`px-3 py-1.5 text-xs font-medium transition-colors ${
                  basis === option ? 'bg-fd-blue/20 text-fd-ink' : 'text-fd-mute hover:text-fd-ink'
                }`}
              >
                {BASIS_LABEL[option]}
              </button>
            ))}
          </div>
        </div>
        <div className="flex flex-col gap-1">
          <label htmlFor="due-dates-customer" className="text-[10px] font-mono uppercase tracking-wider text-fd-mute">
            Customer
          </label>
          <select
            id="due-dates-customer"
            className="input !py-1.5 text-xs w-56"
            value={selectedCustomer}
            onChange={event => update({ customer: event.target.value || null })}
          >
            <option value="">All customers</option>
            {customerOptions.map(name => (
              <option key={name} value={name}>
                {name}
              </option>
            ))}
          </select>
        </div>
      </div>

      <Tabs tabs={TABS} activeTab={view} onChange={id => update({ view: id === 'calendar' ? null : id })} />

      <div id={panelId(view)} role="tabpanel" aria-labelledby={`${panelId(view)}-tab`} className="space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          {showMonthNav ? (
            <div className="flex items-center gap-1.5">
              <Button
                variant="secondary"
                size="sm"
                aria-label="Previous month"
                onClick={() => update({ month: addMonths(month, -1), day: null })}
              >
                <ChevronLeftIcon className="h-4 w-4" aria-hidden="true" />
              </Button>
              <h2 className="min-w-[9.5rem] text-center text-sm font-semibold text-fd-ink" aria-live="polite">
                {formatMonthLabel(month)}
              </h2>
              <Button
                variant="secondary"
                size="sm"
                aria-label="Next month"
                onClick={() => update({ month: addMonths(month, 1), day: null })}
              >
                <ChevronRightIcon className="h-4 w-4" aria-hidden="true" />
              </Button>
              <Button variant="ghost" size="sm" onClick={() => update({ month: null, day: null })}>
                Today
              </Button>
            </div>
          ) : (
            <h2 className="text-sm font-semibold text-fd-ink">
              Weeks from {formatRange(boardRange.start, boardRange.end)}
            </h2>
          )}
          {view === 'calendar' && <RiskLegend />}
        </div>

        {data?.truncated && !loading && (
          <p
            role="status"
            className="flex items-center gap-2 border border-fd-amber/40 bg-fd-amber/10 px-3 py-2 text-xs text-amber-200 rounded-sm"
          >
            <ExclamationTriangleIcon className="h-4 w-4 shrink-0 text-fd-amber" aria-hidden="true" />
            Not every work order is shown: this range has more than the page can load. Pick a customer to narrow it.
          </p>
        )}

        {(loading && !data) || (boardSkewed && !error) ? (
          <DueDatesSkeleton view={view} />
        ) : error ? (
          <ErrorState title="Couldn't load due dates" message={error} onRetry={() => void reload()} />
        ) : !data ? (
          <DueDatesSkeleton view={view} />
        ) : data.rows.length === 0 ? (
          <EmptyState
            icon={CalendarDaysIcon}
            title="No work orders in this range"
            description={
              customer
                ? `Nothing for ${customer} has a ${BASIS_LABEL[basis].toLowerCase()} here. Try another month or all customers.`
                : `No work order has a ${BASIS_LABEL[basis].toLowerCase()} in this range.`
            }
          />
        ) : view === 'calendar' ? (
          <CalendarView data={data} month={month} selectedDay={selectedDay} onSelectDay={day => update({ day })} />
        ) : view === 'timeline' ? (
          <TimelineView
            data={data}
            window={{ start: firstOfMonth(month), end: lastOfMonth(month) }}
            grouping={grouping}
            onGroupingChange={value => update({ group: value === 'customer' ? null : value })}
          />
        ) : (
          <BoardView
            data={data}
            hideComplete={hideComplete}
            onlyAtRisk={onlyAtRisk}
            onHideCompleteChange={value => update({ complete: value ? null : 'show' })}
            onOnlyAtRiskChange={value => update({ only: value ? 'risk' : null })}
          />
        )}
      </div>
    </div>
  );
}

function DueDatesSkeleton({ view }: { view: DueDatesView }) {
  if (view === 'board') {
    return (
      <div className="grid grid-cols-5 gap-2" data-testid="due-dates-loading" aria-busy="true">
        {Array.from({ length: 5 }).map((_, index) => (
          <Skeleton key={index} className="h-64 rounded-sm" />
        ))}
      </div>
    );
  }
  if (view === 'timeline') {
    return (
      <div className="space-y-1.5" data-testid="due-dates-loading" aria-busy="true">
        {Array.from({ length: 8 }).map((_, index) => (
          <Skeleton key={index} className="h-9 rounded-sm" />
        ))}
      </div>
    );
  }
  return (
    <div className="grid gap-3 xl:grid-cols-[minmax(0,1fr)_340px]" data-testid="due-dates-loading" aria-busy="true">
      <Skeleton className="h-[520px] rounded-sm" />
      <div className="space-y-2">
        <Skeleton className="h-36 rounded-sm" />
        <Skeleton className="h-64 rounded-sm" />
      </div>
    </div>
  );
}
