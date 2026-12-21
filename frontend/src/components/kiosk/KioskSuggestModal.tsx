import React, { useRef, useState } from 'react';
import { IdentificationIcon } from '@heroicons/react/24/solid';
import KioskModal, { KioskModalClose } from './KioskModal';
import KioskKeypad from './KioskKeypad';
import KioskPhotoInput from './KioskPhotoInput';
import { useBadgeCapture } from './useBadgeCapture';
import type { FloorSuggestionPayload } from '../../types/partChange';

/** Matches the change-log title cap (`TITLE_MAX_LENGTH` in backend/app/schemas/part_change.py). */
export const SUGGEST_TITLE_MAX = 200;
/** A floor suggestion is a few sentences; the server's own cap is higher and still answers 422 verbatim. */
export const SUGGEST_DESCRIPTION_MAX = 2000;

/** A fresh idempotency key (8-80 of `A-Z a-z 0-9 _ -`): a UUID, or a same-charset fallback. */
export function newSuggestionRequestKey(): string {
  return globalThis.crypto?.randomUUID?.() || `suggest-${Date.now()}-${Math.random().toString(36).slice(2, 12)}`;
}

interface KioskSuggestModalProps {
  /** "WO-1001 · Op 10 Weld" — restated so the operator knows which job the suggestion lands on. */
  jobLabel: string;
  /** A request is in flight. Every control is held; nothing dismisses the overlay underneath the answer. */
  busy: boolean;
  online: boolean;
  offlineHintId?: string;
  /** The server's refusal, shown verbatim. The overlay stays open with the text intact. */
  error: string | null;
  onCancel: () => void;
  /**
   * Single-operator kiosk: the signed-in session is the author, so Send fires the call directly.
   * Leave undefined on the crew station. `photo` is the optional evidence picture (PR 5c); the
   * host uploads it first and adds its `photo_document_id` to the payload.
   */
  onSubmit?: (payload: FloorSuggestionPayload, photo: File | null) => void;
  /**
   * Crew station: the station token cannot write, so Send moves to a badge step and the badge
   * scanned there is minted into the credential (and the author) for this one suggestion.
   */
  onBadge?: (badgeId: string, payload: FloorSuggestionPayload, photo: File | null) => void;
}

/**
 * SUGGEST overlay (Unit Change Log PR 5a) — a floor suggestion on the running job, sent to
 * engineering. It is NOT a hold: production keeps running, so the host never flips the
 * operation's status or closes a clock-in.
 *
 * Captured here: an optional title, the suggestion itself and (PR 5c) an optional photo. The server
 * derives the part, component, work order, unit #, nest and find # from the operation. The photo is
 * handed to the host as a File; the host uploads it with the same credential as the suggestion and
 * sends the returned id as a separate evidence link (`photo_document_id`).
 *
 * Non-optimistic: the host reports success only from the server's answer. A refusal arrives as
 * `error` and the overlay stays up with the text the operator typed, so nothing has to be re-keyed.
 * One idempotency key is minted per open and re-sent on every retry of the same words by the same
 * person, so a re-tap after an ambiguous failure returns the suggestion already recorded instead of
 * filing a second one. Editing the words after a failed send mints a new key, and so does a
 * different badge on the crew station: the server binds a key to its author, so another person
 * re-sending it would only get a 409 and their suggestion would not be saved.
 *
 * Two hosts: the single kiosk (`onSubmit`, the session is the author) and the crew station
 * (`onBadge`: text first, then a badge scan inside the overlay — the same reason-first → badge
 * order as HOLD there, so the badge holder is the author and the audit actor).
 */
export default function KioskSuggestModal({
  jobLabel,
  busy,
  online,
  offlineHintId,
  error,
  onCancel,
  onSubmit,
  onBadge,
}: KioskSuggestModalProps) {
  const [title, setTitle] = useState('');
  const [description, setDescription] = useState('');
  const [step, setStep] = useState<'compose' | 'badge'>('compose');
  const [badge, setBadge] = useState('');
  const [photo, setPhoto] = useState<File | null>(null);
  // One key per submission, kept across retries of the SAME words by the SAME badge (a lost 201
  // replays as the same entry). The server treats a key re-sent with different words, or by a
  // different person, as a different submission (409), so either change takes a fresh key.
  const requestKey = useRef<string>(newSuggestionRequestKey());
  const lastSent = useRef<string | null>(null);
  // The refusal the operator walked away from with Back: hidden until the next send.
  const [dismissedError, setDismissedError] = useState<string | null>(null);
  const shownError = error !== null && error !== dismissedError ? error : null;

  const badgeMode = onBadge !== undefined;
  const blocked = busy || !online;
  const trimmedDescription = description.trim();
  const canSend = !blocked && trimmedDescription.length > 0;

  const payload = (badgeId: string | null = null): FloorSuggestionPayload => {
    const words = { title: title.trim() || null, description: trimmedDescription };
    // A different picture is a different submission too (it is a different evidence document).
    const photoId = photo ? [photo.name, photo.size, photo.lastModified] : null;
    const signature = JSON.stringify({ ...words, badgeId, photoId });
    setDismissedError(null);
    if (lastSent.current !== null && lastSent.current !== signature) {
      requestKey.current = newSuggestionRequestKey();
    }
    lastSent.current = signature;
    return { ...words, request_key: requestKey.current };
  };

  const fireBadge = (raw: string) => {
    const id = raw.trim();
    if (!id || blocked || !onBadge || !trimmedDescription) return;
    setBadge('');
    onBadge(id, payload(id), photo);
  };

  // Scanner capture only on the badge step: the compose step holds text fields, and the hook
  // ignores keys typed into them anyway.
  useBadgeCapture({
    enabled: badgeMode && step === 'badge' && !blocked,
    value: badge,
    onValueChange: setBadge,
    onSubmit: fireBadge,
  });

  const cancel = () => {
    if (busy) return;
    onCancel();
  };

  return (
    <KioskModal
      onClose={cancel}
      widthClassName="max-w-[660px]"
      topEdgeClassName="border-t-2 border-t-fd-cyan"
      ariaLabelledBy="kiosk-suggest-title"
    >
      <div className="flex items-center gap-3 border-b border-fd-line px-5 py-4">
        <h2
          id="kiosk-suggest-title"
          className="font-mono text-[13px] font-bold uppercase tracking-[0.1em] text-fd-cyan"
        >
          Suggest a change
        </h2>
        <span className="min-w-0 truncate font-mono text-[11px] uppercase text-fd-mute">{jobLabel}</span>
        <div className="flex-1" />
        <KioskModalClose onClose={cancel} disabled={busy} />
      </div>

      {step === 'compose' ? (
        <div className="flex flex-col gap-3.5 p-5">
          <label
            htmlFor="kiosk-suggest-title-input"
            className="font-mono text-[10px] uppercase tracking-[0.16em] text-fd-mute"
          >
            Title — optional
          </label>
          <input
            id="kiosk-suggest-title-input"
            data-testid="kiosk-suggest-title"
            type="text"
            maxLength={SUGGEST_TITLE_MAX}
            disabled={busy}
            value={title}
            onChange={e => setTitle(e.target.value)}
            placeholder="e.g. Move tab 1/8 in. inboard"
            className="h-12 w-full rounded-[4px] border border-fd-line bg-fd-sunken px-3.5 font-mono text-[13px] text-fd-ink placeholder:text-fd-mute focus:border-fd-cyan focus:outline-none disabled:opacity-40"
          />

          <label
            htmlFor="kiosk-suggest-description"
            className="font-mono text-[10px] uppercase tracking-[0.16em] text-fd-mute"
          >
            Your suggestion — required
          </label>
          <textarea
            id="kiosk-suggest-description"
            data-testid="kiosk-suggest-description"
            rows={4}
            maxLength={SUGGEST_DESCRIPTION_MAX}
            disabled={busy}
            aria-required="true"
            value={description}
            onChange={e => setDescription(e.target.value)}
            placeholder="What should change, and why?"
            className="w-full resize-none rounded-[4px] border border-fd-line bg-fd-sunken px-3.5 py-3 font-mono text-[13px] text-fd-ink placeholder:text-fd-mute focus:border-fd-cyan focus:outline-none disabled:opacity-40"
          />

          <span className="font-mono text-[10px] uppercase tracking-[0.16em] text-fd-mute">Photo — optional</span>
          <KioskPhotoInput
            stepType="photo"
            value={photo}
            onChange={setPhoto}
            disabled={busy}
            idPrefix="kiosk-suggest"
          />

          <div className="flex items-center gap-2.5 rounded-[4px] border border-fd-cyan/30 bg-fd-cyan/5 px-3.5 py-2.5">
            <span aria-hidden="true" className="h-2 w-2 rounded-full bg-fd-cyan" />
            <span className="font-mono text-[11px] uppercase tracking-[0.06em] text-fd-cyan">
              Goes to engineering · the job keeps running
            </span>
          </div>

          {shownError && (
            <div
              role="alert"
              data-testid="kiosk-suggest-error"
              className="rounded-[4px] border border-fd-red bg-fd-red/10 px-3.5 py-2.5 font-mono text-[13px] font-semibold text-fd-red"
            >
              {shownError}
            </div>
          )}
        </div>
      ) : (
        <div className="flex flex-col p-5">
          <p className="font-mono text-[11px] uppercase tracking-[0.08em] text-fd-mute">
            {title.trim() ? title.trim() : 'Suggestion'}
            {photo ? ' · with photo' : ''} · signed by the Employee ID you enter
          </p>
          <p className="mt-4 text-center font-mono text-sm font-bold uppercase tracking-[0.25em] text-fd-mute">
            Enter Employee ID to send
          </p>
          <div
            data-testid="kiosk-suggest-badge-display"
            className="mt-2 flex min-h-16 items-center justify-center rounded border border-fd-line-bright bg-fd-sunken px-4"
          >
            {badge ? (
              <span className="font-mono text-3xl font-semibold tracking-[0.2em] text-fd-ink">{badge}</span>
            ) : (
              <span className="flex items-center gap-3 text-fd-faint">
                <IdentificationIcon className="h-7 w-7" aria-hidden="true" />
                <span className="text-lg">{busy ? 'Sending…' : 'Waiting for Employee ID…'}</span>
              </span>
            )}
          </div>
          {shownError && (
            <div
              role="alert"
              data-testid="kiosk-suggest-error"
              className="mt-3 w-full rounded border border-fd-red bg-fd-red/10 px-4 py-3 text-center text-xl font-semibold text-fd-red"
            >
              {shownError}
            </div>
          )}
          <div className="mt-3">
            <KioskKeypad
              value={badge}
              onChange={setBadge}
              maxLength={32}
              disabled={blocked}
              idPrefix="kiosk-suggest-key"
            />
          </div>
        </div>
      )}

      <div className="flex gap-2.5 px-5 pb-5">
        {step === 'badge' ? (
          <button
            type="button"
            onClick={() => {
              setBadge('');
              setDismissedError(error);
              setStep('compose');
            }}
            disabled={busy}
            className="h-[60px] w-[140px] rounded-[4px] border border-fd-line font-mono text-[13px] font-semibold uppercase tracking-[0.1em] text-fd-body transition-transform duration-150 ease-out active:scale-[0.98] disabled:opacity-40 sm:w-[170px]"
          >
            Back
          </button>
        ) : (
          <button
            type="button"
            onClick={cancel}
            disabled={busy}
            className="h-[60px] w-[140px] rounded-[4px] border border-fd-line font-mono text-[13px] font-semibold uppercase tracking-[0.1em] text-fd-body transition-transform duration-150 ease-out active:scale-[0.98] disabled:opacity-40 sm:w-[170px]"
          >
            Cancel
          </button>
        )}
        {step === 'badge' ? (
          <button
            type="button"
            data-testid="kiosk-suggest-badge-confirm"
            disabled={blocked || !badge.trim()}
            aria-describedby={!online ? offlineHintId : undefined}
            onClick={() => fireBadge(badge)}
            className="h-[60px] flex-1 rounded-[4px] bg-fd-cyan font-mono text-[15px] font-bold uppercase tracking-[0.1em] text-[#03141a] transition-transform duration-150 ease-out active:scale-[0.98] disabled:cursor-not-allowed disabled:opacity-40"
          >
            {!online ? 'Offline' : busy ? 'Sending…' : 'Send suggestion'}
          </button>
        ) : (
          <button
            type="button"
            data-testid="kiosk-suggest-send"
            disabled={!canSend}
            aria-describedby={!online ? offlineHintId : undefined}
            onClick={() => {
              if (!canSend) return;
              if (badgeMode) {
                setStep('badge');
                return;
              }
              onSubmit?.(payload(), photo);
            }}
            className="h-[60px] flex-1 rounded-[4px] bg-fd-cyan font-mono text-[15px] font-bold uppercase tracking-[0.1em] text-[#03141a] transition-transform duration-150 ease-out active:scale-[0.98] disabled:cursor-not-allowed disabled:opacity-40"
          >
            {!online ? 'Offline' : busy ? 'Sending…' : badgeMode ? 'Next — enter Employee ID' : 'Send suggestion'}
          </button>
        )}
      </div>
    </KioskModal>
  );
}
