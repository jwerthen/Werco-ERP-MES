import React from 'react';
import { fireEvent, render, screen, within } from '@testing-library/react';
import { MemoryRouter, useLocation } from 'react-router-dom';
import LaserNestCutList from './LaserNestCutList';
import { nestEntry } from '../../test-utils/laserNestFixtures';
import type { LaserNestEntry } from './laserNestRemaining';

function SearchProbe() {
  const location = useLocation();
  return <div data-testid="search">{location.search}</div>;
}

function renderList(entries: LaserNestEntry[], initialEntry = '/work-orders/42') {
  const onViewPdf = jest.fn();
  const renderActions = jest.fn((entry: LaserNestEntry) => <button type="button">Edit {entry.nest.cnc_number}</button>);
  render(
    <MemoryRouter initialEntries={[initialEntry]}>
      <LaserNestCutList entries={entries} onViewPdf={onViewPdf} renderActions={renderActions} />
      <SearchProbe />
    </MemoryRouter>
  );
  return { onViewPdf, renderActions };
}

const rowIds = () =>
  Array.from(document.querySelectorAll<HTMLElement>('[data-testid^="nest-row-"]')).map(el =>
    Number(el.id.replace('nest-', ''))
  );

function fixture() {
  const held = nestEntry('on_hold', { cnc_number: 'H1', planned_runs: 9, has_document: true });
  const ready = nestEntry('ready', { cnc_number: 'R1', planned_runs: 3, has_document: false });
  const pending = nestEntry('pending', { cnc_number: 'P1', planned_runs: 6, has_document: true, material: '304 SS' });
  const cutting = nestEntry('in_progress', {
    cnc_number: 'C1',
    planned_runs: 4,
    completed_runs: 1,
    has_document: true,
  });
  const done = nestEntry('complete', { cnc_number: 'D1', planned_runs: 5, completed_runs: 5, has_document: true });
  const done2 = nestEntry('skipped', { cnc_number: 'D2', planned_runs: 2, completed_runs: 0 });
  return { held, ready, pending, cutting, done, done2, all: [held, ready, done, pending, cutting, done2] };
}

beforeEach(() => {
  window.location.hash = '';
});

describe('LaserNestCutList', () => {
  it('lists open nests in cutting / queued / held order and folds the finished ones', () => {
    const f = fixture();
    renderList(f.all);
    expect(rowIds()).toEqual([f.cutting.nest.id, f.pending.nest.id, f.ready.nest.id, f.held.nest.id]);
    expect(within(screen.getByTestId(`nest-left-${f.cutting.nest.id}`)).getByText('3')).toBeInTheDocument();
    expect(screen.getByText('1 of 4 runs')).toBeInTheDocument();

    const fold = screen.getByRole('button', { name: '2 finished nests · 5 runs cut' });
    expect(fold).toHaveAttribute('aria-expanded', 'false');
    fireEvent.click(fold);
    expect(fold).toHaveAttribute('aria-expanded', 'true');
    expect(rowIds()).toEqual(expect.arrayContaining([f.done.nest.id, f.done2.nest.id]));
  });

  it('filters with chips kept in the URL', () => {
    const f = fixture();
    renderList(f.all);
    expect(screen.getByRole('button', { name: 'Left to cut (4)' })).toHaveAttribute('aria-pressed', 'true');

    fireEvent.click(screen.getByRole('button', { name: 'On hold (1)' }));
    expect(screen.getByTestId('search')).toHaveTextContent('?nests=held');
    expect(rowIds()).toEqual([f.held.nest.id]);

    fireEvent.click(screen.getByRole('button', { name: 'All (6)' }));
    expect(screen.getByTestId('search')).toHaveTextContent('?nests=all');
    expect(rowIds()).toHaveLength(6);
    expect(screen.queryByRole('button', { name: /finished nests/ })).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'Left to cut (4)' }));
    expect(screen.getByTestId('search')).toHaveTextContent(/^$/);
  });

  it('reads the filter and the sheet grouping from the URL', () => {
    const f = fixture();
    renderList(f.all, '/work-orders/42?nests=held&nestGroup=sheet');
    expect(screen.getByRole('button', { name: 'On hold (1)' })).toHaveAttribute('aria-pressed', 'true');
    expect(screen.getByRole('button', { name: 'By sheet' })).toHaveAttribute('aria-pressed', 'true');
    expect(screen.getByRole('region', { name: 'Sheet A36 · 0.250 · 120 x 60' })).toBeInTheDocument();
  });

  it('groups rows under sheet headers, most runs left first', () => {
    const f = fixture();
    renderList(f.all);
    fireEvent.click(screen.getByRole('button', { name: 'By sheet' }));
    expect(screen.getByTestId('search')).toHaveTextContent('?nestGroup=sheet');
    const regions = screen.getAllByRole('region');
    expect(regions.map(r => r.getAttribute('aria-label'))).toEqual([
      'Sheet A36 · 0.250 · 120 x 60',
      'Sheet 304 SS · 0.250 · 120 x 60',
    ]);
    expect(within(regions[0]).getByText('15 runs left')).toBeInTheDocument();
    expect(within(regions[1]).getByText('6 runs left')).toBeInTheDocument();
  });

  it('opens the PDF from the row in one tap, and shows "No PDF" without one', () => {
    const f = fixture();
    const { onViewPdf } = renderList(f.all);
    const button = screen.getByRole('button', { name: 'View PDF for CNC# C1' });
    expect(button).toHaveAttribute('aria-haspopup', 'dialog');
    fireEvent.click(button);
    expect(onViewPdf).toHaveBeenCalledWith(f.cutting.nest.id);
    expect(screen.queryByRole('button', { name: 'View PDF for CNC# R1' })).not.toBeInTheDocument();
    expect(within(screen.getByTestId(`nest-row-${f.ready.nest.id}`)).getByText('No PDF')).toBeInTheDocument();
  });

  it('reveals the existing actions under a row with More', () => {
    const f = fixture();
    const { renderActions } = renderList(f.all);
    expect(screen.queryByRole('button', { name: 'Edit R1' })).not.toBeInTheDocument();
    const more = screen.getByRole('button', { name: 'More for CNC# R1' });
    expect(more).toHaveAttribute('aria-expanded', 'false');
    fireEvent.click(more);
    expect(more).toHaveAttribute('aria-expanded', 'true');
    expect(screen.getByRole('button', { name: 'Edit R1' })).toBeInTheDocument();
    expect(renderActions).toHaveBeenCalledWith(f.ready);
    fireEvent.click(more);
    expect(screen.queryByRole('button', { name: 'Edit R1' })).not.toBeInTheDocument();
  });

  it('un-hides a #nest-{id} target in the finished fold', () => {
    const f = fixture();
    renderList(f.all, `/work-orders/42#nest-${f.done.nest.id}`);
    expect(screen.getByRole('button', { name: /2 finished nests/ })).toHaveAttribute('aria-expanded', 'true');
    expect(document.getElementById(`nest-${f.done.nest.id}`)).toBeInTheDocument();
  });

  it('switches to All when the targeted nest is not on hold under the On hold filter', () => {
    const f = fixture();
    renderList(f.all, `/work-orders/42?nests=held#nest-${f.ready.nest.id}`);
    expect(screen.getByRole('button', { name: 'All (6)' })).toHaveAttribute('aria-pressed', 'true');
    expect(document.getElementById(`nest-${f.ready.nest.id}`)).toBeInTheDocument();
  });
});
