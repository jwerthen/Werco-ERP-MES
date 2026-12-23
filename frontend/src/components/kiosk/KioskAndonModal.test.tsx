import React from 'react';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import KioskAndonModal from './KioskAndonModal';

describe('KioskAndonModal', () => {
  it('raises on one category tap', async () => {
    const onCall = jest.fn();
    render(
      <KioskAndonModal
        workOrderNumber="WO-1"
        operationNumber={10}
        busy={false}
        online
        onCancel={jest.fn()}
        onCall={onCall}
      />
    );
    expect(screen.getByRole('heading', { name: /andon/i })).toBeInTheDocument();
    await userEvent.click(screen.getByRole('button', { name: /material/i }));
    expect(onCall).toHaveBeenCalledWith('material');
  });
});
