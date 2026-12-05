/**
 * useClockPrompts — the answer state behind `ClockPromptBanner`.
 *
 * Takes the prompts the screen already polls (`clock_prompts` on my-active-job) and the
 * screen's own answer function (desk: `api.answerClockPrompt`; kiosk / crew:
 * `kioskStationClient.answerClockPrompt` with the badge token), and returns:
 *   - `prompts`: what to show — the polled list minus entries answered in the last two
 *     minutes. An answered entry stays hidden until the server stops sending a prompt for it
 *     (then the hide is forgotten, so a later prompt shows again) or two minutes pass (the
 *     poll may simply not have caught up, and a prompt the server still sends must not stay
 *     hidden for good);
 *   - `answer(timeEntryId, answer)`: non-optimistic — nothing hides until the server accepts;
 *     a second tap on the same entry while one is in flight is ignored;
 *   - `isPending(timeEntryId)`: per-entry in-flight state for the buttons.
 *
 * Errors go to `onError` with the server's detail: the kiosks have their own toast systems,
 * so the screen decides how to show it.
 */
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { apiErrorDetail } from '../utils/apiError';
import type { ClockPrompt, ClockPromptAnswerResponse, ClockPromptAnswerValue } from '../types/laborAi';

/** How long an answered entry stays hidden while the server still sends its prompt. */
export const ANSWERED_PROMPT_HIDE_MS = 2 * 60 * 1000;

export type ClockPromptAnswerFn = (
  timeEntryId: number,
  answer: ClockPromptAnswerValue
) => Promise<ClockPromptAnswerResponse | unknown>;

export interface UseClockPromptsOptions {
  prompts: ReadonlyArray<ClockPrompt> | null | undefined;
  answer: ClockPromptAnswerFn;
  onError?: (detail: string) => void;
  /** After the server accepted an answer (e.g. to refresh the poll). */
  onAnswered?: (timeEntryId: number, answer: ClockPromptAnswerValue) => void;
  /** Injected clock for tests. */
  now?: () => number;
}

export interface UseClockPromptsResult {
  prompts: ClockPrompt[];
  answer: (timeEntryId: number, answer: ClockPromptAnswerValue) => Promise<boolean>;
  isPending: (timeEntryId: number) => boolean;
}

/** The server's detail from an Axios error or a `KioskApiError` (which carries `detail`). */
export function clockPromptErrorDetail(err: unknown): string {
  const detail = (err as { detail?: unknown } | null | undefined)?.detail;
  if (typeof detail === 'string' && detail.trim()) return detail;
  return apiErrorDetail(err, 'Could not save your answer. Try again.');
}

const EMPTY: ReadonlyArray<ClockPrompt> = [];

export function useClockPrompts({
  prompts,
  answer,
  onError,
  onAnswered,
  now = Date.now,
}: UseClockPromptsOptions): UseClockPromptsResult {
  const polled = prompts ?? EMPTY;
  const [pending, setPending] = useState<ReadonlySet<number>>(() => new Set());
  const pendingRef = useRef<Set<number>>(new Set());
  /** time_entry_id → when it was answered. */
  const [hidden, setHidden] = useState<ReadonlyMap<number, number>>(() => new Map());
  const [, setTick] = useState(0);

  const answerRef = useRef(answer);
  const onErrorRef = useRef(onError);
  const onAnsweredRef = useRef(onAnswered);
  useEffect(() => {
    answerRef.current = answer;
    onErrorRef.current = onError;
    onAnsweredRef.current = onAnswered;
  });

  // Forget the hide for an entry the server no longer prompts about.
  useEffect(() => {
    setHidden(current => {
      if (current.size === 0) return current;
      const stillPrompted = new Set(polled.map(p => p.time_entry_id).filter((id): id is number => id != null));
      let changed = false;
      const next = new Map<number, number>();
      current.forEach((at, id) => {
        if (stillPrompted.has(id)) next.set(id, at);
        else changed = true;
      });
      return changed ? next : current;
    });
  }, [polled]);

  // Re-render when the earliest hide expires, so a still-sent prompt comes back.
  useEffect(() => {
    if (hidden.size === 0) return undefined;
    const earliest = Math.min(...Array.from(hidden.values()));
    const wait = Math.max(0, earliest + ANSWERED_PROMPT_HIDE_MS - now());
    const timer = setTimeout(() => {
      setHidden(current => {
        const cutoff = now() - ANSWERED_PROMPT_HIDE_MS;
        const next = new Map<number, number>();
        current.forEach((at, id) => {
          if (at > cutoff) next.set(id, at);
        });
        return next.size === current.size ? current : next;
      });
      setTick(value => value + 1);
    }, wait + 50);
    return () => clearTimeout(timer);
  }, [hidden, now]);

  const visible = useMemo(() => {
    if (hidden.size === 0) return [...polled];
    const cutoff = now() - ANSWERED_PROMPT_HIDE_MS;
    return polled.filter(prompt => {
      if (prompt.time_entry_id == null) return true;
      const at = hidden.get(prompt.time_entry_id);
      return at === undefined || at <= cutoff;
    });
  }, [polled, hidden, now]);

  const answerPrompt = useCallback(
    async (timeEntryId: number, value: ClockPromptAnswerValue): Promise<boolean> => {
      if (pendingRef.current.has(timeEntryId)) return false;
      pendingRef.current.add(timeEntryId);
      setPending(new Set(pendingRef.current));
      try {
        await answerRef.current(timeEntryId, value);
        setHidden(current => {
          const next = new Map(current);
          next.set(timeEntryId, now());
          return next;
        });
        onAnsweredRef.current?.(timeEntryId, value);
        return true;
      } catch (err) {
        onErrorRef.current?.(clockPromptErrorDetail(err));
        return false;
      } finally {
        pendingRef.current.delete(timeEntryId);
        setPending(new Set(pendingRef.current));
      }
    },
    [now]
  );

  const isPending = useCallback((timeEntryId: number) => pending.has(timeEntryId), [pending]);

  return { prompts: visible, answer: answerPrompt, isPending };
}

export default useClockPrompts;
