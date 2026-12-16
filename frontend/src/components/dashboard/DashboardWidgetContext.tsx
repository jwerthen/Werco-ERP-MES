/**
 * What every dashboard section reads. The page provides it; sections never call the api
 * module directly for their data, so each one is testable with a provider and no api
 * mocks (see `renderWithDashboardContext` in `src/test-utils/dashboardWidgets.tsx`).
 */
import React, { createContext, useContext } from 'react';
import { EMPTY_SOURCE_STATE, type DashboardSourceKey, type SourceState } from './widgetTypes';

export interface DashboardWidgetEnv {
  /** Data per source key. A needed key with no entry yet reads as loading. */
  sources: Partial<Record<DashboardSourceKey, SourceState>>;
  /** True when the viewer may open `href` — the exact predicate PrivateRoute enforces. */
  canOpen: (href: string) => boolean;
  /** Whether the viewer is offered `key` at all (`sourceEligibility.ts`); an ineligible source is never fetched. */
  isEligible: (key: DashboardSourceKey) => boolean;
  /** Ticks every 30 s; use for elapsed-time displays. */
  nowMs: number;
  /** Ask the page to refresh. `forced` = a user action (bypasses refresh floors, not hard minimums). */
  refresh: (forced: boolean) => void;
}

const defaultEnv: DashboardWidgetEnv = {
  sources: {},
  canOpen: () => false,
  isEligible: () => true,
  nowMs: 0,
  refresh: () => undefined,
};

const DashboardWidgetContext = createContext<DashboardWidgetEnv>(defaultEnv);

export function DashboardWidgetProvider({ value, children }: { value: DashboardWidgetEnv; children: React.ReactNode }) {
  return <DashboardWidgetContext.Provider value={value}>{children}</DashboardWidgetContext.Provider>;
}

export function useDashboardWidgetEnv(): DashboardWidgetEnv {
  return useContext(DashboardWidgetContext);
}

/** The state of one source. Reads as loading until the loader has a result for it. */
export function useDashboardSource<T>(key: DashboardSourceKey): SourceState<T> {
  const { sources } = useContext(DashboardWidgetContext);
  return (sources[key] as SourceState<T> | undefined) ?? (EMPTY_SOURCE_STATE as SourceState<T>);
}

/** A source plus whether the viewer is offered it (an ineligible source reads like a 403). */
export function useSectionSource<T>(key: DashboardSourceKey): { state: SourceState<T>; notAvailable: boolean } {
  const { isEligible } = useContext(DashboardWidgetContext);
  const state = useDashboardSource<T>(key);
  const notAvailable = !isEligible(key);
  return { state, notAvailable };
}

/** The data of a source the viewer is offered and was not refused; null otherwise. */
export function sourceData<T>(source: { state: SourceState<T>; notAvailable: boolean }): T | null {
  return source.notAvailable || source.state.forbidden ? null : source.state.data;
}
