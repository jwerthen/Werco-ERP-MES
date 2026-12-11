import React, { useEffect, useMemo, useRef, useState } from 'react';
import { Link, useLocation, useSearchParams } from 'react-router-dom';
import { TimelineQuery, TimelineResponse } from '../../types/jobPlanning';
import { Button, EmptyState, ErrorState, SkeletonText, Spinner } from '../ui';
import { centralWallClockToUtcISO, formatCentralDateTime } from '../../utils/centralTime';

/**
 * A server-paged, keyset-cursored event timeline for one record (a work order's job timeline,
 * a part's History tab). Filters live in the URL under `paramPrefix` so they survive reload and
 * two panels on one page never share a param or a DOM id. Everything shown is what the server
 * returned: the panel never derives, merges or re-sorts events.
 *
 * With `toggleLabel` the panel starts closed behind a button and reads nothing until opened (or
 * deep-linked); without one it is always open and reads on mount (tab use).
 */
export interface EntityTimelinePanelProps<C extends string> {
  /** Identity of the record; a change discards the loaded page and the cursor stack. */
  entityKey: string | number;
  /** Reads one page. Held in a ref, so an inline arrow does not cause a re-read. */
  load: (params: TimelineQuery<C>) => Promise<TimelineResponse<C>>;
  categories: readonly C[];
  categoryLabels?: Partial<Record<C, string>>;
  /** URL param + DOM id prefix: `${p}_category|_actor|_actor_name|_since`, `${p}-category|-since`. */
  paramPrefix: string;
  sectionId: string;
  toggleLabel?: string;
  /** Entry anchor prefix; `#${eventIdPrefix}${entry.id}` deep-links to (and scrolls to) an entry. */
  eventIdPrefix?: string;
  /** Shown when the server sends no coverage statement. */
  coverageFallback?: string;
  /** Section chrome; defaults to the card used by the work-order job timeline. */
  className?: string;
}

const defaultLabel = (value: string) => value[0].toUpperCase() + value.slice(1);

export default function EntityTimelinePanel<C extends string>({
  entityKey,
  load,
  categories,
  categoryLabels,
  paramPrefix,
  sectionId,
  toggleLabel,
  eventIdPrefix = 'event-',
  coverageFallback,
  className = 'card p-4 scroll-mt-20',
}: EntityTimelinePanelProps<C>) {
  const location = useLocation();
  const [query, setQuery] = useSearchParams();
  const keys = {
    category: `${paramPrefix}_category`,
    actor: `${paramPrefix}_actor`,
    actorName: `${paramPrefix}_actor_name`,
    since: `${paramPrefix}_since`,
  };
  const eventHash = `#${eventIdPrefix}`;
  const sectionHash = `#${sectionId}`;
  const collapsible = !!toggleLabel;
  const [openState, setOpen] = useState(
    () => location.hash.startsWith(eventHash) || location.hash === sectionHash || query.has(keys.category)
  );
  const open = !collapsible || openState;

  const loadRef = useRef(load);
  useEffect(() => {
    loadRef.current = load;
  }, [load]);

  const rawCategory = query.get(keys.category) as C;
  const category: C | '' = categories.includes(rawCategory) ? rawCategory : '';
  // Depend on the actor params themselves, not the whole query: an unrelated param change
  // (a tab switch, `?document=`) must not reset the cursor stack.
  const actorParam = query.get(keys.actor);
  const actorNameParam = query.get(keys.actorName);
  const actor = useMemo(() => {
    const id = Number(actorParam);
    return Number.isSafeInteger(id) && id > 0 ? { id, name: actorNameParam || `Actor #${id}` } : null;
  }, [actorParam, actorNameParam]);
  const actorId = actor?.id;
  const sinceParam = query.get(keys.since) || '';
  const since = /^\d{4}-\d{2}-\d{2}$/.test(sinceParam) ? sinceParam : '';
  const updateFilters = (changes: Record<string, string | null>) => {
    const next = new URLSearchParams(query);
    Object.entries(changes).forEach(([key, value]) => {
      if (value) next.set(key, value);
      else next.delete(key);
    });
    setQuery(next, { replace: true });
  };
  const setCategory = (value: C | '') => updateFilters({ [keys.category]: value });
  const setActor = (value: { id: number; name: string } | null) =>
    updateFilters({ [keys.actor]: value ? String(value.id) : null, [keys.actorName]: value?.name || null });
  const setSince = (value: string) => updateFilters({ [keys.since]: value });
  const [cursors, setCursors] = useState<Array<string | undefined>>([undefined]);
  const [reload, setReload] = useState(0);
  const [data, setData] = useState<TimelineResponse<C> | null>(null);
  const [loading, setLoading] = useState(false);
  const [failed, setFailed] = useState(false);
  const cursor = cursors[cursors.length - 1];
  useEffect(() => {
    if (location.hash.startsWith(eventHash) || location.hash === sectionHash) setOpen(true);
  }, [location.hash, eventHash, sectionHash]);
  useEffect(() => {
    if (!data || !location.hash.startsWith(eventHash)) return;
    let target = location.hash.slice(1);
    try {
      target = decodeURIComponent(target);
    } catch {
      // A malformed escape: look the raw fragment up instead.
    }
    document.getElementById(target)?.scrollIntoView?.({ block: 'nearest' });
  }, [data, location.hash, eventHash]);
  useEffect(() => {
    setData(null);
    setCursors([undefined]);
  }, [entityKey, category, actorId, since]);
  useEffect(() => {
    if (!open) return;
    // Stale-response guard: a slower earlier read (other filters, other record) never
    // overwrites the page the current inputs asked for.
    let active = true;
    setLoading(true);
    setFailed(false);
    loadRef
      .current({
        category: category || undefined,
        actor_id: actorId,
        cursor,
        start_at: since ? centralWallClockToUtcISO(`${since}T00:00`) || undefined : undefined,
      })
      .then(result => {
        if (active) setData(result);
      })
      .catch(() => {
        if (active) setFailed(true);
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
    };
  }, [entityKey, open, category, actorId, since, cursor, reload]);
  const categoryId = `${paramPrefix}-category`;
  const sinceId = `${paramPrefix}-since`;
  return (
    <section id={sectionId} className={className}>
      {collapsible && (
        <Button variant="secondary" aria-expanded={open} onClick={() => setOpen(!open)}>
          {toggleLabel}
        </Button>
      )}
      {open && (
        <div className={collapsible ? 'mt-3 space-y-3' : 'space-y-3'}>
          <div className="flex flex-wrap items-end gap-3">
            <div>
              <label className="label" htmlFor={categoryId}>
                Events
              </label>
              <select
                id={categoryId}
                className="input"
                value={category}
                onChange={event => setCategory(event.target.value as C | '')}
              >
                <option value="">All recorded events</option>
                {categories.map(value => (
                  <option key={value} value={value}>
                    {categoryLabels?.[value] ?? defaultLabel(value)}
                  </option>
                ))}
              </select>
            </div>
            <div>
              <label className="label" htmlFor={sinceId}>
                Since (Central)
              </label>
              <input
                id={sinceId}
                type="date"
                className="input"
                value={since}
                onChange={event => setSince(event.target.value)}
              />
            </div>
            {actor && (
              <Button variant="secondary" onClick={() => setActor(null)}>
                Clear actor: {actor.name}
              </Button>
            )}
            <Button
              variant="secondary"
              onClick={() => {
                setCursors([undefined]);
                setReload(value => value + 1);
              }}
              disabled={loading}
            >
              Refresh timeline
            </Button>
          </div>
          {loading && (
            <div className="flex gap-2 items-center">
              <Spinner size="sm" /> Loading events…
            </div>
          )}
          {loading && !data && !failed && <SkeletonText lines={3} />}
          {failed && (
            <ErrorState
              title="Timeline could not be refreshed."
              message={data ? 'Visible events are stale.' : 'History is unavailable.'}
              onRetry={() => setReload(value => value + 1)}
              retryLabel="Retry timeline"
            />
          )}
          {data && (
            <>
              <p className="text-xs text-slate-400">{data.coverage || coverageFallback}</p>
              {!loading && data.items.length === 0 && <EmptyState title="No recorded events match these filters." />}
              <ol className="space-y-3">
                {data.items.map(entry => (
                  <li
                    id={`${eventIdPrefix}${entry.id}`}
                    key={entry.id}
                    className="border-l-2 border-slate-600 pl-3 text-sm scroll-mt-20"
                  >
                    <div className="flex flex-wrap justify-between gap-1">
                      <strong>{entry.title}</strong>
                      <time dateTime={entry.occurred_at} className="text-slate-400">
                        {formatCentralDateTime(entry.occurred_at)} CT
                      </time>
                    </div>
                    {entry.detail && <p className="text-slate-300 whitespace-pre-wrap break-words">{entry.detail}</p>}
                    <div className="flex flex-wrap gap-x-2 text-xs mt-1">
                      {entry.actor_id && entry.actor_name ? (
                        <button
                          type="button"
                          className="text-fd-link underline"
                          onClick={() => setActor({ id: entry.actor_id!, name: entry.actor_name! })}
                        >
                          {entry.actor_name}
                        </button>
                      ) : (
                        <span className="text-slate-400">Actor unavailable</span>
                      )}
                      <span className="text-slate-400">
                        {entry.evidence === 'audit'
                          ? 'Audit evidence'
                          : entry.evidence === 'telemetry'
                            ? 'Supplemental event (best effort)'
                            : 'Business record'}{' '}
                        · {entry.id}
                      </span>
                      <Link className="text-fd-link underline" to={entry.source_url}>
                        {entry.source_label}
                      </Link>
                    </div>
                  </li>
                ))}
              </ol>
            </>
          )}
          <div className="flex flex-wrap items-center gap-3">
            <Button
              variant="secondary"
              disabled={loading || cursors.length === 1}
              onClick={() => setCursors(value => value.slice(0, -1))}
            >
              Newer events
            </Button>
            <span className="text-xs text-slate-400">Page {cursors.length}</span>
            <Button
              variant="secondary"
              disabled={loading || failed || !data?.next_cursor}
              onClick={() => {
                if (data?.next_cursor) setCursors(value => [...value, data.next_cursor!]);
              }}
            >
              Older events
            </Button>
          </div>
        </div>
      )}
    </section>
  );
}
