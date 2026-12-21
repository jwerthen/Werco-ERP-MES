/**
 * KioskSuggestModal — the floor Suggest overlay (Unit Change Log PR 5a).
 *
 * Pinned: Send needs the suggestion text; offline/busy hold every send; the
 * idempotency key is minted once per open and re-sent on a retry; a refusal
 * stays inside the overlay with the operator's text intact; and the crew
 * station's badge step fires `onBadge` with the scanned id (text first, badge
 * at submit — never a reused operator).
 */
import React from 'react';
import { fireEvent, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import KioskSuggestModal from './KioskSuggestModal';
import type { FloorSuggestionPayload } from '../../types/partChange';

const KEY_PATTERN = /^[A-Za-z0-9_-]{8,80}$/;

function renderModal(props: Partial<React.ComponentProps<typeof KioskSuggestModal>> = {}) {
  const onCancel = jest.fn();
  const onSubmit = jest.fn();
  const utils = render(
    <KioskSuggestModal
      jobLabel="WO-TEST-0001 · Op 10 Weld"
      busy={false}
      online
      error={null}
      onCancel={onCancel}
      onSubmit={onSubmit}
      {...props}
    />
  );
  return { ...utils, onCancel, onSubmit };
}

describe('KioskSuggestModal — single kiosk (session is the author)', () => {
  it('restates the job and holds Send until the suggestion has text', async () => {
    renderModal();
    expect(screen.getByRole('dialog', { name: /suggest a change/i })).toBeInTheDocument();
    expect(screen.getByText('WO-TEST-0001 · Op 10 Weld')).toBeInTheDocument();
    expect(screen.getByText(/the job keeps running/i)).toBeInTheDocument();

    const send = screen.getByTestId('kiosk-suggest-send');
    expect(send).toBeDisabled();
    await userEvent.type(screen.getByLabelText(/title — optional/i), 'Tab position');
    expect(send).toBeDisabled();
    await userEvent.type(screen.getByLabelText(/your suggestion/i), '   ');
    expect(send).toBeDisabled();
  });

  it('sends trimmed words and a well-formed idempotency key — nothing else', async () => {
    const { onSubmit } = renderModal();
    await userEvent.type(screen.getByLabelText(/title — optional/i), '  Tab position  ');
    await userEvent.type(screen.getByLabelText(/your suggestion/i), '  Move the tab 1/8 in. inboard  ');
    await userEvent.click(screen.getByTestId('kiosk-suggest-send'));

    expect(onSubmit).toHaveBeenCalledTimes(1);
    const payload: FloorSuggestionPayload = onSubmit.mock.calls[0][0];
    expect(Object.keys(payload).sort()).toEqual(['description', 'request_key', 'title']);
    expect(payload.title).toBe('Tab position');
    expect(payload.description).toBe('Move the tab 1/8 in. inboard');
    expect(payload.request_key).toMatch(KEY_PATTERN);
  });

  it('sends a blank title as null', async () => {
    const { onSubmit } = renderModal();
    await userEvent.type(screen.getByLabelText(/your suggestion/i), 'Chamfer the edge');
    await userEvent.click(screen.getByTestId('kiosk-suggest-send'));
    expect(onSubmit.mock.calls[0][0].title).toBeNull();
  });

  it('keeps the overlay, the text and the SAME key after a refusal, so a retry cannot file twice', async () => {
    const { onSubmit, rerender, onCancel } = renderModal();
    await userEvent.type(screen.getByLabelText(/your suggestion/i), 'Chamfer the edge');
    await userEvent.click(screen.getByTestId('kiosk-suggest-send'));

    rerender(
      <KioskSuggestModal
        jobLabel="WO-TEST-0001 · Op 10 Weld"
        busy={false}
        online
        error="This job has no part. Tell a supervisor."
        onCancel={onCancel}
        onSubmit={onSubmit}
      />
    );
    expect(screen.getByRole('alert')).toHaveTextContent('This job has no part. Tell a supervisor.');
    expect(screen.getByLabelText(/your suggestion/i)).toHaveValue('Chamfer the edge');

    await userEvent.click(screen.getByTestId('kiosk-suggest-send'));
    expect(onSubmit).toHaveBeenCalledTimes(2);
    expect(onSubmit.mock.calls[1][0].request_key).toBe(onSubmit.mock.calls[0][0].request_key);
    expect(onCancel).not.toHaveBeenCalled();
  });

  it('mints a new key when the words are edited after a failed send (the server 409s a reused key)', async () => {
    const { onSubmit } = renderModal();
    const text = screen.getByLabelText(/your suggestion/i);
    await userEvent.type(text, 'Chamfer the edge');
    await userEvent.click(screen.getByTestId('kiosk-suggest-send'));
    await userEvent.type(text, ' 45 deg');
    await userEvent.click(screen.getByTestId('kiosk-suggest-send'));
    await userEvent.click(screen.getByTestId('kiosk-suggest-send'));

    const keys = onSubmit.mock.calls.map(([p]) => p.request_key);
    expect(onSubmit.mock.calls[1][0].description).toBe('Chamfer the edge 45 deg');
    expect(keys[1]).not.toBe(keys[0]);
    // ...and that new key is then kept for a retry of the edited words.
    expect(keys[2]).toBe(keys[1]);
  });

  it('mints a NEW key for a new overlay', async () => {
    const first = renderModal();
    await userEvent.type(screen.getByLabelText(/your suggestion/i), 'A');
    await userEvent.click(screen.getByTestId('kiosk-suggest-send'));
    const firstKey = first.onSubmit.mock.calls[0][0].request_key;
    first.unmount();

    const second = renderModal();
    await userEvent.type(screen.getByLabelText(/your suggestion/i), 'A');
    await userEvent.click(screen.getByTestId('kiosk-suggest-send'));
    expect(second.onSubmit.mock.calls[0][0].request_key).not.toBe(firstKey);
  });

  it('is disabled and reads "Offline" while the station is offline', async () => {
    const { onSubmit } = renderModal({ online: false, offlineHintId: 'hint' });
    await userEvent.type(screen.getByLabelText(/your suggestion/i), 'Chamfer the edge');
    const send = screen.getByTestId('kiosk-suggest-send');
    expect(send).toBeDisabled();
    expect(send).toHaveTextContent(/^offline$/i);
    expect(send).toHaveAttribute('aria-describedby', 'hint');
    fireEvent.click(send);
    expect(onSubmit).not.toHaveBeenCalled();
  });

  it('cannot be dismissed while the request is in flight', () => {
    const { onCancel } = renderModal({ busy: true });
    expect(screen.getByTestId('kiosk-suggest-send')).toHaveTextContent(/sending/i);
    fireEvent.keyDown(window, { key: 'Escape' });
    expect(onCancel).not.toHaveBeenCalled();
    expect(screen.getByRole('button', { name: /^cancel$/i })).toBeDisabled();
  });

  it('Cancel and Escape close it when idle', async () => {
    const { onCancel } = renderModal();
    await userEvent.click(screen.getByRole('button', { name: /^cancel$/i }));
    fireEvent.keyDown(window, { key: 'Escape' });
    expect(onCancel).toHaveBeenCalledTimes(2);
  });
});

describe('KioskSuggestModal — crew station (badge at submit)', () => {
  function renderCrew(props: Partial<React.ComponentProps<typeof KioskSuggestModal>> = {}) {
    const onBadge = jest.fn();
    const utils = renderModal({ onSubmit: undefined, onBadge, ...props });
    return { ...utils, onBadge };
  }

  it('asks for the text first, then the badge — and only the badge fires the call', async () => {
    const { onBadge } = renderCrew();
    await userEvent.type(screen.getByLabelText(/your suggestion/i), 'Add a gusset');
    const next = screen.getByTestId('kiosk-suggest-send');
    expect(next).toHaveTextContent(/next — enter Employee ID/i);
    await userEvent.click(next);

    expect(onBadge).not.toHaveBeenCalled();
    expect(screen.getByTestId('kiosk-suggest-badge-display')).toHaveTextContent(/waiting for Employee ID/i);
    expect(screen.queryByLabelText(/your suggestion/i)).not.toBeInTheDocument();

    // A wedge scanner types the badge and sends Enter.
    await userEvent.keyboard('9001{Enter}');
    expect(onBadge).toHaveBeenCalledTimes(1);
    const [badgeId, payload] = onBadge.mock.calls[0];
    expect(badgeId).toBe('9001');
    expect(payload.description).toBe('Add a gusset');
    expect(payload.request_key).toMatch(KEY_PATTERN);
  });

  it('accepts a keyed badge through the on-screen keypad', async () => {
    const { onBadge } = renderCrew();
    await userEvent.type(screen.getByLabelText(/your suggestion/i), 'Add a gusset');
    await userEvent.click(screen.getByTestId('kiosk-suggest-send'));
    const confirm = screen.getByTestId('kiosk-suggest-badge-confirm');
    expect(confirm).toBeDisabled();
    await userEvent.keyboard('9001');
    expect(confirm).toBeEnabled();
    await userEvent.click(confirm);
    expect(onBadge.mock.calls[0][0]).toBe('9001');
  });

  it('shows a refusal on the badge step; Back returns to the text, which is intact', async () => {
    const { onBadge, rerender, onCancel } = renderCrew();
    await userEvent.type(screen.getByLabelText(/your suggestion/i), 'Add a gusset');
    await userEvent.click(screen.getByTestId('kiosk-suggest-send'));
    await userEvent.keyboard('9001{Enter}');

    rerender(
      <KioskSuggestModal
        jobLabel="WO-TEST-0001 · Op 10 Weld"
        busy={false}
        online
        error="Badge not recognized"
        onCancel={onCancel}
        onBadge={onBadge}
      />
    );
    expect(screen.getByRole('alert')).toHaveTextContent('Badge not recognized');
    // The same badge again re-sends the same key (a lost 201 replays as the same entry).
    await userEvent.keyboard('9001{Enter}');
    expect(onBadge.mock.calls[1][0]).toBe('9001');
    expect(onBadge.mock.calls[1][1].request_key).toBe(onBadge.mock.calls[0][1].request_key);

    await userEvent.click(screen.getByRole('button', { name: /^back$/i }));
    expect(screen.getByLabelText(/your suggestion/i)).toHaveValue('Add a gusset');
    // The badge step's refusal does not follow the operator back to the text.
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
    expect(onCancel).not.toHaveBeenCalled();
  });

  it('mints a NEW key when a different badge signs the same words (the server binds a key to its author)', async () => {
    const { onBadge, rerender, onCancel } = renderCrew();
    await userEvent.type(screen.getByLabelText(/your suggestion/i), 'Add a gusset');
    await userEvent.click(screen.getByTestId('kiosk-suggest-send'));
    await userEvent.keyboard('9001{Enter}');
    rerender(
      <KioskSuggestModal
        jobLabel="WO-TEST-0001 · Op 10 Weld"
        busy={false}
        online
        error="Could not send the suggestion. Try again."
        onCancel={onCancel}
        onBadge={onBadge}
      />
    );
    await userEvent.keyboard('9002{Enter}');
    expect(onBadge.mock.calls[1][0]).toBe('9002');
    expect(onBadge.mock.calls[1][1].request_key).toMatch(KEY_PATTERN);
    expect(onBadge.mock.calls[1][1].request_key).not.toBe(onBadge.mock.calls[0][1].request_key);
  });

  it('does not capture a badge while offline', async () => {
    const { onBadge, rerender, onCancel } = renderCrew();
    await userEvent.type(screen.getByLabelText(/your suggestion/i), 'Add a gusset');
    await userEvent.click(screen.getByTestId('kiosk-suggest-send'));
    rerender(
      <KioskSuggestModal
        jobLabel="WO-TEST-0001 · Op 10 Weld"
        busy={false}
        online={false}
        error={null}
        onCancel={onCancel}
        onBadge={onBadge}
      />
    );
    await userEvent.keyboard('9001{Enter}');
    expect(onBadge).not.toHaveBeenCalled();
    expect(screen.getByTestId('kiosk-suggest-badge-confirm')).toHaveTextContent(/^offline$/i);
  });
});

describe('KioskSuggestModal — optional photo (PR 5c)', () => {
  const photo = (name = 'tab.jpg', body = 'x') => new File([body], name, { type: 'image/jpeg', lastModified: 1 });

  it('sends no photo by default, and hands a picked photo to the host as a File', async () => {
    const { onSubmit } = renderModal();
    await userEvent.type(screen.getByLabelText(/your suggestion/i), 'Chamfer the edge');
    await userEvent.click(screen.getByTestId('kiosk-suggest-send'));
    expect(onSubmit.mock.calls[0][1]).toBeNull();

    const picked = photo();
    await userEvent.upload(screen.getByLabelText(/take photo/i), picked);
    expect(screen.getByText('tab.jpg')).toBeInTheDocument();
    await userEvent.click(screen.getByTestId('kiosk-suggest-send'));
    expect(onSubmit.mock.calls[1][1]).toBe(picked);
    // The payload itself never carries a file or an id: the host uploads and links it.
    expect(Object.keys(onSubmit.mock.calls[1][0]).sort()).toEqual(['description', 'request_key', 'title']);
  });

  it('a different photo after a refusal is a different submission (new key); the same photo keeps the key', async () => {
    const { onSubmit } = renderModal();
    await userEvent.type(screen.getByLabelText(/your suggestion/i), 'Chamfer the edge');
    await userEvent.upload(screen.getByLabelText(/take photo/i), photo('one.jpg'));
    await userEvent.click(screen.getByTestId('kiosk-suggest-send'));
    await userEvent.click(screen.getByTestId('kiosk-suggest-send'));
    await userEvent.click(screen.getByRole('button', { name: /retake/i }));
    await userEvent.upload(screen.getByLabelText(/take photo/i), photo('two.jpg', 'yy'));
    await userEvent.click(screen.getByTestId('kiosk-suggest-send'));

    const keys = onSubmit.mock.calls.map(([p]) => p.request_key);
    expect(keys[1]).toBe(keys[0]);
    expect(keys[2]).not.toBe(keys[1]);
  });

  it('crew station: the badge step says a photo is attached and passes it with the badge', async () => {
    const onBadge = jest.fn();
    renderModal({ onSubmit: undefined, onBadge });
    await userEvent.type(screen.getByLabelText(/your suggestion/i), 'Add a gusset');
    const picked = photo();
    await userEvent.upload(screen.getByLabelText(/take photo/i), picked);
    await userEvent.click(screen.getByTestId('kiosk-suggest-send'));
    expect(screen.getByText(/with photo · signed by the Employee ID you enter/i)).toBeInTheDocument();
    await userEvent.keyboard('9001{Enter}');
    expect(onBadge).toHaveBeenCalledWith('9001', expect.objectContaining({ description: 'Add a gusset' }), picked);
  });
});
