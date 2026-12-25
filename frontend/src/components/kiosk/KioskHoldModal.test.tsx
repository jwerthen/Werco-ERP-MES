import React from 'react';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import KioskHoldModal from './KioskHoldModal';

function renderModal(onConfirm = jest.fn()) {
  render(
    <KioskHoldModal
      workOrderNumber="WO-1"
      operationNumber={10}
      busy={false}
      online
      onCancel={jest.fn()}
      onConfirm={onConfirm}
    />
  );
  return onConfirm;
}

describe('KioskHoldModal', () => {
  it('defaults Machine Down to paging lead and Jon, and Other to hold only', async () => {
    const onConfirm = renderModal();
    expect(screen.getByRole('heading', { name: /hold \/ need help/i })).toBeInTheDocument();
    expect(screen.queryByText(/andon/i)).not.toBeInTheDocument();

    await userEvent.click(screen.getByRole('button', { name: 'Machine Down' }));
    expect(screen.getByTestId('kiosk-hold-page')).toHaveAttribute('aria-pressed', 'true');
    expect(screen.getByTestId('kiosk-hold-footer')).toHaveTextContent(/paged immediately/i);

    await userEvent.click(screen.getByRole('button', { name: 'Other' }));
    expect(screen.getByTestId('kiosk-hold-only')).toHaveAttribute('aria-pressed', 'true');
    expect(screen.getByTestId('kiosk-hold-footer')).toHaveTextContent(/will not be paged immediately/i);

    await userEvent.click(screen.getByTestId('kiosk-hold-page'));
    expect(screen.getByTestId('kiosk-hold-page')).toHaveAttribute('aria-pressed', 'true');
    await userEvent.click(screen.getByTestId('kiosk-hold-confirm'));
    expect(onConfirm).toHaveBeenCalledWith({ reason: 'other', note: '', pageLeadAndJon: true });
  });
});
