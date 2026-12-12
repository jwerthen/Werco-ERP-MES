/**
 * ChangeEventHistory — the immutable trail of one change-log entry. PR 13: a verification on an
 * old-revision job leaves the status at needs_reconfirmation, so the history says what happened
 * instead of "Needs re-confirmation → Needs re-confirmation". Fictitious data only.
 */
import React from 'react';
import { render, screen } from '@testing-library/react';
import { ChangeEventHistory } from './ChangeEventHistory';
import { makeEvent } from '../../../test-utils/partChangeFixtures';

describe('ChangeEventHistory', () => {
  it('renders a status move as from → to', () => {
    render(
      <ChangeEventHistory
        events={[makeEvent({ id: 2, kind: 'verified', from_status: 'recorded', to_status: 'verified' })]}
      />
    );
    expect(screen.getByRole('list', { name: /change history/i })).toHaveTextContent('Recorded → Verified');
  });

  it('PR 13: labels an old-revision job verification and never shows a self-move', () => {
    render(
      <ChangeEventHistory
        events={[
          makeEvent({
            id: 3,
            kind: 'verified',
            from_status: 'needs_reconfirmation',
            to_status: 'needs_reconfirmation',
            work_order_number: 'WO-TEST-0001',
            changes: { part_revision: 'A', carry_event_id: 7, old_revision_job: true },
          }),
        ]}
      />
    );
    const history = screen.getByRole('list', { name: /change history/i });
    expect(history).toHaveTextContent('Verified on a rev A job (re-confirmation pending)');
    expect(history).not.toHaveTextContent('Needs re-confirmation → Needs re-confirmation');
    expect(history).toHaveTextContent('WO-TEST-0001');
  });

  it('PR 13: an old-job verification with no revision in its changes still reads sensibly', () => {
    render(
      <ChangeEventHistory
        events={[
          makeEvent({
            id: 4,
            kind: 'verified',
            from_status: 'needs_reconfirmation',
            to_status: 'needs_reconfirmation',
            changes: null,
          }),
        ]}
      />
    );
    expect(screen.getByRole('list', { name: /change history/i })).toHaveTextContent(
      'Verified on an old-revision job (re-confirmation pending)'
    );
  });
});
