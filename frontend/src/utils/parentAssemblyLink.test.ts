import { parentAssemblyWorkOrderOption } from './parentAssemblyLink';

describe('parentAssemblyWorkOrderOption', () => {
  it('labels a Miratech housing with work order, part, customer, and status', () => {
    expect(
      parentAssemblyWorkOrderOption({
        id: 82,
        work_order_number: 'WO-20261208-082',
        part_number: 'M3-80S-70S-30PF-J',
        part_name: 'M3-80S-70S-30PF-J-HSG',
        customer_name: 'Miratech',
        customer_po: 'PO-MIRA-4412',
        status: 'draft',
      })
    ).toEqual({
      value: '82',
      label: 'WO-20261208-082 — M3-80S-70S-30PF-J · M3-80S-70S-30PF-J-HSG (Miratech, Draft)',
      hint: 'PO-MIRA-4412',
    });
  });
});
