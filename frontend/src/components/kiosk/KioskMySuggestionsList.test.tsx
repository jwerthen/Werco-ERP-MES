/**
 * KioskMySuggestionsList (Unit Change Log PR 8) — the operator's own suggestions and the office's
 * response, shared by /kiosk and the crew station. Fictitious data only.
 */
import React from 'react';
import { render, screen, within } from '@testing-library/react';
import KioskMySuggestionsList, {
  RESPONSE_WITHHELD_CREW,
  RESPONSE_WITHHELD_DESK,
  mySuggestionTitle,
} from './KioskMySuggestionsList';
import { KIOSK_SUGGESTION_STATUS, kioskSuggestionStatus } from './kioskSuggestionStatus';
import type { MySuggestionItem } from '../../types/partChange';

const BASE: MySuggestionItem = {
  id: 42,
  label: 'CL-0042',
  title: 'Add a gusset at the corner',
  status: 'open',
  part_number: 'ZZ-100-TEST-A',
  part_revision: 'B',
  work_order_number: 'WO-TEST-0001',
  unit_number: 'TU-1000-A',
  created_at: '2026-12-10T15:00:00Z',
};

describe('KioskMySuggestionsList', () => {
  it.each([
    ['open', 'Sent', 'text-fd-blue'],
    ['under_review', 'Under review', 'text-fd-amber'],
    ['approved', 'Approved', 'text-fd-green'],
    ['rejected', 'Not adopted', 'text-fd-mute'],
    ['implemented', 'Implemented', 'text-fd-green'],
  ])('renders the %s chip as "%s"', (status, label, color) => {
    render(<KioskMySuggestionsList items={[{ ...BASE, status }]} />);
    const chip = screen.getByTestId('kiosk-my-suggestion-status');
    expect(chip).toHaveTextContent(label);
    expect(chip.className).toContain(color);
  });

  it('maps exactly the five suggestion statuses (never withdrawn / superseded)', () => {
    expect(Object.keys(KIOSK_SUGGESTION_STATUS).sort()).toEqual(
      ['approved', 'implemented', 'open', 'rejected', 'under_review'].sort()
    );
    expect(kioskSuggestionStatus('something_new').label).toBe('Something new');
    expect(kioskSuggestionStatus(null).label).toBe('Unknown');
  });

  it('falls back to "Suggestion on {part}" — never anything from a description', () => {
    const withDescription = { ...BASE, title: null, description: 'SECRET first line' } as MySuggestionItem;
    render(<KioskMySuggestionsList items={[withDescription]} />);
    expect(screen.getByText('Suggestion on ZZ-100-TEST-A')).toBeInTheDocument();
    expect(screen.queryByText(/SECRET/)).not.toBeInTheDocument();
    expect(mySuggestionTitle({ title: '  ', part_number: null })).toBe('Suggestion');
  });

  it('shows the part / work order / unit context', () => {
    render(<KioskMySuggestionsList items={[BASE]} />);
    expect(screen.getByText('ZZ-100-TEST-A Rev B · WO-TEST-0001 · Unit TU-1000-A')).toBeInTheDocument();
  });

  it('renders the response as text, so <REF> shows verbatim, with responder and Central time', () => {
    render(
      <KioskMySuggestionsList
        items={[
          {
            ...BASE,
            response_text: 'Use 0.250 <REF> per the drawing.\nSecond line.',
            response_by_name: 'Eng Test',
            responded_at: '2026-12-10T21:30:00Z',
            response_on: '2026-12-10',
          },
        ]}
      />
    );
    const block = screen.getByTestId('kiosk-my-suggestion-response');
    // 21:30 UTC in December = 3:30 PM Central.
    expect(block).toHaveTextContent('Response · Eng Test · Dec 10, 2026, 3:30 PM');
    expect(within(block).getByText(/Use 0\.250 <REF> per the drawing\./)).toBeInTheDocument();
    expect(block.querySelector('ref')).toBeNull();
  });

  it('falls back to the response DATE when there is no live responded instant', () => {
    render(
      <KioskMySuggestionsList
        items={[{ ...BASE, response_text: 'Done.', responded_at: null, response_on: '2026-03-02' }]}
      />
    );
    expect(screen.getByTestId('kiosk-my-suggestion-response')).toHaveTextContent('Response · Mar 2, 2026');
  });

  it('says a response exists, without words, when the server withheld the text', () => {
    const { rerender } = render(
      <KioskMySuggestionsList
        items={[{ ...BASE, response_text: null, response_text_withheld: true, has_response: true }]}
      />
    );
    expect(screen.getByTestId('kiosk-my-suggestion-response-withheld')).toHaveTextContent(RESPONSE_WITHHELD_CREW);
    expect(screen.queryByTestId('kiosk-my-suggestion-response')).not.toBeInTheDocument();
    rerender(
      <KioskMySuggestionsList
        items={[{ ...BASE, response_text_withheld: true, has_response: true }]}
        withheldMessage={RESPONSE_WITHHELD_DESK}
      />
    );
    expect(screen.getByTestId('kiosk-my-suggestion-response-withheld')).toHaveTextContent(RESPONSE_WITHHELD_DESK);
  });

  it('never says "withheld" when nothing was withheld: a response without text shows only the by-line', () => {
    render(
      <KioskMySuggestionsList
        items={[
          {
            ...BASE,
            has_response: true,
            response_text: null,
            response_text_withheld: false,
            response_by_name: 'Eng Test',
            responded_at: '2026-12-10T21:30:00Z',
          },
        ]}
        withheldMessage={RESPONSE_WITHHELD_DESK}
      />
    );
    expect(screen.queryByTestId('kiosk-my-suggestion-response-withheld')).toBeNull();
    expect(screen.getByTestId('kiosk-my-suggestion-response')).toHaveTextContent('Response · Eng Test');
  });

  it('shows no response block when nobody has answered', () => {
    render(<KioskMySuggestionsList items={[BASE]} />);
    expect(screen.queryByTestId('kiosk-my-suggestion-response')).not.toBeInTheDocument();
    expect(screen.queryByTestId('kiosk-my-suggestion-response-withheld')).not.toBeInTheDocument();
  });

  it('trusts the server has_response flag over the snapshot fields (the backend shape)', () => {
    const { rerender } = render(
      <KioskMySuggestionsList
        items={[
          { ...BASE, has_response: false, response_text: null, response_text_withheld: false, responded_at: null },
        ]}
      />
    );
    expect(screen.queryByTestId('kiosk-my-suggestion-response')).toBeNull();
    expect(screen.queryByTestId('kiosk-my-suggestion-response-withheld')).toBeNull();
    // Exactly what the server sends a badge-only crew token: the fact, never the words.
    rerender(
      <KioskMySuggestionsList
        items={[
          {
            ...BASE,
            has_response: true,
            response_text: null,
            response_text_withheld: true,
            response_by_name: null,
            responded_at: null,
            response_on: null,
            has_new_response: true,
          },
        ]}
      />
    );
    expect(screen.getByTestId('kiosk-my-suggestion-response-withheld')).toHaveTextContent(
      'Engineering responded — open it at /kiosk or a desk'
    );
  });

  it('tags a new response NEW', () => {
    render(
      <KioskMySuggestionsList
        items={[
          { ...BASE, id: 1, label: 'CL-0001', has_new_response: true, response_text: 'Yes.' },
          { ...BASE, id: 2, label: 'CL-0002' },
        ]}
      />
    );
    expect(
      within(screen.getByTestId('kiosk-my-suggestion-1')).getByTestId('kiosk-my-suggestion-new')
    ).toBeInTheDocument();
    expect(within(screen.getByTestId('kiosk-my-suggestion-2')).queryByTestId('kiosk-my-suggestion-new')).toBeNull();
  });

  it('renders the empty state', () => {
    render(<KioskMySuggestionsList items={[]} />);
    expect(screen.getByTestId('kiosk-my-suggestions-empty')).toHaveTextContent('You have no suggestions to show.');
  });
});
