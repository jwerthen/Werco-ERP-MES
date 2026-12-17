/**
 * Supplier Scorecards is reachable for the quality role (lead decision L2: the ASL's owner is
 * Purchasing / Quality). Quality reads every tab and keeps the ASL tab's own write controls, but
 * the scorecard and audit writes are Admin / Manager server-side
 * (`supplier_scorecards.py` require_role([ADMIN, MANAGER])), so it is offered no button that is a
 * guaranteed 403.
 */
import React from 'react';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import api from '../services/api';
import SupplierScorecards from './SupplierScorecards';

jest.mock('../services/api', () => ({
  __esModule: true,
  default: {
    getSupplierScorecardsDashboard: jest.fn(),
    getSupplierScorecards: jest.fn(),
    getSupplierAudits: jest.fn(),
    getVendors: jest.fn(),
    getVendorsReevaluationDue: jest.fn(),
  },
}));
const mockUser: { value: { id: number; role: string; is_superuser?: boolean } | null } = { value: null };
jest.mock('../context/AuthContext', () => ({ useAuth: () => ({ user: mockUser.value }) }));
const mockedApi = api as jest.Mocked<typeof api>;

const renderAs = (role: string, path = '/supplier-scorecards') => {
  mockUser.value = { id: 1, role };
  return render(
    <MemoryRouter initialEntries={[path]}>
      <SupplierScorecards />
    </MemoryRouter>
  );
};

beforeEach(() => {
  jest.clearAllMocks();
  mockedApi.getSupplierScorecardsDashboard.mockResolvedValue({});
  mockedApi.getSupplierScorecards.mockResolvedValue([]);
  mockedApi.getSupplierAudits.mockResolvedValue([]);
  mockedApi.getVendors.mockResolvedValue([
    { id: 1, code: 'VND-001', name: 'Cinder-Forge', is_approved: true, approval_status: 'approved' },
  ]);
  mockedApi.getVendorsReevaluationDue.mockResolvedValue([]);
});

afterEach(() => {
  mockUser.value = null;
});

test('quality reads the page and gets no scorecard or audit write button', async () => {
  renderAs('quality');
  expect(await screen.findAllByText('No scorecards found')).not.toHaveLength(0);
  expect(screen.queryByRole('button', { name: /New Scorecard/ })).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole('tab', { name: 'Audits' }));
  expect(await screen.findAllByText('No audits found')).not.toHaveLength(0);
  expect(screen.queryByRole('button', { name: /New Audit/ })).not.toBeInTheDocument();
  expect(mockedApi.getSupplierScorecardsDashboard).toHaveBeenCalled();
});

test('quality keeps the ASL tab and its Update approval control', async () => {
  renderAs('quality', '/supplier-scorecards?tab=asl');
  expect(await screen.findAllByRole('button', { name: /Update approval for Cinder-Forge/ })).not.toHaveLength(0);
  expect(screen.getAllByRole('button', { name: /Import ASL/ })).not.toHaveLength(0);
  expect(mockedApi.getVendors).toHaveBeenCalled();
});

test('exception tiles stay neutral until the dashboard load succeeds', async () => {
  let resolveDash: (value: unknown) => void = () => undefined;
  mockedApi.getSupplierScorecardsDashboard.mockReturnValue(
    new Promise(resolve => {
      resolveDash = resolve;
    })
  );
  renderAs('admin');

  const atRisk = screen.getByText('At-Risk Suppliers').closest('.card') as HTMLElement;
  const due = screen.getByText('Audits Due Soon').closest('.card') as HTMLElement;
  expect(atRisk.querySelector('svg')).toHaveClass('text-fd-mute');
  expect(atRisk.querySelector('.stat-value')).toHaveTextContent('—');
  expect(atRisk.querySelector('.stat-value')).not.toHaveClass('text-fd-green');
  expect(due.querySelector('.stat-value')).not.toHaveClass('text-fd-amber');

  resolveDash({ total_rated: 1, average_score: 90, at_risk_count: 0, audits_due_soon: 2 });

  await waitFor(() => {
    expect(screen.getByText('Audits Due Soon').closest('.card')?.querySelector('.stat-value')).toHaveClass(
      'text-fd-amber'
    );
  });
  expect(screen.getByText('At-Risk Suppliers').closest('.card')?.querySelector('.stat-value')).toHaveClass(
    'text-fd-green'
  );
});

test('a failed dashboard load does not paint exception tiles green', async () => {
  mockedApi.getSupplierScorecardsDashboard.mockRejectedValue(new Error('down'));
  mockedApi.getSupplierScorecards.mockRejectedValue(new Error('down'));
  mockedApi.getSupplierAudits.mockRejectedValue(new Error('down'));
  renderAs('admin');

  expect(await screen.findByText("Couldn't load this data.")).toBeInTheDocument();
  const atRisk = screen.getByText('At-Risk Suppliers').closest('.card') as HTMLElement;
  const due = screen.getByText('Audits Due Soon').closest('.card') as HTMLElement;
  expect(atRisk.querySelector('svg')).toHaveClass('text-fd-mute');
  expect(due.querySelector('svg')).toHaveClass('text-fd-mute');
  expect(atRisk.querySelector('.stat-value')).toHaveTextContent('—');
  expect(due.querySelector('.stat-value')).toHaveTextContent('—');
  expect(atRisk.querySelector('.stat-value')).not.toHaveClass('text-fd-green');
  expect(due.querySelector('.stat-value')).not.toHaveClass('text-fd-green');
});

test.each(['admin', 'manager'])('%s still gets the scorecard and audit write buttons', async role => {
  renderAs(role);
  expect(await screen.findAllByRole('button', { name: /New Scorecard/ })).not.toHaveLength(0);
  fireEvent.click(screen.getByRole('tab', { name: 'Audits' }));
  expect(await screen.findAllByRole('button', { name: /New Audit/ })).not.toHaveLength(0);
});
