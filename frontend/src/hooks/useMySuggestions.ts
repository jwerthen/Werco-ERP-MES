import { useCallback, useEffect, useRef, useState } from 'react';
import api from '../services/api';
import type { MySuggestionItem, MySuggestionsResponse } from '../types/partChange';

/** How often /kiosk re-reads the operator's own suggestions. */
export const MY_SUGGESTIONS_POLL_MS = 60_000;

export interface MySuggestionsState {
  items: MySuggestionItem[];
  openCount: number;
  newResponseCount: number;
  /** True once a read for THIS session has answered. */
  loaded: boolean;
}

export const EMPTY_MY_SUGGESTIONS: MySuggestionsState = {
  items: [],
  openCount: 0,
  newResponseCount: 0,
  loaded: false,
};

function toState(res: MySuggestionsResponse | null | undefined): MySuggestionsState {
  const items = Array.isArray(res?.items) ? res!.items! : [];
  const count = (value: number | null | undefined, fallback: number) =>
    typeof value === 'number' && Number.isFinite(value) ? value : fallback;
  return {
    items,
    openCount: count(
      res?.open_count,
      items.filter((it) => it.status === 'open' || it.status === 'under_review' || it.status === 'approved').length
    ),
    newResponseCount: count(res?.new_response_count, items.filter((it) => it.has_new_response).length),
    loaded: true,
  };
}

interface UseMySuggestionsOptions {
  /** `${company}:${user}` — the identity a list belongs to. A change clears the list at once. */
  sessionKey: string;
  /** Signed in and ready. Off ⇒ no request. */
  enabled: boolean;
  /** Paused (e.g. behind the full-screen doc viewer): no polling, last list kept. */
  paused?: boolean;
}

/**
 * The /kiosk operator's own floor suggestions (Unit Change Log PR 8): fetched on sign-in, then
 * every 60 s, paused while `paused`.
 *
 * Fail-soft by construction. The queue poll owns the Online/Offline chip, so an error here keeps
 * the last-known list and never touches it; an older API mock (or an older client bundle) that
 * lacks `getMyChangeSuggestions` renders nothing, and an automocked call that resolves `undefined`
 * reads as an empty list.
 *
 * An answer is dropped when the session it was asked for is no longer the signed-in one, so one
 * operator's list can never land on the next operator's screen on a shared tablet.
 */
export function useMySuggestions({ sessionKey, enabled, paused = false }: UseMySuggestionsOptions) {
  const [state, setState] = useState<MySuggestionsState>(EMPTY_MY_SUGGESTIONS);
  const sessionRef = useRef(sessionKey);
  sessionRef.current = sessionKey;

  // A different person (or signed out): the previous list goes immediately.
  useEffect(() => {
    setState(EMPTY_MY_SUGGESTIONS);
  }, [sessionKey]);

  const refetch = useCallback(async () => {
    if (!enabled) return;
    const fetcher = (api as Partial<typeof api>).getMyChangeSuggestions;
    if (typeof fetcher !== 'function') return;
    const askedFor = sessionKey;
    try {
      const res = await fetcher.call(api);
      if (sessionRef.current !== askedFor) return;
      setState(toState(res));
    } catch {
      // Keep the last-known list; the queue poll reports connectivity.
    }
  }, [enabled, sessionKey]);

  useEffect(() => {
    if (!enabled || paused) return undefined;
    if (typeof (api as Partial<typeof api>).getMyChangeSuggestions !== 'function') return undefined;
    void refetch();
    const interval = window.setInterval(() => void refetch(), MY_SUGGESTIONS_POLL_MS);
    return () => window.clearInterval(interval);
  }, [enabled, paused, refetch]);

  return { ...state, refetch };
}
