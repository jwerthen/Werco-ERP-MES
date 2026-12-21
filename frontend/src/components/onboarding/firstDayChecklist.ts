/** Role home paths where the first-day / first-shift card is shown. */

export const FIRST_DAY_CHECKLIST_ROLES = ['operator', 'manager', 'admin', 'quality', 'shipping'] as const;

export type FirstDayChecklistRole = (typeof FIRST_DAY_CHECKLIST_ROLES)[number];

const HOME_PATHS: Record<FirstDayChecklistRole, readonly string[]> = {
  operator: ['/shop-floor/operations', '/shop-floor'],
  manager: ['/', '/action-inbox'],
  admin: ['/', '/action-inbox'],
  // Quality and Shipping currently land on `/`. W2.2 will add role landings;
  // retarget these paths then rather than inventing those pages here.
  quality: ['/'],
  shipping: ['/'],
};

export function isFirstDayChecklistRole(role: string | null | undefined): role is FirstDayChecklistRole {
  return !!role && (FIRST_DAY_CHECKLIST_ROLES as readonly string[]).includes(role);
}

export function shouldShowFirstDayChecklist(role: string | null | undefined, pathname: string): boolean {
  if (!isFirstDayChecklistRole(role)) return false;
  return HOME_PATHS[role].includes(pathname);
}

export interface FirstDayChecklistItem {
  id: string;
  label: string;
  href: string;
  completed: boolean;
}

export interface FirstDayChecklistState {
  available: boolean;
  company_id: number;
  version: number;
  role: string | null;
  title: string | null;
  items: FirstDayChecklistItem[];
  dismissed: boolean;
  updated_at: string | null;
  can_edit: boolean;
}
