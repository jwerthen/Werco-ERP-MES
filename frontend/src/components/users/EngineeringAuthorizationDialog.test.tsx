/**
 * EngineeringAuthorizationDialog + EngineeringAuthorizationCell, in isolation from the Users page.
 *
 *   - the cell: "Via role" for Admin / Manager / platform admin with no Grant, but a grant left
 *     over from before a promotion still offers Revoke; a grantor outside the loaded list reads
 *     as their user id;
 *   - the dialog is non-optimistic: while the PUT is in flight Cancel is disabled and Escape does
 *     not close it, so a pending server decision cannot be dismissed half-way;
 *   - the reason is trimmed and the form resets when the dialog opens on another person.
 */
import React from 'react';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import api from '../../services/api';
import { ToastProvider } from '../ui';
import EngineeringAuthorizationDialog, {
  EngineeringAuthorizationCell,
  engineeringAuthorizationGrant,
  type EngineeringAuthorizationUser,
} from './EngineeringAuthorizationDialog';
import type { User } from '../../types';

jest.mock('../../services/api', () => ({
  __esModule: true,
  default: { updateEngineeringAuthorization: jest.fn() },
}));

const mockedApi = api as jest.Mocked<typeof api>;

const OPERATOR: EngineeringAuthorizationUser = {
  id: 7,
  first_name: 'Lee',
  last_name: 'Park',
  role: 'operator',
  engineering_authorized: false,
};
const OTHER: EngineeringAuthorizationUser = { ...OPERATOR, id: 8, first_name: 'Kim', last_name: 'Ortiz' };

const userResponse = (u: EngineeringAuthorizationUser): User => ({
  id: u.id,
  email: `user${u.id}@example.test`,
  employee_id: `E${u.id}`,
  first_name: u.first_name,
  last_name: u.last_name,
  role: 'operator',
  is_active: true,
  is_superuser: false,
  version: 1,
  created_at: '2026-01-01T00:00:00Z',
  updated_at: '2026-01-01T00:00:00Z',
  engineering_authorized: !u.engineering_authorized,
});

beforeEach(() => {
  jest.clearAllMocks();
});

describe('EngineeringAuthorizationCell', () => {
  it.each(['admin', 'manager', 'platform_admin'])('a %s row reads "Via role" and offers no Grant', role => {
    render(<EngineeringAuthorizationCell user={{ ...OPERATOR, role }} onManage={jest.fn()} />);
    expect(screen.getByText('Via role')).toBeInTheDocument();
    expect(screen.queryByRole('button')).not.toBeInTheDocument();
  });

  it('a grant left over on a promoted Manager can still be revoked', () => {
    const onManage = jest.fn();
    const manager = { ...OPERATOR, role: 'manager', engineering_authorized: true };
    render(<EngineeringAuthorizationCell user={manager} onManage={onManage} />);
    expect(screen.getByText('Granted')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Revoke engineering authorization for Lee Park' }));
    expect(onManage).toHaveBeenCalledWith(manager);
  });

  it('a non-engineering role without the grant is offered Grant', () => {
    render(<EngineeringAuthorizationCell user={OPERATOR} onManage={jest.fn()} />);
    expect(screen.getByText('Not granted')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Grant engineering authorization for Lee Park' })).toBeInTheDocument();
  });

  it('a grantor outside the loaded list reads as their user id', () => {
    const granted = { ...OPERATOR, engineering_authorized: true, engineering_authorized_by: 404 };
    expect(engineeringAuthorizationGrant(granted, () => undefined).by).toBe('user #404');
    expect(engineeringAuthorizationGrant(granted).at).toBeNull();
  });
});

describe('EngineeringAuthorizationDialog', () => {
  const renderDialog = (user: EngineeringAuthorizationUser | null, onClose = jest.fn(), onChanged = jest.fn()) =>
    render(
      <ToastProvider>
        <EngineeringAuthorizationDialog user={user} onClose={onClose} onChanged={onChanged} />
      </ToastProvider>
    );

  it('renders nothing while closed', () => {
    renderDialog(null);
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  });

  it('cannot be cancelled or escaped while the change is pending', async () => {
    let resolve!: (u: User) => void;
    mockedApi.updateEngineeringAuthorization.mockReturnValue(new Promise<User>(r => (resolve = r)));
    const onClose = jest.fn();
    const onChanged = jest.fn();
    renderDialog(OPERATOR, onClose, onChanged);
    const dialog = screen.getByRole('dialog', { name: /Engineering authorization — Lee Park/ });

    fireEvent.change(within(dialog).getByLabelText(/Reason for granting/), { target: { value: '  Drawing owner  ' } });
    fireEvent.click(within(dialog).getByRole('button', { name: 'Grant engineering' }));
    await waitFor(() =>
      expect(mockedApi.updateEngineeringAuthorization).toHaveBeenCalledWith(7, {
        engineering_authorized: true,
        reason: 'Drawing owner',
      })
    );

    expect(within(dialog).getByRole('button', { name: 'Cancel' })).toBeDisabled();
    fireEvent.click(within(dialog).getByRole('button', { name: 'Cancel' }));
    fireEvent.keyDown(window, { key: 'Escape' });
    fireEvent.keyDown(document, { key: 'Escape' });
    expect(onClose).not.toHaveBeenCalled();
    expect(onChanged).not.toHaveBeenCalled();

    await act(async () => resolve(userResponse(OPERATOR)));
    await waitFor(() => expect(onClose).toHaveBeenCalledTimes(1));
    expect(onChanged).toHaveBeenCalledTimes(1);
  });

  it('a blank reason (whitespace only) is refused without a request', async () => {
    renderDialog(OPERATOR);
    const dialog = screen.getByRole('dialog');
    fireEvent.change(within(dialog).getByLabelText(/Reason for granting/), { target: { value: '   ' } });
    fireEvent.click(within(dialog).getByRole('button', { name: 'Grant engineering' }));
    expect(await within(dialog).findByText(/Give a reason/)).toBeInTheDocument();
    expect(mockedApi.updateEngineeringAuthorization).not.toHaveBeenCalled();
  });

  it('the form resets when it opens on another person', () => {
    const { rerender } = renderDialog(OPERATOR);
    fireEvent.change(screen.getByLabelText(/Reason for granting/), { target: { value: 'Typed for Lee' } });
    rerender(
      <ToastProvider>
        <EngineeringAuthorizationDialog user={OTHER} onClose={jest.fn()} onChanged={jest.fn()} />
      </ToastProvider>
    );
    expect(screen.getByRole('dialog', { name: /Kim Ortiz/ })).toBeInTheDocument();
    expect(screen.getByLabelText(/Reason for granting/)).toHaveValue('');
  });
});
