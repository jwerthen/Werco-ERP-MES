import { useEffect, useState } from 'react';

/**
 * Below the `lg` breakpoint (1024px) — where `Layout.tsx` switches to the mobile
 * nav. `.98` so a 1024px viewport is desktop, matching Tailwind's `lg:` min-width.
 */
export const BELOW_DESKTOP_QUERY = '(max-width: 1023.98px)';

/**
 * True while `query` matches, tracking rotation / resize live.
 *
 * Use it to render ONE layout or the other rather than both behind CSS `hidden`
 * classes: jsdom ignores CSS, so rendering both duplicates every control (and any
 * element id) under test. `setupTests.ts` stubs `matchMedia` to `matches: false`, so
 * write the query so that `false` is the layout the existing tests expect.
 *
 * The query is read during the first render (no flash of the other layout) and once
 * more when the effect subscribes, so a change landing in between is not missed.
 */
export function useMediaQuery(query: string): boolean {
  const [matches, setMatches] = useState(() => window.matchMedia(query).matches);
  useEffect(() => {
    const list = window.matchMedia(query);
    const update = () => setMatches(list.matches);
    update();
    list.addEventListener('change', update);
    return () => list.removeEventListener('change', update);
  }, [query]);
  return matches;
}
