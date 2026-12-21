import React, { useCallback, useEffect, useRef, useState } from 'react';
import { Link, useLocation } from 'react-router-dom';
import { useAuth } from '../../context/AuthContext';
import { useCompany } from '../../context/CompanyContext';
import { usePermissions } from '../../hooks/usePermissions';
import api from '../../services/api';
import { isKioskMode } from '../../utils/kiosk';
import { canAccessPath } from '../../utils/routeAccess';
import {
  shouldShowFirstDayChecklist,
  type FirstDayChecklistState,
} from './firstDayChecklist';

export default function FirstDayChecklistCard() {
  const { user } = useAuth();
  const { currentCompany } = useCompany();
  const { can } = usePermissions();
  const location = useLocation();
  const kiosk = isKioskMode(location.pathname, location.search);
  const visibleHome = shouldShowFirstDayChecklist(user?.role, location.pathname);
  const [state, setState] = useState<FirstDayChecklistState | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const loadSeq = useRef(0);

  const load = useCallback(
    async (options?: { preserveError?: boolean }) => {
      const seq = ++loadSeq.current;
      if (!visibleHome) {
        setState(null);
        return;
      }
      try {
        const next = kiosk ? await api.getKioskFirstShiftChecklist() : await api.getFirstDayChecklist();
        if (seq !== loadSeq.current) return;
        setState(next);
        if (!options?.preserveError) setError(null);
      } catch {
        if (seq !== loadSeq.current) return;
        setError(current => (options?.preserveError && current ? current : 'Could not load your checklist.'));
      }
    },
    [kiosk, visibleHome]
  );

  useEffect(() => {
    setState(null);
    setError(null);
    void load();
    return () => {
      loadSeq.current += 1;
    };
  }, [load, user?.id, currentCompany?.id]);

  const persist = async (completedIds: string[], dismissed: boolean) => {
    if (!state?.can_edit) return;
    const seq = loadSeq.current;
    setSaving(true);
    try {
      const payload = {
        expected_company_id: state.company_id,
        expected_version: state.version,
        completed_item_ids: completedIds,
        dismissed,
      };
      const next = kiosk
        ? await api.saveKioskFirstShiftChecklist(payload)
        : await api.saveFirstDayChecklist(payload);
      if (seq !== loadSeq.current) return;
      setState(next);
      setError(null);
    } catch {
      if (seq !== loadSeq.current) return;
      setError('Could not save checklist progress.');
      await load({ preserveError: true });
    } finally {
      setSaving(false);
    }
  };

  if (!visibleHome) return null;

  if (!state) {
    if (!error) return null;
    return (
      <section
        className="mb-4 rounded-sm border border-fd-line bg-fd-panel p-3"
        aria-labelledby="first-day-checklist-title"
        data-testid="first-day-checklist"
      >
        <h2 id="first-day-checklist-title" className="text-sm font-semibold text-fd-ink">
          Checklist
        </h2>
        <p className="mt-2 text-sm text-fd-amber" role="status">
          {error}
        </p>
      </section>
    );
  }

  if (!state.available || state.dismissed) return null;

  const completedIds = state.items.filter(item => item.completed).map(item => item.id);
  const doneCount = completedIds.length;

  return (
    <section
      className="mb-4 rounded-sm border border-fd-line bg-fd-panel p-3"
      aria-labelledby="first-day-checklist-title"
      data-testid="first-day-checklist"
    >
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div>
          <h2 id="first-day-checklist-title" className="text-sm font-semibold text-fd-ink">
            {state.title}
          </h2>
          <p className="mt-0.5 font-mono text-[10px] uppercase tracking-[0.14em] text-fd-mute">
            {doneCount} of {state.items.length} done
          </p>
        </div>
        <button
          type="button"
          className="btn-ghost btn-sm"
          onClick={() => void persist(completedIds, true)}
          disabled={!state.can_edit || saving}
        >
          Dismiss
        </button>
      </div>
      {error && (
        <p className="mt-2 text-sm text-fd-amber" role="status">
          {error}
        </p>
      )}
      <ul className="mt-3 space-y-2">
        {state.items.map(item => {
          const allowed = canAccessPath(item.href, can);
          return (
            <li key={item.id} className="flex items-start gap-2">
              <input
                id={`first-day-${item.id}`}
                type="checkbox"
                className="mt-1 h-4 w-4"
                checked={item.completed}
                disabled={!state.can_edit || saving}
                onChange={() => {
                  const next = item.completed
                    ? completedIds.filter(id => id !== item.id)
                    : [...completedIds, item.id];
                  void persist(next, false);
                }}
              />
              <label htmlFor={`first-day-${item.id}`} className="min-w-0 text-sm text-fd-body">
                {allowed ? (
                  <Link to={item.href} className="text-fd-blue hover:underline">
                    {item.label}
                  </Link>
                ) : (
                  <span>{item.label}</span>
                )}
              </label>
            </li>
          );
        })}
      </ul>
    </section>
  );
}
