import { act, renderHook } from '@testing-library/react';
import { BELOW_DESKTOP_QUERY, useMediaQuery } from './useMediaQuery';

/** A controllable matchMedia: each query has its own answer; `set` fires 'change' like a browser. */
function installMatchMedia(initial: Record<string, boolean>) {
  const original = window.matchMedia;
  const answers = { ...initial };
  const listeners = new Map<string, Set<EventListener>>();
  window.matchMedia = (media: string): MediaQueryList => ({
    get matches() {
      return Boolean(answers[media]);
    },
    media,
    onchange: null,
    addListener: () => undefined,
    removeListener: () => undefined,
    addEventListener: (_type: string, listener: EventListenerOrEventListenerObject) => {
      if (typeof listener !== 'function') return;
      if (!listeners.has(media)) listeners.set(media, new Set());
      listeners.get(media)?.add(listener);
    },
    removeEventListener: (_type: string, listener: EventListenerOrEventListenerObject) => {
      if (typeof listener === 'function') listeners.get(media)?.delete(listener);
    },
    dispatchEvent: () => true,
  });
  return {
    listenerCount: (media: string) => listeners.get(media)?.size ?? 0,
    set(media: string, next: boolean) {
      answers[media] = next;
      Array.from(listeners.get(media) ?? []).forEach(listener => listener(new Event('change')));
    },
    restore() {
      window.matchMedia = original;
    },
  };
}

describe('useMediaQuery', () => {
  let media: ReturnType<typeof installMatchMedia>;
  afterEach(() => media.restore());

  it('answers on the first render, so no frame shows the other layout', () => {
    media = installMatchMedia({ [BELOW_DESKTOP_QUERY]: true });
    const seen: boolean[] = [];
    renderHook(() => {
      const matches = useMediaQuery(BELOW_DESKTOP_QUERY);
      seen.push(matches);
      return matches;
    });
    expect(seen[0]).toBe(true);
  });

  it('follows resize / rotation live and stops listening on unmount', () => {
    media = installMatchMedia({ [BELOW_DESKTOP_QUERY]: false });
    const { result, unmount } = renderHook(() => useMediaQuery(BELOW_DESKTOP_QUERY));
    expect(result.current).toBe(false);
    act(() => media.set(BELOW_DESKTOP_QUERY, true));
    expect(result.current).toBe(true);
    expect(media.listenerCount(BELOW_DESKTOP_QUERY)).toBe(1);
    unmount();
    expect(media.listenerCount(BELOW_DESKTOP_QUERY)).toBe(0);
  });

  it('re-subscribes when the query itself changes', () => {
    media = installMatchMedia({ '(max-width: 767px)': true, [BELOW_DESKTOP_QUERY]: false });
    const { result, rerender } = renderHook(({ query }) => useMediaQuery(query), {
      initialProps: { query: '(max-width: 767px)' },
    });
    expect(result.current).toBe(true);
    rerender({ query: BELOW_DESKTOP_QUERY });
    expect(result.current).toBe(false);
    expect(media.listenerCount('(max-width: 767px)')).toBe(0);
    expect(media.listenerCount(BELOW_DESKTOP_QUERY)).toBe(1);
  });
});
