import React from 'react';
import { fireEvent, render, screen, within } from '@testing-library/react';
import type { WorkOrderOperation } from '../../types';
import { WorkOrderJumpSearch } from './WorkOrderJumpSearch';

const operations = [
  {
    id: 11,
    sequence: 10,
    operation_number: 'Nest 1',
    name: 'Laser Cut - Housing-A',
    status: 'ready',
    laser_nest: {
      id: 501,
      nest_name: 'Housing-A',
      cnc_number: '4101',
      cnc_file_name: 'Housing-A.nc',
      planned_runs: 8,
      completed_runs: 0,
      remaining_runs: 8,
      parts: [{ part_id: 9, part_number: 'PN-HOUSING' }],
    },
  },
  {
    id: 12,
    sequence: 20,
    operation_number: 'Nest 2',
    name: 'Laser Cut - Bracket-L',
    status: 'ready',
    laser_nest: {
      id: 502,
      nest_name: 'Bracket-L',
      cnc_number: '4102',
      planned_runs: 4,
      completed_runs: 0,
      remaining_runs: 4,
    },
  },
] as WorkOrderOperation[];

describe('WorkOrderJumpSearch', () => {
  it('narrows matches as the user types and jumps on click', () => {
    const onJump = jest.fn();
    render(<WorkOrderJumpSearch operations={operations} nestJob onJump={onJump} />);
    const input = screen.getByLabelText('Find a nest or operation');
    fireEvent.change(input, { target: { value: 'Bracket' } });
    const matches = screen.getByRole('list', { name: 'Matching nests and operations' });
    expect(within(matches).getByRole('button', { name: /4102/ })).toBeInTheDocument();
    expect(within(matches).queryByRole('button', { name: /4101/ })).not.toBeInTheDocument();
    fireEvent.click(within(matches).getByRole('button', { name: /4102/ }));
    expect(onJump).toHaveBeenCalledWith(expect.objectContaining({ nestId: 502, operationId: 12 }));
    expect(input).toHaveValue('Bracket');
    expect(screen.queryByRole('list', { name: 'Matching nests and operations' })).not.toBeInTheDocument();
  });

  it('Enter jumps to the first match and Esc clears', () => {
    const onJump = jest.fn();
    const onClearHighlight = jest.fn();
    render(
      <WorkOrderJumpSearch operations={operations} nestJob onJump={onJump} onClearHighlight={onClearHighlight} />
    );
    const input = screen.getByLabelText('Find a nest or operation');
    fireEvent.change(input, { target: { value: '41' } });
    fireEvent.keyDown(input, { key: 'Enter' });
    expect(onJump).toHaveBeenCalledWith(expect.objectContaining({ nestId: 501 }));
    fireEvent.keyDown(input, { key: 'Escape' });
    expect(input).toHaveValue('');
    expect(onClearHighlight).toHaveBeenCalled();
    expect(screen.queryByRole('list', { name: 'Matching nests and operations' })).not.toBeInTheDocument();
  });

  it('Esc clears after a match click moves focus off the input', () => {
    const onJump = jest.fn();
    const onClearHighlight = jest.fn();
    render(
      <WorkOrderJumpSearch operations={operations} nestJob onJump={onJump} onClearHighlight={onClearHighlight} />
    );
    const input = screen.getByLabelText('Find a nest or operation');
    fireEvent.change(input, { target: { value: 'Bracket' } });
    fireEvent.click(
      within(screen.getByRole('list', { name: 'Matching nests and operations' })).getByRole('button', { name: /4102/ })
    );
    input.blur();
    fireEvent.keyDown(window, { key: 'Escape' });
    expect(input).toHaveValue('');
    expect(onClearHighlight).toHaveBeenCalled();
  });

  it('Esc still clears when a closed Hank dialog stays mounted', () => {
    const closedHank = document.createElement('aside');
    closedHank.setAttribute('role', 'dialog');
    closedHank.setAttribute('aria-label', 'Hank');
    closedHank.setAttribute('aria-hidden', 'true');
    closedHank.hidden = true;
    closedHank.style.display = 'none';
    document.body.appendChild(closedHank);

    try {
      const onClearHighlight = jest.fn();
      render(
        <WorkOrderJumpSearch operations={operations} nestJob onJump={jest.fn()} onClearHighlight={onClearHighlight} />
      );
      const input = screen.getByLabelText('Find a nest or operation');
      fireEvent.change(input, { target: { value: 'Bracket' } });
      input.blur();
      fireEvent.keyDown(window, { key: 'Escape' });
      expect(input).toHaveValue('');
      expect(onClearHighlight).toHaveBeenCalled();
    } finally {
      closedHank.remove();
    }
  });

  it('leaves Escape to a shown dialog instead of clearing the search', () => {
    const openDialog = document.createElement('div');
    openDialog.setAttribute('role', 'dialog');
    openDialog.setAttribute('aria-label', 'Hank');
    document.body.appendChild(openDialog);

    try {
      const onClearHighlight = jest.fn();
      render(
        <WorkOrderJumpSearch operations={operations} nestJob onJump={jest.fn()} onClearHighlight={onClearHighlight} />
      );
      const input = screen.getByLabelText('Find a nest or operation');
      fireEvent.change(input, { target: { value: 'Bracket' } });
      input.blur();
      fireEvent.keyDown(window, { key: 'Escape' });
      expect(input).toHaveValue('Bracket');
      expect(onClearHighlight).not.toHaveBeenCalled();
    } finally {
      openDialog.remove();
    }
  });

  it('clears the highlight if a shown dialog lets the search field empty itself', () => {
    const openDialog = document.createElement('div');
    openDialog.setAttribute('role', 'dialog');
    openDialog.setAttribute('aria-label', 'Hank');
    document.body.appendChild(openDialog);

    try {
      const onClearHighlight = jest.fn();
      render(
        <WorkOrderJumpSearch operations={operations} nestJob onJump={jest.fn()} onClearHighlight={onClearHighlight} />
      );
      const input = screen.getByLabelText('Find a nest or operation');
      fireEvent.change(input, { target: { value: 'Bracket' } });
      const escape = fireEvent.keyDown(input, { key: 'Escape' });
      expect(escape).toBe(true);
      expect(input).toHaveValue('Bracket');
      expect(onClearHighlight).not.toHaveBeenCalled();

      fireEvent.change(input, { target: { value: '' } });
      expect(input).toHaveValue('');
      expect(onClearHighlight).toHaveBeenCalled();
    } finally {
      openDialog.remove();
    }
  });

  it('finds a nest by part number', () => {
    render(<WorkOrderJumpSearch operations={operations} nestJob onJump={jest.fn()} />);
    fireEvent.change(screen.getByLabelText('Find a nest or operation'), { target: { value: 'PN-HOUSING' } });
    const matches = screen.getByRole('list', { name: 'Matching nests and operations' });
    expect(within(matches).getByRole('button', { name: /4101/ })).toBeInTheDocument();
    expect(within(matches).queryByRole('button', { name: /4102/ })).not.toBeInTheDocument();
  });
});
