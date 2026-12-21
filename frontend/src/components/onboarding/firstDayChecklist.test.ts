import { shouldShowFirstDayChecklist } from './firstDayChecklist';

describe('shouldShowFirstDayChecklist', () => {
  it('shows operator cards on shop-floor homes only', () => {
    expect(shouldShowFirstDayChecklist('operator', '/shop-floor/operations')).toBe(true);
    expect(shouldShowFirstDayChecklist('operator', '/shop-floor')).toBe(true);
    expect(shouldShowFirstDayChecklist('operator', '/')).toBe(false);
  });

  it('shows manager and admin cards on action inbox and dashboard', () => {
    expect(shouldShowFirstDayChecklist('manager', '/action-inbox')).toBe(true);
    expect(shouldShowFirstDayChecklist('admin', '/')).toBe(true);
    expect(shouldShowFirstDayChecklist('manager', '/work-orders')).toBe(false);
  });

  it('shows quality and shipping cards on their role landings', () => {
    expect(shouldShowFirstDayChecklist('quality', '/quality')).toBe(true);
    expect(shouldShowFirstDayChecklist('shipping', '/warehouse')).toBe(true);
    expect(shouldShowFirstDayChecklist('quality', '/')).toBe(false);
    expect(shouldShowFirstDayChecklist('shipping', '/')).toBe(false);
    expect(shouldShowFirstDayChecklist('shipping', '/shipping')).toBe(false);
  });

  it('hides the card for roles without a checklist', () => {
    expect(shouldShowFirstDayChecklist('supervisor', '/action-inbox')).toBe(false);
    expect(shouldShowFirstDayChecklist('viewer', '/')).toBe(false);
  });
});
