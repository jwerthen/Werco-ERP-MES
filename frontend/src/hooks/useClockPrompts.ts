/**
 * useClockPrompts — the answer state behind `ClockPromptBanner`.
 *
 * Takes the prompts the screen already polls (`clock_prompts` on my-active-job) and the
 * screen's own answer function (desk: `api.answerClockPrompt`; kiosk / crew:
 * `kioskStationClient.answerClockPrompt` with the badge token), and returns:
 *   - `prompts`: what to show. Two local overlays sit on the polled list until the next poll
 *     agrees with them:
 *       * "Still working" hides the entry for the server's own hold — the answer response's
 *         `prompts_resume_at` (measured from its `answered_at`, so a skewed tablet clock
 *         does not stretch or shrink it), capped at `MAX_STILL_WORKING_HIDE_MS`; a response
 *         without one falls back to `ANSWERED_PROMPT_HIDE_MS`. The hide is forgotten as soon
 *         as the server stops sending a prompt for that entry (it suppresses still-working
 *         entries itself), so a later prompt shows again; and it ends when the hold does, so
 *         a prompt the server still sends never stays hidden for good.
 *       * "I already stopped" does NOT hide the strip — the server keeps sending the prompt
 *         with `operator_stopped_confirmed_at` so the screen can acknowledge the answer. The
 *         hook stamps that field on the shown prompt at once (from the response's
 *         `answered_at`), so the acknowledgement appears without waiting for a poll — the
 *         crew station's badge sheet never re-polls.
 *   - `answer(timeEntryId, answer)`: non-optimistic — nothing changes until the server
 *     accepts; a second tap on the same entry while one is in flight is ignored;
 *   - `isPending(timeEntryId)`: per-entry in-flight state for the buttons.
 *
 * Errors go to `onError` with the server's detail: the kiosks have their own toast systems,
 * so the screen decides how to show it.
 */
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { apiErrorDetail } from '../utils/apiError';
import type { ClockPrompt, ClockPromptAnswerResponse, ClockPromptAnswerValue } from '../types/laborAi';

/** The hide after a "still working" answer whose response carried no usable `prompts_resume_at`. */
export const ANSWERED_PROMPT_HIDE_MS = 2 * 60 * 1000;

/**
 * The longest a "still working" answer hides its prompt locally: the server's maximum
 * still-working hold (480 minutes). A response claiming more is read as this.
 */
export const MAX_STILL_WORKING_HIDE_MS = 8 * 60 * 60 * 1000;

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

const parseInstant = (value: unknown): number => (typeof value === 'string' && value ? Date.parse(value) : Number.NaN);

/**
 * How long a "still working" answer hides its prompt, from the answer response: the server's
 * hold (`prompts_resume_at − answered_at`), capped at `MAX_STILL_WORKING_HIDE_MS`; the
 * two-minute fallback when the response carries no usable hold.
 */
export function stillWorkingHideMs(response: unknown): number {
  const body = (response ?? {}) as Partial<ClockPromptAnswerResponse>;
  const resume = parseInstant(body.prompts_resume_at);
  const answered = parseInstant(body.answered_at);
  if (!Number.isFinite(resume) || !Number.isFinite(answered)) return ANSWERED_PROMPT_HIDE_MS;
  const hold = resume - answered;
  if (hold <= 0) return ANSWERED_PROMPT_HIDE_MS;
  return Math.min(hold, MAX_STILL_WORKING_HIDE_MS);
}

/** The instant the server recorded a "stopped" answer, else now (UTC ISO). */
function stoppedAt(response: unknown, nowMs: number): string {
  const answeredAt = (response as Partial<ClockPromptAnswerResponse> | null | undefined)?.answered_at;
  if (Number.isFinite(parseInstant(answeredAt))) return answeredAt as string;
  return new Date(nowMs).toISOString();
}

const EMPTY: ReadonlyArray<ClockPrompt> = [];

function withoutKey<V>(map: ReadonlyMap<number, V>, key: number): ReadonlyMap<number, V> {
  if (!map.has(key)) return map;
  const next = new Map(map);
  next.delete(key);
  return next;
}

/** Keep only the entries the server still prompts about. */
function keepPrompted<V>(map: ReadonlyMap<number, V>, prompted: ReadonlySet<number>): ReadonlyMap<number, V> {
  if (map.size === 0) return map;
  let changed = false;
  const next = new Map<number, V>();
  map.forEach((value, id) => {
    if (prompted.has(id)) next.set(id, value);
    else changed = true;
  });
  return changed ? next : map;
}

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
  /** time_entry_id → hidden until (ms, local clock). "Still working" answers only. */
  const [hidden, setHidden] = useState<ReadonlyMap<number, number>>(() => new Map());
  /** time_entry_id → when the server recorded "I already stopped" (UTC ISO). */
  const [stopped, setStopped] = useState<ReadonlyMap<number, string>>(() => new Map());
  const [, setTick] = useState(0);

  const answerRef = useRef(answer);
  const onErrorRef = useRef(onError);
  const onAnsweredRef = useRef(onAnswered);
  useEffect(() => {
    answerRef.current = answer;
    onErrorRef.current = onError;
    onAnsweredRef.current = onAnswered;
  });

  // Forget both overlays for an entry the server no longer prompts about.
  useEffect(() => {
    const prompted = new Set(polled.map(p => p.time_entry_id).filter((id): id is number => id != null));
    setHidden(current => keepPrompted(current, prompted));
    setStopped(current => keepPrompted(current, prompted));
  }, [polled]);

  // Re-render when the earliest hide expires, so a still-sent prompt comes back.
  useEffect(() => {
    if (hidden.size === 0) return undefined;
    const earliest = Math.min(...Array.from(hidden.values()));
    const wait = Math.max(0, earliest - now());
    const timer = setTimeout(() => {
      setHidden(current => {
        const at = now();
        const next = new Map<number, number>();
        current.forEach((until, id) => {
          if (until > at) next.set(id, until);
        });
        return next.size === current.size ? current : next;
      });
      setTick(value => value + 1);
    }, wait + 50);
    return () => clearTimeout(timer);
  }, [hidden, now]);

  const visible = useMemo(() => {
    if (hidden.size === 0 && stopped.size === 0) return [...polled];
    const at = now();
    const shown: ClockPrompt[] = [];
    polled.forEach(prompt => {
      const id = prompt.time_entry_id;
      if (id == null) {
        shown.push(prompt);
        return;
      }
      const until = hidden.get(id);
      if (until !== undefined && until > at) return;
      const localStop = stopped.get(id);
      const serverStop = parseInstant(prompt.operator_stopped_confirmed_at);
      if (localStop && !(Number.isFinite(serverStop) && serverStop >= parseInstant(localStop))) {
        shown.push({ ...prompt, operator_stopped_confirmed_at: localStop });
      } else {
        shown.push(prompt);
      }
    });
    return shown;
  }, [polled, hidden, stopped, now]);

  const answerPrompt = useCallback(
    async (timeEntryId: number, value: ClockPromptAnswerValue): Promise<boolean> => {
      if (pendingRef.current.has(timeEntryId)) return false;
      pendingRef.current.add(timeEntryId);
      setPending(new Set(pendingRef.current));
      try {
        const response = await answerRef.current(timeEntryId, value);
        if (value === 'still_working') {
          const until = now() + stillWorkingHideMs(response);
          setHidden(current => new Map(current).set(timeEntryId, until));
          setStopped(current => withoutKey(current, timeEntryId));
        } else {
          const at = stoppedAt(response, now());
          setStopped(current => new Map(current).set(timeEntryId, at));
          setHidden(current => withoutKey(current, timeEntryId));
        }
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
