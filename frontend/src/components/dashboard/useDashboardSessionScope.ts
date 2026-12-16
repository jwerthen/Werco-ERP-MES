/**
 * The session scope the dashboard's keyed source loader is keyed by: user, active company,
 * read-only flag and token scope/type (`getHankSessionScope()`). A change clears every
 * source's state, floors and module cache, so the page never shows one session's data
 * under another.
 */
import { useEffect, useState } from 'react';
import { getHankSessionScope, subscribeHankSession } from '../ai/hankSession';

/** The session scope string; re-renders when a token change alters it. */
export function useDashboardSessionScope(): string | null {
  const [scope, setScope] = useState<string | null>(() => getHankSessionScope());
  useEffect(() => {
    // Re-read once on mount (the token may have rotated between render and effect).
    setScope(getHankSessionScope());
    return subscribeHankSession(() => setScope(getHankSessionScope()));
  }, []);
  return scope;
}
