import { useMediaQuery } from './useMediaQuery';

/** Match the application's md breakpoint, including rotation while working. */
export function usePhoneLayout() {
  return useMediaQuery('(max-width: 767px)');
}
