/**
 * useClockPrompts — answer state behind the clock-prompt banner.
 *
 * Pins: non-optimistic (nothing changes until the server accepts), one request per entry at a
 * time, the server's detail on failure, and the two ways a still-working hide ends — the server
 * stops sending the prompt (forgotten, so a later one shows), or the server's hold
 * (`prompts_resume_at`, capped; two minutes without one) runs out while it is still sent.
 * An "I already stopped" answer never hides the strip: it is stamped at once so the banner
 * acknowledges it.
 */
import { act, renderHook, waitFor } from '@testing-library/react';
import {
  ANSWERED_PROMPT_HIDE_MS,
  MAX_STILL_WORKING_HIDE_MS,
  clockPromptErrorDetail,
  stillWorkingHideMs,
  useClockPrompts,
} from './useClockPrompts';
import type { ClockPrompt } from '../types/laborAi';

const prompt = (id: number): ClockPrompt => ({
  kind: 'past_shift_end',
  severity: 'warning',
  time_entry_id: id,
  operation_id: 900,
  clock_in: '2026-11-20T13:05:00Z',
  work_order_number: 'WO-1042',
  unit_number: null,
  operation_number: '20',
  operation_name: 'Bend',
  work_center_id: 4,
  work_center_name: 'Press Brake',
  elapsed_minutes: 545,
  shift_end: '2026-11-20T21:30:00Z',
  expected_minutes: null,
  superseded_by: null,
  stale: false,
  still_working_confirmed_at: null,
  operator_stopped_confirmed_at: null,
  auto_close_at: null,
  can_answer: true,
});

describe('useClockPrompts', () => {
  it('hides an entry only after the server accepts, and reports refusals verbatim', async () => {
    let resolve: () => void = () => undefined;
    const answer = jest.fn(
      () =>
        new Promise(r => {
          resolve = () => r({});
        })
    );
    const onError = jest.fn();
    const { result } = renderHook(() => useClockPrompts({ prompts: [prompt(1), prompt(2)], answer, onError }));

    let first: Promise<boolean> = Promise.resolve(false);
    act(() => {
      first = result.current.answer(1, 'still_working');
    });
    expect(result.current.isPending(1)).toBe(true);
    expect(result.current.prompts).toHaveLength(2);
    // A second tap while one is in flight is ignored.
    await act(async () => {
      expect(await result.current.answer(1, 'stopped')).toBe(false);
    });
    expect(answer).toHaveBeenCalledTimes(1);

    await act(async () => {
      resolve();
      await first;
    });
    expect(result.current.prompts.map(p => p.time_entry_id)).toEqual([2]);
    expect(result.current.isPending(1)).toBe(false);

    answer.mockImplementationOnce(() =>
      Promise.reject({ response: { status: 409, data: { detail: 'This clock is already closed.' } } })
    );
    await act(async () => {
      await result.current.answer(2, 'stopped');
    });
    expect(onError).toHaveBeenCalledWith('This clock is already closed.');
    expect(result.current.prompts.map(p => p.time_entry_id)).toEqual([2]);
  });

  it('forgets the hide when the server stops sending the prompt', async () => {
    const answer = jest.fn().mockResolvedValue({});
    let prompts: ClockPrompt[] = [prompt(1)];
    const { result, rerender } = renderHook(() => useClockPrompts({ prompts, answer }));
    await act(async () => {
      await result.current.answer(1, 'still_working');
    });
    expect(result.current.prompts).toHaveLength(0);
    prompts = [];
    rerender();
    prompts = [prompt(1)];
    rerender();
    await waitFor(() => expect(result.current.prompts).toHaveLength(1));
  });

  it('brings a still-sent prompt back after two minutes', async () => {
    jest.useFakeTimers();
    try {
      let now = 1_000_000;
      const answer = jest.fn().mockResolvedValue({});
      const { result } = renderHook(() => useClockPrompts({ prompts: [prompt(1)], answer, now: () => now }));
      await act(async () => {
        await result.current.answer(1, 'still_working');
      });
      expect(result.current.prompts).toHaveLength(0);
      now += ANSWERED_PROMPT_HIDE_MS + 1;
      await act(async () => {
        jest.advanceTimersByTime(ANSWERED_PROMPT_HIDE_MS + 100);
      });
      expect(result.current.prompts).toHaveLength(1);
    } finally {
      jest.useRealTimers();
    }
  });

  it('hides a still-working entry for the server hold, not a fixed two minutes', async () => {
    jest.useFakeTimers();
    try {
      let now = 5_000_000;
      const answer = jest.fn().mockResolvedValue({
        time_entry_id: 1,
        answer: 'still_working',
        answered_at: '2026-11-20T22:00:00Z',
        prompts_resume_at: '2026-11-20T23:00:00Z',
      });
      const { result } = renderHook(() => useClockPrompts({ prompts: [prompt(1)], answer, now: () => now }));
      await act(async () => {
        await result.current.answer(1, 'still_working');
      });
      expect(result.current.prompts).toHaveLength(0);
      // Past the old two-minute window: still hidden (the hold is an hour).
      now += ANSWERED_PROMPT_HIDE_MS + 60_000;
      await act(async () => {
        jest.advanceTimersByTime(ANSWERED_PROMPT_HIDE_MS + 60_000);
      });
      expect(result.current.prompts).toHaveLength(0);
      now = 5_000_000 + 60 * 60 * 1000 + 1;
      await act(async () => {
        jest.advanceTimersByTime(60 * 60 * 1000);
      });
      expect(result.current.prompts).toHaveLength(1);
    } finally {
      jest.useRealTimers();
    }
  });

  it('reads the hold from the response, capped, with a two-minute fallback', () => {
    expect(stillWorkingHideMs({ answered_at: '2026-11-20T22:00:00Z', prompts_resume_at: '2026-11-20T23:30:00Z' })).toBe(
      90 * 60 * 1000
    );
    // Measured answer-to-resume, so a skewed tablet clock does not matter; a wild value is capped.
    expect(stillWorkingHideMs({ answered_at: '2026-11-20T22:00:00Z', prompts_resume_at: '2026-11-25T22:00:00Z' })).toBe(
      MAX_STILL_WORKING_HIDE_MS
    );
    expect(stillWorkingHideMs({ answered_at: '2026-11-20T22:00:00Z', prompts_resume_at: null })).toBe(
      ANSWERED_PROMPT_HIDE_MS
    );
    expect(stillWorkingHideMs({ answered_at: '2026-11-20T22:00:00Z', prompts_resume_at: '2026-11-20T21:00:00Z' })).toBe(
      ANSWERED_PROMPT_HIDE_MS
    );
    expect(stillWorkingHideMs(undefined)).toBe(ANSWERED_PROMPT_HIDE_MS);
  });

  it('keeps a stopped entry on screen, stamped with the server answer time', async () => {
    const answer = jest.fn().mockResolvedValue({
      time_entry_id: 1,
      answer: 'stopped',
      answered_at: '2026-11-20T22:05:00Z',
      prompts_resume_at: null,
    });
    let prompts: ClockPrompt[] = [{ ...prompt(1), stale: true }];
    const { result, rerender } = renderHook(() => useClockPrompts({ prompts, answer }));
    await act(async () => {
      await result.current.answer(1, 'stopped');
    });
    expect(result.current.prompts).toHaveLength(1);
    expect(result.current.prompts[0].operator_stopped_confirmed_at).toBe('2026-11-20T22:05:00Z');

    // The next poll agrees: the server's own value is shown.
    prompts = [{ ...prompt(1), stale: true, operator_stopped_confirmed_at: '2026-11-20T22:05:00Z' }];
    rerender();
    expect(result.current.prompts[0].operator_stopped_confirmed_at).toBe('2026-11-20T22:05:00Z');

    // A later still-working answer hides it again and drops the local stamp.
    answer.mockResolvedValueOnce({});
    prompts = [{ ...prompt(1), stale: true }];
    rerender();
    await act(async () => {
      await result.current.answer(1, 'still_working');
    });
    expect(result.current.prompts).toHaveLength(0);
  });

  it('reads a kiosk client error detail', () => {
    expect(clockPromptErrorDetail({ detail: 'Only a job clock can be answered.' })).toBe(
      'Only a job clock can be answered.'
    );
    expect(clockPromptErrorDetail(new Error(''))).toBe('Could not save your answer. Try again.');
  });
});
