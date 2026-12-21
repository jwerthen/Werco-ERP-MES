import { unauthorizedGuidance } from './unauthorizedGuidance';

describe('unauthorizedGuidance', () => {
  it('names admin roles for Admin Settings', () => {
    const guidance = unauthorizedGuidance('/admin/settings', true);
    expect(guidance.requiredRoles).toEqual(['Platform Admin', 'Administrator']);
    expect(guidance.askWho).toMatch(/Administrator/);
  });

  it('names purchasing roles for MRP', () => {
    const guidance = unauthorizedGuidance('/mrp');
    expect(guidance.requiredRoles).toEqual(expect.arrayContaining(['Administrator', 'Manager', 'Supervisor']));
    expect(guidance.requiredRoles).not.toContain('Operator');
    expect(guidance.askWho).toMatch(/Manager or an Administrator/);
  });

  it('falls back when the refused path is unknown', () => {
    const guidance = unauthorizedGuidance(undefined);
    expect(guidance.requiredRoles).toEqual([]);
    expect(guidance.askWho).toMatch(/Manager or an Administrator/);
  });
});
