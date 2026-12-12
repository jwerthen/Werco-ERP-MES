import { act, renderHook, waitFor } from '@testing-library/react';
import api from '../services/api';
import { MY_SUGGESTIONS_POLL_MS, useMySuggestions } from './useMySuggestions';
import type { MySuggestionsResponse } from '../types/partChange';

jest.mock('../services/api', () => ({
  __esModule: true,
  default: { getMyChangeSuggestions: jest.fn() },
}));

const mockedGet = (api as unknown as { getMyChangeSuggestions: jest.Mock }).getMyChangeSuggestions;

const LIST = (label: string): MySuggestionsResponse => ({
  items: [{ id: 1, label, status: 'open', part_number: 'ZZ-100-TEST-A' }],
  open_count: 3,
  new_response_count: 1,
  server_time: '2026-12-11T15:00:00Z',
});

describe('useMySuggestions', () => {
  beforeEach(() => {
    jest.useFakeTimers();
    mockedGet.mockReset();
  });
  afterEach(() => jest.useRealTimers());

  it('fetches on sign-in and every 60 s; counts come from the server', async () => {
    mockedGet.mockResolvedValue(LIST('CL-0001'));
    const { result } = renderHook(() => useMySuggestions({ sessionKey: '1:3', enabled: true }));
    await waitFor(() => expect(result.current.loaded).toBe(true));
    expect(result.current.openCount).toBe(3);
    expect(result.current.newResponseCount).toBe(1);
    expect(mockedGet).toHaveBeenCalledTimes(1);
    await act(async () => {
      jest.advanceTimersByTime(MY_SUGGESTIONS_POLL_MS);
    });
    expect(mockedGet).toHaveBeenCalledTimes(2);
  });

  it('does not poll while paused or disabled', async () => {
    mockedGet.mockResolvedValue(LIST('CL-0001'));
    renderHook(() => useMySuggestions({ sessionKey: '1:3', enabled: true, paused: true }));
    renderHook(() => useMySuggestions({ sessionKey: '1:3', enabled: false }));
    await act(async () => {
      jest.advanceTimersByTime(MY_SUGGESTIONS_POLL_MS * 2);
    });
    expect(mockedGet).not.toHaveBeenCalled();
  });

  it('keeps the last list on an error', async () => {
    mockedGet.mockResolvedValueOnce(LIST('CL-0001')).mockRejectedValueOnce(new Error('down'));
    const { result } = renderHook(() => useMySuggestions({ sessionKey: '1:3', enabled: true }));
    await waitFor(() => expect(result.current.items).toHaveLength(1));
    await act(async () => {
      jest.advanceTimersByTime(MY_SUGGESTIONS_POLL_MS);
    });
    expect(mockedGet).toHaveBeenCalledTimes(2);
    expect(result.current.items[0].label).toBe('CL-0001');
  });

  it('treats an undefined answer (automock) as an empty list', async () => {
    mockedGet.mockResolvedValue(undefined);
    const { result } = renderHook(() => useMySuggestions({ sessionKey: '1:3', enabled: true }));
    await waitFor(() => expect(result.current.loaded).toBe(true));
    expect(result.current.items).toEqual([]);
    expect(result.current.openCount).toBe(0);
  });

  it('clears on a user change and drops a late answer for the previous user', async () => {
    let resolveFirst: (v: MySuggestionsResponse) => void = () => undefined;
    mockedGet
      .mockImplementationOnce(() => new Promise<MySuggestionsResponse>((r) => (resolveFirst = r)))
      .mockResolvedValueOnce(LIST('CL-0002'));
    const { result, rerender } = renderHook(
      ({ key }) => useMySuggestions({ sessionKey: key, enabled: true }),
      { initialProps: { key: '1:3' } }
    );
    rerender({ key: '1:4' });
    await waitFor(() => expect(result.current.items[0]?.label).toBe('CL-0002'));
    await act(async () => {
      resolveFirst(LIST('CL-0001'));
    });
    expect(result.current.items[0].label).toBe('CL-0002');
  });
});
