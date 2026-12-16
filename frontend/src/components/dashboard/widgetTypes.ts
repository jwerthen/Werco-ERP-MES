/**
 * Contracts for the dashboard's keyed source loader (`useDashboardSources`).
 *
 * The dashboard (`/`) is one fixed page, the same for every role. Each section reads one or
 * more sources; `GET /shop-floor/dashboard` is NOT a source — it is the page heartbeat and is
 * always fetched. See docs/DASHBOARD.md.
 */
import type { UserRole } from '../../types';
import type { Permission } from '../../utils/permissions';

/** Data sources the page's keyed loader can fetch (specs in `sources/index.ts`). */
export type DashboardSourceKey =
  | 'quality'
  | 'capacity'
  | 'wallboard'
  | 'workOrdersOverdue'
  | 'workOrdersHeldOrBlocked'
  | 'downtime'
  | 'deliveryKpis'
  | 'dueDates';

export interface SourceSpec<T = unknown> {
  /** Human label, e.g. 'Quality'. */
  label: string;
  /**
   * Fetch the data. Api methods take no AbortSignal; the loader's per-key sequence guard discards stale results.
   * `forced` is true for a user's manual refresh / retry. Wrap the api call (`() => api.x()`); never pass an api
   * method by reference.
   */
  fetch: (options?: { forced?: boolean }) => Promise<T>;
  /** Non-forced refreshes (30 s poll, WebSocket pushes) skip this key until it is this old. */
  minIntervalMs: number;
  /** A manual (forced) refresh still waits this long between fetches (expensive sources). */
  hardMinIntervalMs?: number;
  /** Keep the last result in a module-level cache (keyed by session scope) so the floor survives remounts of `/`. */
  cacheTtlMs?: number;
}

export interface SourceState<T = unknown> {
  data: T | null;
  /** 'Could not refresh' style message; data (if any) is the last verified value. */
  error: string | null;
  /** True until the first result (or failure) for a needed key. */
  loading: boolean;
  /**
   * HTTP 403: render "Not available for your role". No poll or manual refresh asks again while
   * the page keeps the source; a remount or a session change does.
   */
  forbidden: boolean;
  /** When `data` was last verified. */
  updatedAt: Date | null;
}

export const EMPTY_SOURCE_STATE: SourceState<never> = {
  data: null,
  error: null,
  loading: true,
  forbidden: false,
  updatedAt: null,
};

/**
 * What a section's eligibility check may consult. `can` is `usePermissions().can`
 * (platform_admin passes every permission, mirroring the backend); `hasRole` mirrors a
 * backend `require_role([...])` list, superuser and platform_admin included.
 */
export interface WidgetEligibilityContext {
  can: (permission: Permission) => boolean;
  hasRole: (roles: UserRole[]) => boolean;
  isAdmin: boolean;
}
