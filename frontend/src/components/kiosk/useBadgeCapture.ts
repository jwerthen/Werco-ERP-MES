import { useEffect, useRef } from 'react';
import { useHelp } from '../../context/HelpContext';
import { SCAN_TRAILING_QUIET_MS } from '../../utils/scanBurst';

/** Longest badge/employee id a wedge scanner can emit (e.g. "EMP-0042"). */
export const MAX_BADGE_LENGTH = 32;
// Printable characters a badge/wedge scanner can emit (employee IDs like "EMP-0042").
const BADGE_CHAR = /^[0-9A-Za-z\-_.]$/;

interface UseBadgeCaptureOptions {
  /**
   * Master switch. EXACTLY ONE enabled consumer may exist at a time — the
   * topmost visible view owns the scanner. Flip this off while a submit is in
   * flight (mirrors the old `if (submitting) return` guard) and whenever a view
   * higher in the stack (e.g. a modal) is capturing badges instead.
   */
  enabled: boolean;
  /** The current badge buffer (owned by the consumer so keypads can share it). */
  value: string;
  /** Buffer updates (scanner keystrokes, Backspace). */
  onValueChange: (next: string) => void;
  /** Fired with the buffer when the scanner sends Enter. */
  onSubmit: (value: string) => void;
  maxLength?: number;
}

/**
 * Window-level badge-scanner capture (extracted from KioskBadgeLogin).
 *
 * A keyboard-wedge scanner "types" the employee id and sends Enter — captured
 * at the window level so it works without any focused input (gloved operators
 * never have to tap a field first). Keyboard shortcuts (Ctrl/Cmd/Alt chords)
 * and in-progress IME composition are not badge input and never pollute the
 * buffer; a modified Enter is a shortcut too and never submits.
 *
 * Capture pauses while the Help drawer is open so a scanner or Enter cannot
 * sign in, open a crew sheet, or confirm a badge action under the overlay.
 * Opening Help also clears a partial badge so the next scan cannot append to
 * leftover characters.
 * A scanner terminator still submits when Chromium has left focus on the last
 * tapped keypad key: the wedge types the badge characters, then Enter, faster
 * than a person. Enter on a focused keypad key also submits a badge that was
 * typed or tapped in, including after the complete modal has focused the first
 * key. An empty-buffer Enter on a focused keypad key is ignored so it cannot
 * type that key's digit. Backspace is a human edit, so a following Enter on
 * Cancel, Back, Help, or another action control still activates that control.
 * A later keyboard Enter on Cancel, Back, Help, or another action control is
 * left to that control.
 */
export function useBadgeCapture({
  enabled,
  value,
  onValueChange,
  onSubmit,
  maxLength = MAX_BADGE_LENGTH,
}: UseBadgeCaptureOptions): void {
  const { isOpen: helpOpen } = useHelp();
  const active = enabled && !helpOpen;
  // Survives the effect re-subscribe that follows every buffer update.
  const lastCapturedCharAt = useRef(0);
  const helpWasOpen = useRef(helpOpen);

  // Pause alone would leave a partial badge in the consumer. Clear it when
  // Help opens so the next wedge scan starts a new id.
  useEffect(() => {
    if (helpOpen && !helpWasOpen.current) {
      lastCapturedCharAt.current = 0;
      if (value) onValueChange('');
    }
    helpWasOpen.current = helpOpen;
  }, [helpOpen, value, onValueChange]);

  useEffect(() => {
    if (!active) return undefined;

    const handleKeyDown = (event: KeyboardEvent) => {
      // Keyboard shortcuts (Ctrl/Cmd/Alt chords) and in-progress IME composition
      // are not badge input — don't let them pollute the buffer.
      if (event.ctrlKey || event.metaKey || event.altKey || event.isComposing) return;
      // Neither is typing into a real field. No consumer feeds this buffer from
      // an <input> today — every badge screen keys through the on-screen
      // KioskKeypad — so this changes nothing for them; it is here so that
      // arming a capture on a screen that also carries a text field (a
      // scrap-detail line, a note) cannot silently turn the operator's typing
      // into a badge buffer and their Enter into a token mint.
      const target = event.target as HTMLElement | null;
      if (target) {
        const tag = target.tagName;
        if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT' || target.isContentEditable) return;
      }
      if (event.key === 'Enter') {
        // A wedge scan ends with Enter right after its characters, even when
        // focus is still on a keypad key or an action control. A typed or
        // tapped badge also submits on Enter while a keypad key has focus —
        // the complete modal focuses the first key, and a tap leaves focus on
        // the last one. An empty-buffer Enter on a keypad key must not press
        // that key (the complete modal focuses the first digit). A later
        // keyboard Enter on Cancel, Back, Help, or another action control
        // must activate that control.
        const scannerTerminator = scannerTerminatorFollows(lastCapturedCharAt.current);
        if (isKeypadKey(event.target) && !scannerTerminator) {
          event.preventDefault();
          if (value.trim()) onSubmit(value);
          return;
        }
        if (isInteractiveControl(event.target) && !scannerTerminator) {
          return;
        }
        event.preventDefault();
        onSubmit(value);
        return;
      }
      if (event.key === 'Backspace') {
        // A Backspace is a human edit, not a scan character. Drop the quiet
        // window so a following Enter on Cancel, Back, or Help stays with
        // that control instead of submitting the badge.
        lastCapturedCharAt.current = 0;
        onValueChange(value.slice(0, -1));
        return;
      }
      if (BADGE_CHAR.test(event.key)) {
        lastCapturedCharAt.current = Date.now();
        if (value.length < maxLength) onValueChange(value + event.key);
      }
    };

    window.addEventListener('keydown', handleKeyDown);
    return () => window.removeEventListener('keydown', handleKeyDown);
  }, [active, value, onValueChange, onSubmit, maxLength]);
}

function scannerTerminatorFollows(lastCapturedCharAt: number): boolean {
  return lastCapturedCharAt > 0 && Date.now() - lastCapturedCharAt <= SCAN_TRAILING_QUIET_MS;
}

function isInteractiveControl(target: EventTarget | null): boolean {
  if (!(target instanceof Element)) return false;
  return Boolean(target.closest('button, a, [role="button"]'));
}

function isKeypadKey(target: EventTarget | null): boolean {
  if (!(target instanceof Element)) return false;
  return Boolean(target.closest('[data-kiosk-keypad-key]'));
}
