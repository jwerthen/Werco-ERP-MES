import React from 'react';
import { act, render, screen, fireEvent, waitFor } from '@testing-library/react';
import { MemoryRouter, useLocation, useSearchParams } from 'react-router-dom';
import EntityTimelinePanel from './EntityTimelinePanel';
import { TimelineQuery, TimelineResponse } from '../../types/jobPlanning';

type Cat = 'part' | 'bom';
const categories: readonly Cat[] = ['part', 'bom'];

const page = (title: string, next: string | null = null, id = title): TimelineResponse<Cat> => ({
  items: [
    {
      id,
      title,
      occurred_at: '2026-09-07T15:00:00Z',
      category: 'part',
      evidence: 'audit',
      actor_id: 5,
      actor_name: 'Dana',
      detail: 'Updated name',
      source_label: 'Part',
      source_url: `/parts/7?tab=history#event-${id}`,
    },
  ],
  next_cursor: next,
  coverage: 'Audit history.',
});

function Probe() {
  const location = useLocation();
  const [query, setQuery] = useSearchParams();
  return (
    <>
      <output data-testid="search">{location.search}</output>
      <button
        type="button"
        onClick={() => {
          const next = new URLSearchParams(query);
          next.set('tab', next.get('tab') === 'history' ? 'overview' : 'history');
          setQuery(next);
        }}
      >
        unrelated param
      </button>
    </>
  );
}

const renderPanel = (
  load: jest.Mock<Promise<TimelineResponse<Cat>>, [TimelineQuery<Cat>]>,
  entry = '/parts/7?tab=history',
  extra: Partial<React.ComponentProps<typeof EntityTimelinePanel<Cat>>> = {}
) =>
  render(
    <MemoryRouter initialEntries={[entry]}>
      <EntityTimelinePanel<Cat>
        entityKey={7}
        load={load}
        categories={categories}
        categoryLabels={{ bom: 'BOM' }}
        paramPrefix="history"
        sectionId="part-history"
        {...extra}
      />
      <Probe />
    </MemoryRouter>
  );

const newLoad = () => jest.fn<Promise<TimelineResponse<Cat>>, [TimelineQuery<Cat>]>();

test('without a toggle it is always open and reads on mount', async () => {
  const load = newLoad().mockResolvedValue(page('Part updated'));
  renderPanel(load);
  expect(await screen.findByText('Part updated')).toBeInTheDocument();
  expect(load).toHaveBeenCalledTimes(1);
  expect(screen.queryByRole('button', { name: 'Job timeline' })).not.toBeInTheDocument();
  expect(screen.getByRole('option', { name: 'BOM' })).toBeInTheDocument();
  expect(screen.getByRole('option', { name: 'Part' })).toBeInTheDocument();
});

test('filters round-trip through prefixed params and keep every other param', async () => {
  const load = newLoad().mockResolvedValue(page('Part updated'));
  renderPanel(load, '/parts/7?tab=history&document=42');
  await screen.findByText('Part updated');
  fireEvent.change(screen.getByLabelText('Events'), { target: { value: 'bom' } });
  fireEvent.change(screen.getByLabelText('Since (Central)'), { target: { value: '2026-09-07' } });
  fireEvent.click(await screen.findByRole('button', { name: 'Dana' }));
  await waitFor(() =>
    expect(load).toHaveBeenLastCalledWith(
      expect.objectContaining({ category: 'bom', actor_id: 5, start_at: '2026-09-07T05:00:00.000Z' })
    )
  );
  const params = new URLSearchParams(screen.getByTestId('search').textContent || '');
  expect(params.get('history_category')).toBe('bom');
  expect(params.get('history_since')).toBe('2026-09-07');
  expect(params.get('history_actor')).toBe('5');
  expect(params.get('history_actor_name')).toBe('Dana');
  expect(params.get('tab')).toBe('history');
  expect(params.get('document')).toBe('42');
});

test('reads filters from the URL on first load', async () => {
  const load = newLoad().mockResolvedValue(page('BOM released'));
  renderPanel(load, '/parts/7?tab=history&history_category=bom&history_actor=9&history_actor_name=Lee');
  await screen.findByText('BOM released');
  expect(load).toHaveBeenCalledWith(expect.objectContaining({ category: 'bom', actor_id: 9 }));
  expect(screen.getByRole('button', { name: 'Clear actor: Lee' })).toBeInTheDocument();
});

test('an unknown category param is ignored, never sent', async () => {
  const load = newLoad().mockResolvedValue(page('Part updated'));
  renderPanel(load, '/parts/7?history_category=cost');
  await screen.findByText('Part updated');
  expect(load).toHaveBeenCalledWith(expect.objectContaining({ category: undefined }));
});

test('changing an unrelated query param does not reset paging', async () => {
  const load = newLoad().mockResolvedValueOnce(page('Newest', 'c2')).mockResolvedValueOnce(page('Older'));
  renderPanel(load);
  await screen.findByText('Newest');
  fireEvent.click(screen.getByRole('button', { name: 'Older events' }));
  expect(await screen.findByText('Older')).toBeInTheDocument();
  expect(screen.getByText('Page 2')).toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: 'unrelated param' }));
  await waitFor(() => expect(screen.getByTestId('search')).toHaveTextContent('tab=overview'));
  expect(screen.getByText('Page 2')).toBeInTheDocument();
  expect(screen.getByText('Older')).toBeInTheDocument();
  expect(load).toHaveBeenCalledTimes(2);
});

test('a late response for superseded filters never replaces the current page', async () => {
  let resolveFirst: (value: TimelineResponse<Cat>) => void = () => undefined;
  const load = newLoad()
    .mockImplementationOnce(() => new Promise(resolve => (resolveFirst = resolve)))
    .mockResolvedValueOnce(page('BOM only'));
  renderPanel(load);
  fireEvent.change(screen.getByLabelText('Events'), { target: { value: 'bom' } });
  expect(await screen.findByText('BOM only')).toBeInTheDocument();
  await act(async () => resolveFirst(page('Stale everything')));
  expect(screen.queryByText('Stale everything')).not.toBeInTheDocument();
  expect(screen.getByText('BOM only')).toBeInTheDocument();
});

test('an #event- hash scrolls to that entry once loaded', async () => {
  const scroll = jest.fn();
  const original = Element.prototype.scrollIntoView;
  Element.prototype.scrollIntoView = scroll;
  try {
    const load = newLoad().mockResolvedValue(page('Part updated', null, 'audit:3'));
    renderPanel(load, '/parts/7?tab=history#event-audit:3');
    await screen.findByText('Part updated');
    await waitFor(() => expect(scroll).toHaveBeenCalled());
    expect(scroll.mock.contexts[0]).toBe(document.getElementById('event-audit:3'));
  } finally {
    Element.prototype.scrollIntoView = original;
  }
});

test('two panels on one page get distinct control ids', async () => {
  const load = newLoad().mockResolvedValue(page('Part updated'));
  render(
    <MemoryRouter>
      <EntityTimelinePanel<Cat> entityKey={1} load={load} categories={categories} paramPrefix="a" sectionId="sa" />
      <EntityTimelinePanel<Cat> entityKey={2} load={load} categories={categories} paramPrefix="b" sectionId="sb" />
    </MemoryRouter>
  );
  await waitFor(() => expect(screen.getAllByText('Part updated')).toHaveLength(2));
  const selects = screen.getAllByLabelText('Events');
  expect(selects.map(select => select.id)).toEqual(['a-category', 'b-category']);
  expect(screen.getAllByLabelText('Since (Central)').map(input => input.id)).toEqual(['a-since', 'b-since']);
});

test('empty and failed first loads use the shared states', async () => {
  const load = newLoad()
    .mockResolvedValueOnce({ items: [], next_cursor: null, coverage: '' })
    .mockRejectedValueOnce(new Error('offline'))
    .mockResolvedValueOnce(page('Back again'));
  renderPanel(load, '/parts/7', { coverageFallback: 'Field names only.' });
  expect(await screen.findByText('No recorded events match these filters.')).toBeInTheDocument();
  expect(screen.getByText('Field names only.')).toBeInTheDocument();
  fireEvent.change(screen.getByLabelText('Events'), { target: { value: 'bom' } });
  expect(await screen.findByRole('alert')).toHaveTextContent('History is unavailable.');
  fireEvent.click(screen.getByRole('button', { name: 'Retry timeline' }));
  expect(await screen.findByText('Back again')).toBeInTheDocument();
});
