import React, { useState } from 'react';
import { render, screen, fireEvent } from '@testing-library/react';
import { HelpProvider, useHelp } from '../../context/HelpContext';
import { SCAN_TRAILING_QUIET_MS } from '../../utils/scanBurst';
import KioskKeypad from './KioskKeypad';
import { useBadgeCapture } from './useBadgeCapture';

/** Minimal consumer mirroring how the kiosk screens wire the hook. */
function Probe({
  enabled = true,
  maxLength,
  onSubmit,
}: {
  enabled?: boolean;
  maxLength?: number;
  onSubmit: (value: string) => void;
}) {
  const [value, setValue] = useState('');
  useBadgeCapture({ enabled, value, onValueChange: setValue, onSubmit, maxLength });
  return <output data-testid="buffer">{value}</output>;
}

/** Badge capture wired to the real on-screen keypad, as the kiosk screens do. */
function KeypadProbe({
  onSubmit,
  idPrefix,
}: {
  onSubmit: (value: string) => void;
  idPrefix: string;
}) {
  const [value, setValue] = useState('');
  useBadgeCapture({ enabled: true, value, onValueChange: setValue, onSubmit });
  return (
    <>
      <output data-testid="buffer">{value}</output>
      <KioskKeypad value={value} onChange={setValue} maxLength={32} idPrefix={idPrefix} />
    </>
  );
}

/**
 * A consumer that carries a LIVE capture and a real text field at once — the
 * crew report screen's scrap-detail line during a re-scan prompt.
 */
function ProbeWithField({ onSubmit }: { onSubmit: (value: string) => void }) {
  const [value, setValue] = useState('');
  useBadgeCapture({ enabled: true, value, onValueChange: setValue, onSubmit });
  return (
    <>
      <output data-testid="buffer">{value}</output>
      <label htmlFor="detail">Detail</label>
      <input id="detail" data-testid="detail" type="text" />
      <textarea aria-label="Notes" data-testid="notes" />
      <select aria-label="Reason" data-testid="reason">
        <option>Porosity</option>
      </select>
      <div contentEditable data-testid="rich" suppressContentEditableWarning role="textbox" tabIndex={0} aria-label="Rich" />
    </>
  );
}

describe('useBadgeCapture', () => {
  it('buffers scanner keystrokes at window level and submits the buffer on Enter', () => {
    const onSubmit = jest.fn();
    render(<Probe onSubmit={onSubmit} />);

    fireEvent.keyDown(window, { key: 'E' });
    fireEvent.keyDown(window, { key: 'M' });
    fireEvent.keyDown(window, { key: 'P' });
    fireEvent.keyDown(window, { key: '-' });
    fireEvent.keyDown(window, { key: '7' });
    expect(screen.getByTestId('buffer')).toHaveTextContent('EMP-7');

    fireEvent.keyDown(window, { key: 'Enter' });
    expect(onSubmit).toHaveBeenCalledWith('EMP-7');
    expect(onSubmit).toHaveBeenCalledTimes(1);
  });

  it('supports Backspace edits to the buffer', () => {
    const onSubmit = jest.fn();
    render(<Probe onSubmit={onSubmit} />);

    fireEvent.keyDown(window, { key: '4' });
    fireEvent.keyDown(window, { key: '2' });
    fireEvent.keyDown(window, { key: 'Backspace' });
    expect(screen.getByTestId('buffer')).toHaveTextContent('4');
  });

  it('ignores chords, IME composition, and non-badge keys', () => {
    const onSubmit = jest.fn();
    render(<Probe onSubmit={onSubmit} />);

    fireEvent.keyDown(window, { key: 'r', ctrlKey: true });
    fireEvent.keyDown(window, { key: 'l', metaKey: true });
    fireEvent.keyDown(window, { key: '4', altKey: true });
    fireEvent.keyDown(window, { key: 'a', isComposing: true });
    fireEvent.keyDown(window, { key: 'Escape' });
    fireEvent.keyDown(window, { key: ' ' });
    expect(screen.getByTestId('buffer')).toHaveTextContent('');

    // A modified Enter is a shortcut, not a scan terminator.
    fireEvent.keyDown(window, { key: '7' });
    fireEvent.keyDown(window, { key: 'Enter', ctrlKey: true });
    expect(onSubmit).not.toHaveBeenCalled();
    expect(screen.getByTestId('buffer')).toHaveTextContent('7');
  });

  it('caps the buffer at maxLength', () => {
    const onSubmit = jest.fn();
    render(<Probe onSubmit={onSubmit} maxLength={3} />);

    ['1', '2', '3', '4'].forEach((key) => fireEvent.keyDown(window, { key }));
    expect(screen.getByTestId('buffer')).toHaveTextContent('123');
  });

  it('captures nothing while disabled (exactly one enabled consumer owns the scanner)', () => {
    const onSubmit = jest.fn();
    render(<Probe onSubmit={onSubmit} enabled={false} />);

    fireEvent.keyDown(window, { key: '9' });
    fireEvent.keyDown(window, { key: 'Enter' });
    expect(screen.getByTestId('buffer')).toHaveTextContent('');
    expect(onSubmit).not.toHaveBeenCalled();
  });

  describe('typing into a real field is not badge input', () => {
    // Screens that carry BOTH a live capture and a text field exist (the crew
    // report screen's scrap-detail line during a re-scan prompt). Without this,
    // a typed character lands in the badge buffer while Enter fires a mint
    // against whatever had accumulated — a badge nobody scanned.
    it.each([
      ['an input', 'detail'],
      ['a textarea', 'notes'],
      ['a select', 'reason'],
      ['a contenteditable', 'rich'],
    ])('ignores keystrokes from %s', (_label, testId) => {
      const onSubmit = jest.fn();
      render(<ProbeWithField onSubmit={onSubmit} />);
      const field = screen.getByTestId(testId);
      // jsdom does not implement `contenteditable`, so `isContentEditable` is
      // undefined on the element no matter what the attribute says. Supply the
      // browser's value rather than drop the case — the guard the hook actually
      // reads is this property, and it is a real field on a real tablet.
      if (testId === 'rich') Object.defineProperty(field, 'isContentEditable', { value: true });

      fireEvent.keyDown(field, { key: '4' });
      fireEvent.keyDown(field, { key: '2' });
      expect(screen.getByTestId('buffer')).toBeEmptyDOMElement();

      fireEvent.keyDown(field, { key: 'Enter' });
      expect(onSubmit).not.toHaveBeenCalled();
    });

    it('still captures from the window itself, so the wedge scanner keeps working', () => {
      const onSubmit = jest.fn();
      render(<ProbeWithField onSubmit={onSubmit} />);

      fireEvent.keyDown(window, { key: 'E' });
      fireEvent.keyDown(window, { key: '1' });
      expect(screen.getByTestId('buffer')).toHaveTextContent('E1');

      fireEvent.keyDown(window, { key: 'Enter' });
      expect(onSubmit).toHaveBeenCalledWith('E1');
    });
  });

  it('submits the scanner Enter even when a keypad or Help button still has focus', () => {
    const onSubmit = jest.fn();
    render(
      <>
        <Probe onSubmit={onSubmit} />
        <button type="button">7</button>
        <button type="button">Help</button>
      </>
    );

    fireEvent.keyDown(window, { key: '4' });
    fireEvent.keyDown(window, { key: '2' });
    fireEvent.keyDown(screen.getByRole('button', { name: '7' }), { key: 'Enter' });
    expect(onSubmit).toHaveBeenCalledWith('42');

    onSubmit.mockClear();
    fireEvent.keyDown(window, { key: '9' });
    fireEvent.keyDown(screen.getByRole('button', { name: 'Help' }), { key: 'Enter' });
    expect(onSubmit).toHaveBeenCalledWith('429');
  });

  it('submits a keyboard-typed badge when Enter lands on a focused keypad key after the quiet window', () => {
    jest.useFakeTimers();
    try {
      const onSubmit = jest.fn();
      render(<KeypadProbe onSubmit={onSubmit} idPrefix="typed-key" />);

      const firstKey = screen.getByTestId('typed-key-1');
      firstKey.focus();
      fireEvent.keyDown(firstKey, { key: '4' });
      fireEvent.keyDown(firstKey, { key: '2' });
      jest.advanceTimersByTime(SCAN_TRAILING_QUIET_MS + 1);

      fireEvent.keyDown(firstKey, { key: 'Enter' });
      expect(onSubmit).toHaveBeenCalledWith('42');
    } finally {
      jest.useRealTimers();
    }
  });

  it('does not type a digit when Enter lands on a focused keypad key with an empty buffer', () => {
    jest.useFakeTimers();
    try {
      const onSubmit = jest.fn();
      render(<KeypadProbe onSubmit={onSubmit} idPrefix="empty-key" />);

      const firstKey = screen.getByTestId('empty-key-1');
      firstKey.focus();
      jest.advanceTimersByTime(SCAN_TRAILING_QUIET_MS + 1);

      // jsdom does not activate a focused button on Enter. If capture leaves
      // the event to the key, a real browser would click it and type that digit.
      if (fireEvent.keyDown(firstKey, { key: 'Enter' })) {
        fireEvent.click(firstKey);
      }
      expect(screen.getByTestId('buffer')).toBeEmptyDOMElement();
      expect(onSubmit).not.toHaveBeenCalled();

      jest.advanceTimersByTime(SCAN_TRAILING_QUIET_MS + 1);
      fireEvent.keyDown(firstKey, { key: 'Enter' });
      expect(onSubmit).not.toHaveBeenCalled();
      expect(screen.getByTestId('buffer')).toBeEmptyDOMElement();
    } finally {
      jest.useRealTimers();
    }
  });

  it('submits a later Enter after keypad taps while the last key still has focus', () => {
    jest.useFakeTimers();
    try {
      const onSubmit = jest.fn();
      render(<KeypadProbe onSubmit={onSubmit} idPrefix="tapped-key" />);

      fireEvent.click(screen.getByTestId('tapped-key-4'));
      const lastKey = screen.getByTestId('tapped-key-2');
      fireEvent.click(lastKey);
      lastKey.focus();
      jest.advanceTimersByTime(SCAN_TRAILING_QUIET_MS + 1);

      fireEvent.keyDown(lastKey, { key: 'Enter' });
      expect(onSubmit).toHaveBeenCalledWith('42');
    } finally {
      jest.useRealTimers();
    }
  });

  it('leaves Enter on a focused control after Backspace to that control', () => {
    jest.useFakeTimers();
    try {
      const onSubmit = jest.fn();
      const onCancel = jest.fn();
      render(
        <>
          <Probe onSubmit={onSubmit} />
          <button type="button" onClick={onCancel}>
            Cancel
          </button>
        </>
      );

      fireEvent.keyDown(window, { key: '4' });
      fireEvent.keyDown(window, { key: '2' });
      const cancel = screen.getByRole('button', { name: 'Cancel' });
      cancel.focus();
      fireEvent.keyDown(cancel, { key: 'Backspace' });
      expect(screen.getByTestId('buffer')).toHaveTextContent('4');

      expect(fireEvent.keyDown(cancel, { key: 'Enter' })).toBe(true);
      expect(onSubmit).not.toHaveBeenCalled();
      fireEvent.click(cancel);
      expect(onCancel).toHaveBeenCalledTimes(1);
    } finally {
      jest.useRealTimers();
    }
  });

  it('leaves a later keyboard Enter on a focused control to that control', () => {
    jest.useFakeTimers();
    try {
      const onSubmit = jest.fn();
      const onCancel = jest.fn();
      render(
        <>
          <Probe onSubmit={onSubmit} />
          <button type="button" onClick={onCancel}>
            Cancel
          </button>
        </>
      );

      fireEvent.keyDown(window, { key: '4' });
      fireEvent.keyDown(window, { key: '2' });
      jest.advanceTimersByTime(SCAN_TRAILING_QUIET_MS + 1);

      const cancel = screen.getByRole('button', { name: 'Cancel' });
      expect(fireEvent.keyDown(cancel, { key: 'Enter' })).toBe(true);
      expect(onSubmit).not.toHaveBeenCalled();
      fireEvent.click(cancel);
      expect(onCancel).toHaveBeenCalledTimes(1);
    } finally {
      jest.useRealTimers();
    }
  });

  it('captures nothing while the Help drawer is open', () => {
    const onSubmit = jest.fn();
    function OpenHelpProbe() {
      const { openHelp } = useHelp();
      return (
        <>
          <button type="button" onClick={() => openHelp()}>
            Open help
          </button>
          <Probe onSubmit={onSubmit} />
        </>
      );
    }

    render(
      <HelpProvider>
        <OpenHelpProbe />
      </HelpProvider>
    );

    fireEvent.click(screen.getByRole('button', { name: 'Open help' }));
    fireEvent.keyDown(window, { key: '4' });
    fireEvent.keyDown(window, { key: '2' });
    fireEvent.keyDown(window, { key: 'Enter' });
    expect(screen.getByTestId('buffer')).toHaveTextContent('');
    expect(onSubmit).not.toHaveBeenCalled();
  });

  it('clears a partial badge when Help opens so the next scan cannot append to it', () => {
    const onSubmit = jest.fn();
    function HelpBufferProbe() {
      const { openHelp, closeHelp } = useHelp();
      return (
        <>
          <button type="button" onClick={() => openHelp()}>
            Open help
          </button>
          <button type="button" onClick={() => closeHelp()}>
            Close help
          </button>
          <Probe onSubmit={onSubmit} />
        </>
      );
    }

    render(
      <HelpProvider>
        <HelpBufferProbe />
      </HelpProvider>
    );

    fireEvent.keyDown(window, { key: '4' });
    fireEvent.keyDown(window, { key: '2' });
    expect(screen.getByTestId('buffer')).toHaveTextContent('42');

    fireEvent.click(screen.getByRole('button', { name: 'Open help' }));
    expect(screen.getByTestId('buffer')).toBeEmptyDOMElement();

    fireEvent.click(screen.getByRole('button', { name: 'Close help' }));
    fireEvent.keyDown(window, { key: '9' });
    fireEvent.keyDown(window, { key: '9' });
    expect(screen.getByTestId('buffer')).toHaveTextContent('99');
    fireEvent.keyDown(window, { key: 'Enter' });
    expect(onSubmit).toHaveBeenCalledWith('99');
  });
});
