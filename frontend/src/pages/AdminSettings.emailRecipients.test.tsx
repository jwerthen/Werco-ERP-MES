import React from 'react';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import api from '../services/api';
import AdminSettings from './AdminSettings';
import { ToastProvider } from '../components/ui/Toast';
import type { EmailRecipientsSettings } from '../types/emailRecipients';

jest.mock('../services/api', () => ({
  __esModule: true,
  default: { getEmailRecipients: jest.fn(), updateEmailRecipients: jest.fn(), updateAndonAlwaysNotify: jest.fn() },
}));
const mockedApi = api as jest.Mocked<typeof api>;

const data: EmailRecipientsSettings = {
  users: [
    { id: 1, name: 'Avery Stone', email: 'avery@example.test', is_active: true, email_deliverable: true },
    { id: 2, name: 'Jordan Reyes', email: 'jordan@example.test', is_active: true, email_deliverable: true },
    { id: 3, name: 'Jordan Reyes Jr.', email: 'jordan.jr@example.test', is_active: true, email_deliverable: true },
    { id: 4, name: 'Another User', email: 'another@example.test', is_active: true, email_deliverable: true },
    { id: 5, name: 'Badge Only', email: 'badge@users.example.test', is_active: true, email_deliverable: false },
  ],
  andon_always_notify: {
    user_ids: [3],
    is_custom: false,
    missing_default_emails: [],
    default_emails: ['jmw@wercomfg.com'],
  },
  events: [
    {
      event_key: 'wo.completed',
      label: 'Work order completed',
      description: 'A work order reached completion.',
      category: 'Production',
      user_ids: [1, 2, 3],
      is_custom: false,
      missing_default_emails: [],
      audience_source: 'selected',
      reaches_user_ids: [1, 2, 3],
      depends_on_record: false,
      reaches_nobody: false,
    },
    {
      event_key: 'receipt.created',
      label: 'Material received',
      description: 'Material received against a purchase order.',
      category: 'Purchasing & Inventory',
      user_ids: [1, 2, 3],
      is_custom: false,
      missing_default_emails: [],
      audience_source: 'selected',
      reaches_user_ids: [1, 2, 3],
      depends_on_record: true,
      reaches_nobody: false,
    },
    {
      event_key: 'ncr.created',
      label: 'NCR created',
      description: 'A non-conformance report was created.',
      category: 'Quality',
      user_ids: null,
      is_custom: false,
      missing_default_emails: [],
      audience_source: 'automatic',
      reaches_user_ids: [],
      depends_on_record: false,
      reaches_nobody: true,
    },
  ],
};

function renderTab() {
  return render(
    <MemoryRouter initialEntries={['/admin/settings?tab=emails']}>
      <ToastProvider>
        <AdminSettings />
      </ToastProvider>
    </MemoryRouter>
  );
}

beforeEach(() => {
  jest.clearAllMocks();
  mockedApi.getEmailRecipients.mockResolvedValue(JSON.parse(JSON.stringify(data)));
  mockedApi.updateEmailRecipients.mockImplementation(async (key, ids) => ({
    ...data,
    events: data.events.map(event => (event.event_key === key ? { ...event, user_ids: ids, is_custom: true } : event)),
  }));
});

it('opens from Admin Settings and checks exactly the three requested recipients', async () => {
  renderTab();
  expect(await screen.findByLabelText('Email type')).toHaveValue('wo.completed');
  expect(screen.getAllByRole('checkbox', { checked: true, name: /^(?!Andon always notify)/ })).toHaveLength(3);
  expect(screen.getByRole('checkbox', { name: 'Avery Stone (avery@example.test)' })).toBeChecked();
  expect(screen.getByRole('checkbox', { name: 'Jordan Reyes (jordan@example.test)' })).toBeChecked();
  expect(screen.getByRole('checkbox', { name: 'Jordan Reyes Jr. (jordan.jr@example.test)' })).toBeChecked();
  expect(screen.getByRole('checkbox', { name: 'Another User (another@example.test)' })).not.toBeChecked();
  expect(screen.getByRole('checkbox', { name: 'Badge Only (badge@users.example.test)' })).toBeDisabled();
  expect(screen.getByRole('button', { name: 'Save recipients' })).toBeDisabled();
});

it('keeps unsaved selections separate for each email and saves only the current list', async () => {
  renderTab();
  await screen.findByLabelText('Email type');
  fireEvent.click(screen.getByRole('checkbox', { name: 'Another User (another@example.test)' }));
  fireEvent.change(screen.getByLabelText('Email type'), { target: { value: 'receipt.created' } });
  expect(screen.getByRole('checkbox', { name: 'Another User (another@example.test)' })).not.toBeChecked();
  fireEvent.click(screen.getByRole('checkbox', { name: 'Jordan Reyes Jr. (jordan.jr@example.test)' }));
  fireEvent.click(screen.getByRole('button', { name: 'Save recipients' }));
  await waitFor(() => expect(mockedApi.updateEmailRecipients).toHaveBeenCalledWith('receipt.created', [1, 2]));
  await waitFor(() => expect(screen.getByLabelText('Email type')).toBeEnabled());
  fireEvent.change(screen.getByLabelText('Email type'), { target: { value: 'wo.completed' } });
  expect(screen.getByRole('checkbox', { name: 'Another User (another@example.test)' })).toBeChecked();
});

it('supports disabling one email with an empty list', async () => {
  renderTab();
  await screen.findByLabelText('Email type');
  screen
    .getAllByRole('checkbox', { checked: true, name: /^(?!Andon always notify)/ })
    .forEach(checkbox => fireEvent.click(checkbox));
  expect(screen.getByText(/Nobody selected/)).toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: 'Save recipients' }));
  await waitFor(() => expect(mockedApi.updateEmailRecipients).toHaveBeenCalledWith('wo.completed', []));
});

it('retains selections on a save failure and allows retry', async () => {
  mockedApi.updateEmailRecipients.mockRejectedValueOnce(new Error('offline'));
  renderTab();
  await screen.findByLabelText('Email type');
  fireEvent.click(screen.getByRole('checkbox', { name: 'Another User (another@example.test)' }));
  fireEvent.click(screen.getByRole('button', { name: 'Save recipients' }));
  expect(await screen.findByRole('alert')).toHaveTextContent('Could not save email recipients');
  expect(screen.getByRole('checkbox', { name: 'Another User (another@example.test)' })).toBeChecked();
  fireEvent.click(screen.getByRole('button', { name: 'Save recipients' }));
  await waitFor(() => expect(mockedApi.updateEmailRecipients).toHaveBeenCalledTimes(2));
});

it('lets an admin replace an automatic audience with specific recipients', async () => {
  renderTab();
  await screen.findByLabelText('Email type');
  fireEvent.change(screen.getByLabelText('Email type'), { target: { value: 'ncr.created' } });
  fireEvent.click(screen.getByRole('button', { name: 'Choose specific recipients' }));
  fireEvent.click(screen.getByRole('checkbox', { name: 'Avery Stone (avery@example.test)' }));
  fireEvent.click(screen.getByRole('button', { name: 'Save recipients' }));
  await waitFor(() => expect(mockedApi.updateEmailRecipients).toHaveBeenCalledWith('ncr.created', [1]));
});

it('shows who each email reaches now and flags one that reaches nobody', async () => {
  renderTab();
  await screen.findByLabelText('Email type');
  const reach = screen.getByTestId('email-reach');
  expect(reach).toHaveTextContent('saved recipient list');
  expect(reach).toHaveTextContent('Avery Stone, Jordan Reyes, Jordan Reyes Jr.');
  expect(reach).not.toHaveTextContent('Reaches nobody');
  // The page-level summary names every email type that reaches nobody.
  expect(screen.getByText(/1 email type reaches nobody/)).toHaveTextContent('NCR created');
  expect(screen.getByRole('option', { name: 'NCR created (reaches nobody)' })).toBeInTheDocument();

  fireEvent.change(screen.getByLabelText('Email type'), { target: { value: 'receipt.created' } });
  expect(screen.getByTestId('email-reach')).toHaveTextContent('plus the record’s own people');

  fireEvent.change(screen.getByLabelText('Email type'), { target: { value: 'ncr.created' } });
  const nobody = screen.getByTestId('email-reach');
  expect(nobody).toHaveTextContent('Reaches nobody');
  expect(nobody).toHaveTextContent('chosen automatically by role and department');
  expect(nobody).toHaveTextContent('No one with a deliverable email address');
});

it('shows the Andon always-notify list and saves a change', async () => {
  mockedApi.updateAndonAlwaysNotify.mockResolvedValue({
    ...data,
    andon_always_notify: { ...data.andon_always_notify!, user_ids: [3, 4], is_custom: true },
  });
  renderTab();
  expect(await screen.findByTestId('andon-always-notify')).toHaveTextContent('Jordan Reyes Jr.');
  fireEvent.click(screen.getByRole('checkbox', { name: /Andon always notify Another User/ }));
  fireEvent.click(screen.getByRole('button', { name: 'Save Andon always notify' }));
  await waitFor(() => expect(mockedApi.updateAndonAlwaysNotify).toHaveBeenCalledWith([3, 4]));
});
