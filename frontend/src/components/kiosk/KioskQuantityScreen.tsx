import React, { useEffect, useMemo, useState } from 'react';
import KioskKeypad from './KioskKeypad';
import KioskReasonGrid from './KioskReasonGrid';
import { activeScrapCodes, resolveScrapSelection, scrapReasonTiles } from './scrapReasonOptions';
import { applyQuickAdd, kioskQuickAdds, QUICK_ADD_BUTTON_CLASSES } from './quantityQuickAdds';
import { ScrapReasonCodeOption } from '../../types/scrapReason';
import {
  ShortCountInput,
  formatShortQuantity,
  operationReceived,
  shortAfterEntry,
  shortUnitLabel,
  uncreditedUpstreamWarning,
} from '../../utils/shortCount';

interface KioskQuantityScreenProps {
  title: string;
  /** e.g. "WO-2026-0142 · Op 20 Deburr" */
  jobLabel: string;
  confirmLabel: string;
  /** Prefill for the GOOD field (e.g. remaining qty on COMPLETE). */
  initialGood?: number;
  /** When true (production report) the backend rejects 0/0, so block it client-side too. */
  requireTotalPositive: boolean;
  /**
   * Crew-station double-count guard: the operation-level tally, e.g.
   * "CREW TOTAL SO FAR: 37 of 50 · 2 scrap — enter only NEW pieces".
   */
  tallyBanner?: string;
  /**
   * Company-managed scrap reason codes (Lean Phase 1). Non-empty -> the scrap
   * reason grid is built from these ("CODE — Name" tiles, required) plus an
   * OPTIONAL free-text detail line. Empty/null -> legacy hardcoded
   * SCRAP_REASONS grid (companies without codes keep the old flow). The crew
   * station feeds this from the queue payload's `scrap_reason_codes`; the
   * operator kiosk from GET /quality/scrap-reason-codes.
   */
  scrapCodes?: ScrapReasonCodeOption[] | null;
  /**
   * OPT-IN quick-add row (`+1 / +5 / +25`, plus `Full nest n`) over the GOOD
   * field — omit it and the screen renders exactly as before.
   *
   * The opt-in IS the ceiling, deliberately: this number is the largest good
   * quantity the SERVER will take from this screen, so a caller that cannot work
   * one out cannot accidentally ship an unbounded row. Both writers behind this
   * screen refuse over-target good quantity before any mutation —
   * `POST /shop-floor/operations/{id}/production` with 400 "Quantity (N) cannot
   * exceed quantity ordered (T)" and `POST /shop-floor/clock-out/{id}` with 400
   * "Quantity produced exceeds quantity ordered" — both measured as
   * `operation.quantity_complete + delta > operation_target_quantity(...)`, so
   * the ceiling is the operation target less what is already recorded. Per the
   * repo's non-optimistic convention for server-gated actions, the row clamps
   * there and goes disabled rather than keying a guaranteed refusal.
   *
   * The keypad is never bounded by this — an operator can still key any figure
   * and take the server's answer. This bounds the CONVENIENCE only.
   */
  quickAddCeiling?: number | null;
  /**
   * The operation's per-item target (`component_quantity`) — adds a `Full nest n`
   * tap to the row. Ignored unless `quickAddCeiling` is given.
   */
  fullNestQuantity?: number | null;
  /**
   * The one-tap `+1 PIECE` lane (`KioskOneTapLane`), when the caller can post a
   * report on its own — i.e. it holds an operator credential and a ceiling.
   *
   * Passing it changes two things and nothing else: the lane renders directly
   * under the tally banner, ABOVE the wells, because it is the primary control
   * on the screen an operator taps once per finished part and it must be
   * reachable without a scroll at 1024x768; and `+1` LEAVES the quick-add row
   * below (see `quantityQuickAdds.ts` → `omitSingle`), so `+1` means exactly one
   * thing on this screen — the committing tap — and the row keeps only the
   * fill-then-confirm amounts.
   */
  oneTapLane?: React.ReactNode;
  /**
   * Non-null ⇒ confirm is disabled and reads this instead. The one-tap lane sets
   * it while a tapped delta is still un-banked: the lane always commits first,
   * so exactly ONE mechanism owns the operator's count at any moment and a
   * confirm can never race a pending auto-post into two reports for one run.
   */
  confirmLockedLabel?: string | null;
  /**
   * COMPLETE only (owner ruling 1). The operation's recorded counts — target, what
   * never reached it upstream, good and scrap so far. With it the screen shows SHORT n
   * whenever the entry would leave received units unaccounted for, offers "Report n as
   * scrap", and disables confirm: a short count is reported as scrap with a reason, or
   * the operation stays open. Omit it (the production-report usage) and the screen is
   * exactly as before.
   */
  shortBaseline?: ShortCountInput | null;
  /** The baseline counts sheet RUNS (a laser nest), not pieces. */
  shortInRuns?: boolean;
  /**
   * COMPLETE only. `upstream_short_uncredited` off the queue row: on a POOLED work order,
   * units an earlier operation already closed short. Pooled operations get no chain
   * credit, so those units still read as SHORT here — but they never reached this
   * operation, and reporting them as scrap again would record a defect that never
   * happened. When > 0 the screen withholds the one-tap "Report n as scrap" fill and
   * says why (the same rule, and the same words, as the single-operator kiosk's overlay).
   * The operator can still key scrap that really happened, with its reason.
   */
  uncreditedUpstream?: number | null;
  busy: boolean;
  /**
   * scrapReason: free text stored in TimeEntry.scrap_reason (legacy tile value,
   * or the typed detail in codes mode). scrapReasonCodeId: the structured code
   * (codes mode only). Both null when scrap is 0.
   */
  onConfirm: (good: number, scrap: number, scrapReason: string | null, scrapReasonCodeId: number | null) => void;
  onCancel: () => void;
  /**
   * Crew production screen: keep +1 / Undo / Scrap / Record (and Finish) on
   * the viewport at 1024x768, 1280x800, and portrait tablet sizes.
   */
  fitViewport?: boolean;
  /**
   * Optional finish step inside the same production flow. Completing the job
   * is no longer a second top-level kiosk verb.
   */
  finishAction?: {
    label: string;
    disabled?: boolean;
    reason?: string | null;
    onFinish: () => void;
  };
}

/**
 * Shared quantity-entry screen for REPORT PRODUCTION and COMPLETE.
 * Numbers come from the big keypad, plus — when the caller passes a
 * `quickAddCeiling` — a GOOD-only quick-add row (no native inputs/spinners).
 * Any scrap quantity REQUIRES an explicit reason — the confirm button stays
 * disabled until one is chosen. With company scrap codes the choice is a code
 * tile (+ optional typed detail); without them it is the legacy reason tile.
 */
export default function KioskQuantityScreen({
  title,
  jobLabel,
  confirmLabel,
  initialGood,
  requireTotalPositive,
  tallyBanner,
  scrapCodes,
  quickAddCeiling,
  fullNestQuantity,
  oneTapLane,
  confirmLockedLabel,
  shortBaseline,
  shortInRuns = false,
  uncreditedUpstream,
  busy,
  onConfirm,
  onCancel,
  fitViewport = false,
  finishAction,
}: KioskQuantityScreenProps) {
  const [good, setGood] = useState(initialGood != null && initialGood > 0 ? String(initialGood) : '');
  const [scrap, setScrap] = useState('');
  const [activeField, setActiveField] = useState<'good' | 'scrap'>('good');
  // Legacy mode: the chosen SCRAP_REASONS value. Codes mode: the chosen code id (as string).
  const [scrapReason, setScrapReason] = useState<string | null>(null);
  const [scrapDetail, setScrapDetail] = useState('');

  const codes = activeScrapCodes(scrapCodes);
  const codesMode = codes != null;
  const reasonTiles = useMemo(() => scrapReasonTiles(codes), [codes]);

  // If the codes list settles AFTER a reason tile was already tapped (rare —
  // codes are fetched at page mount), the stored value belongs to the other
  // vocabulary; clear it rather than submit a mismatched reason/id.
  useEffect(() => {
    setScrapReason(null);
  }, [codesMode]);

  const goodQty = Number(good || 0);
  const scrapQty = Number(scrap || 0);
  const needsReason = scrapQty > 0 && !scrapReason;
  const totalInvalid = requireTotalPositive && goodQty <= 0 && scrapQty <= 0;
  const confirmLocked = confirmLockedLabel != null;
  const short = shortBaseline ? shortAfterEntry({ ...shortBaseline, good: goodQty, scrap: scrapQty }) : 0;
  const received = shortBaseline ? operationReceived(shortBaseline) : 0;
  const shortUnit = shortUnitLabel(shortInRuns, short);
  const uncredited = shortBaseline ? Math.max(0, Number(uncreditedUpstream || 0)) : 0;
  const confirmDisabled = busy || needsReason || totalInvalid || confirmLocked || short > 0;

  const reportShortAsScrap = () => {
    setScrap(formatShortQuantity(scrapQty + short));
    // The keypad follows to SCRAP so the figure stays editable, and the required
    // reason grid below is now on screen.
    setActiveField('scrap');
  };

  // Quick adds: the same row, off the same definition (quantityQuickAdds.ts), as
  // the single-operator kiosk's REPORT and COMPLETE overlays — an operator who
  // learns `+25` on one station must find it in the same place, in the same
  // order, meaning the same thing, on the other.
  const quickAddsEnabled = quickAddCeiling != null && Number.isFinite(Number(quickAddCeiling));
  const quickAddCap = Math.max(0, Number(quickAddCeiling ?? 0));
  // `+1` leaves the row wherever the one-tap lane renders — one `+1`, one meaning.
  const quickAdds = kioskQuickAdds(fullNestQuantity, { omitSingle: oneTapLane != null });
  const quickAddsExhausted = goodQty >= quickAddCap;

  const handleQuickAdd = (amount: number) => {
    setGood(String(applyQuickAdd(goodQty, amount, quickAddCap)));
    // A quick add is unambiguously a GOOD entry, so point the shared keypad at
    // GOOD — otherwise a scrap-bound keypad would take the operator's next digit
    // into the field they just steered away from. Both quantity fields are on
    // screen at once here, so that is a real mis-post, not a theoretical one.
    setActiveField('good');
  };

  const handleConfirm = () => {
    if (scrapQty <= 0) {
      onConfirm(goodQty, scrapQty, null, null);
      return;
    }
    const { reason, codeId } = resolveScrapSelection(codes, scrapReason, scrapDetail);
    onConfirm(goodQty, scrapQty, reason, codeId);
  };

  const fieldClasses = (field: 'good' | 'scrap', tone: 'green' | 'red') => {
    const active = activeField === field;
    if (tone === 'green') {
      return active ? 'border-fd-green bg-fd-green/10 text-fd-green' : 'border-fd-line bg-fd-sunken text-fd-body';
    }
    return active ? 'border-fd-red bg-fd-red/10 text-fd-red' : 'border-fd-line bg-fd-sunken text-fd-body';
  };

  // The GOOD/SCRAP wells and the number pad, kept as pieces so the one-tap
  // layout below can place them in columns without a second copy of the markup.
  const wellsBlock = (
    <div className="grid grid-cols-2 gap-3">
      <button
        type="button"
        data-testid="kiosk-qty-good"
        aria-pressed={activeField === 'good'}
        onClick={() => setActiveField('good')}
        className={`${fitViewport ? 'min-h-16' : 'min-h-24'} rounded border px-4 py-3 text-left transition-colors ${fieldClasses('good', 'green')}`}
      >
        <span className="block text-sm font-bold uppercase tracking-[0.2em]">Good</span>
        <span className={`mt-1 block font-mono font-bold tabular-nums ${fitViewport ? 'text-4xl' : 'text-5xl'}`}>{good || '0'}</span>
      </button>
      <button
        type="button"
        data-testid="kiosk-qty-scrap"
        aria-pressed={activeField === 'scrap'}
        onClick={() => setActiveField('scrap')}
        className={`${fitViewport ? 'min-h-16' : 'min-h-24'} rounded border px-4 py-3 text-left transition-colors ${fieldClasses('scrap', 'red')}`}
      >
        <span className="block text-sm font-bold uppercase tracking-[0.2em]">Scrap</span>
        <span className={`mt-1 block font-mono font-bold tabular-nums ${fitViewport ? 'text-4xl' : 'text-5xl'}`}>{scrap || '0'}</span>
      </button>
    </div>
  );

  const keypadBlock = (
    <>
      <KioskKeypad
        value={activeField === 'good' ? good : scrap}
        onChange={activeField === 'good' ? setGood : setScrap}
        maxLength={5}
        disabled={busy}
        size={oneTapLane || fitViewport ? 'sm' : undefined}
      />

      {/* Quick adds — GOOD only. Two quantity fields sit side by side on this
          screen, so the row is captioned and every button names its target: a
          quick add must never be mistaken for (or silently write to) scrap.
          There is deliberately no scrap quick-add — scrap takes a reason and a
          deliberate entry.

          BELOW the keypad, unlike the narrow modal overlays that stack it above
          one. This screen is a full page on a shared iPad and its stack is
          taller: measured at 1024x768 (landscape iPad), the row above the keypad
          pushed the keypad's bottom row — CLEAR / 0 / backspace — 49px under the
          fold, and a convenience that hides part of the primary input is a bad
          trade. Here the keypad stays whole at both tablet orientations and the
          quick adds are what falls to a scroll in landscape, on a screen whose
          CONFIRM already sat below the fold. Anything added above the keypad on
          this screen owes the same measurement. */}
      {quickAddsEnabled && (
        // `mt-2.5` is the keypad's own inter-key gap, so the row reads as one
        // more pad row rather than as part of the CANCEL/CONFIRM action band it
        // now sits above — a gloved thumb reaching for CONFIRM must not land on
        // a quick add on the way.
        <div className="mt-2.5" data-testid="kiosk-qty-quickadds">
          <p
            id="kiosk-qty-quickadd-label"
            data-testid="kiosk-qty-quickadd-label"
            className="mb-1.5 font-mono text-xs font-bold uppercase tracking-[0.16em] text-fd-mute"
          >
            {/* "already at its target" would be a lie while the one-tap lane is
                holding the difference: the operation is not at target, the
                remaining pieces are simply already spoken for and about to post. */}
            {quickAddCap > 0
              ? `Quick add to good · max ${quickAddCap}`
              : confirmLocked
                ? 'Quick add to good · the tapped pieces cover what is left'
                : 'Quick add to good · operation is already at its target'}
          </p>
          <div className="flex gap-2" role="group" aria-labelledby="kiosk-qty-quickadd-label">
            {quickAdds.map((qa) => (
              <button
                key={qa.label}
                type="button"
                aria-label={`Add ${qa.label} to good`}
                disabled={busy || quickAddsExhausted}
                onClick={() => handleQuickAdd(qa.amount)}
                className={QUICK_ADD_BUTTON_CLASSES}
              >
                {qa.label}
              </button>
            ))}
          </div>
        </div>
      )}
    </>
  );

  return (
    <section
      aria-label={title}
      // The one-tap layout is WIDER. See the two-column note below: the extra
      // width is what buys the fold back, so it travels with the lane.
      className={`mx-auto flex w-full flex-col ${fitViewport ? 'min-h-0 flex-1 overflow-hidden' : ''} ${oneTapLane ? 'max-w-4xl' : 'max-w-2xl'}`}
    >
      <div
        data-testid={fitViewport ? 'kiosk-qty-scroll' : undefined}
        className={fitViewport ? 'min-h-0 flex-1 overflow-y-auto' : undefined}
      >
      <h2 className={`font-bold text-fd-ink ${fitViewport ? 'text-2xl' : 'text-3xl'}`}>{title}</h2>
      <p className={`font-mono text-fd-mute ${fitViewport ? 'mt-0.5 text-base' : 'mt-1 text-lg'}`}>{jobLabel}</p>

      {tallyBanner && (
        <p
          data-testid="kiosk-tally-banner"
          className={`rounded border border-fd-blue/50 bg-fd-blue/10 text-center font-mono font-bold text-fd-blue ${
            fitViewport ? 'mt-2 px-3 py-2 text-base' : 'mt-4 px-4 py-3 text-xl'
          }`}
        >
          {tallyBanner}
        </p>
      )}

      {/* TWO COLUMNS when the one-tap lane is present, and the reason is the
          fold rule this screen already carried.

          The lane is the control an operator uses once per finished part, so it
          has to be reachable without a scroll — but stacked above the wells and
          the pad it pushed the keypad's CLEAR / 0 / backspace row to y=941 on a
          768px-tall viewport: 173px under the fold, against the 49px that got
          the quick-add row moved below the pad in the first place. Margins
          cannot recover a ~190px block, so the lane MOVES rather than shrinks —
          sideways, into the ~350px of horizontal room a 1024px-wide landscape
          iPad was leaving unused at `max-w-2xl`.

          MEASURED, one-tap layout, keypad bottom row (CLEAR / 0 / backspace):
            1024x768 landscape — bottom y=519, 249px of clearance. The whole
              screen fits: scrollHeight 768, no scroll at all, and CONFIRM ends
              at y=699 — ABOVE the fold, which it never was before this layout.
            768x1024 portrait — below the `lg` breakpoint, so it stacks exactly
              as the single-column screen always did: bottom y=875, 149px of
              clearance. CONFIRM ends at y=1055, the same ~30px under the fold
              it has always sat at in portrait.
          No horizontal overflow at either size.

          Anything added to EITHER column owes the same measurement. */}
      {oneTapLane ? (
        <div className={`${fitViewport ? 'mt-2 gap-3' : 'mt-4 gap-4'} grid md:grid-cols-[minmax(0,1fr)_minmax(240px,320px)] md:items-start`}>
          <div className={`flex flex-col ${fitViewport ? 'gap-2' : 'gap-4'}`}>
            {oneTapLane}
            {wellsBlock}
          </div>
          <div>{keypadBlock}</div>
        </div>
      ) : (
        <>
          <div className={fitViewport ? 'mt-3' : 'mt-5'}>{wellsBlock}</div>
          <div className={fitViewport ? 'mt-3' : 'mt-4'}>{keypadBlock}</div>
        </>
      )}

      {/* SHORT readout (COMPLETE only). It never files anything on its own — "Report as
          scrap" only fills the scrap field, which still needs a reason and a confirm. */}
      {short > 0 && (
        <div
          role="status"
          data-testid="kiosk-qty-short"
          className="mt-5 rounded border border-fd-amber/50 bg-fd-amber/10 px-4 py-3"
        >
          <p className="font-mono text-xl font-bold uppercase text-fd-amber">
            Short {formatShortQuantity(short)} {shortUnit}
          </p>
          <p className="mt-1 text-lg text-fd-body">
            {formatShortQuantity(short)} of {formatShortQuantity(received)} not yet accounted for — record finished
            pieces, report lost pieces as scrap, or leave the job open.
          </p>
          {/* Owner decision: pieces never started are never scrap. */}
          <p data-testid="kiosk-qty-never-started" className="mt-1 text-base text-fd-body">
            Pieces never started? They are not scrap — Cancel, leave the job open, and ask a supervisor to lower the
            quantity.
          </p>
          {uncredited > 0 ? (
            // Pooled job, loss already declared upstream: no one-tap fill — it would turn
            // pieces this operation never received into scrap a second time.
            <p data-testid="kiosk-qty-uncredited" className="mt-1 text-base font-semibold text-fd-amber">
              {uncreditedUpstreamWarning(uncredited, shortInRuns)}
            </p>
          ) : (
            <button
              type="button"
              data-testid="kiosk-qty-report-scrap"
              disabled={busy}
              onClick={reportShortAsScrap}
              className="mt-3 min-h-14 rounded border border-fd-red bg-fd-red/10 px-4 text-lg font-bold uppercase tracking-wide text-fd-red transition-colors hover:bg-fd-red/20 disabled:opacity-40"
            >
              Report {formatShortQuantity(short)} as scrap
            </button>
          )}
        </div>
      )}

      {scrapQty > 0 && (
        <div className="mt-5">
          <p className="mb-2 text-lg font-semibold text-fd-red">Scrap reason — required</p>
          <KioskReasonGrid reasons={reasonTiles} selected={scrapReason} onSelect={setScrapReason} disabled={busy} tone="red" />
          {codes && (
            <div className="mt-3">
              <label htmlFor="kiosk-scrap-detail" className="mb-1 block text-base font-semibold text-fd-mute">
                Detail — optional
              </label>
              <input
                id="kiosk-scrap-detail"
                data-testid="kiosk-scrap-detail"
                type="text"
                maxLength={255}
                disabled={busy}
                value={scrapDetail}
                onChange={(e) => setScrapDetail(e.target.value)}
                placeholder="What happened?"
                className="w-full rounded border border-fd-line bg-fd-sunken px-4 py-3 text-xl text-fd-ink placeholder:text-fd-mute focus:border-fd-red focus:outline-none disabled:opacity-40"
              />
            </div>
          )}
        </div>
      )}

      {needsReason && <p className="mt-3 text-center text-base text-fd-red">Choose a scrap reason to continue.</p>}
      {short > 0 && (
        <p data-testid="kiosk-qty-short-hint" className="mt-3 text-center text-base text-fd-amber">
          {uncredited > 0
            ? `${formatShortQuantity(short)} short — Cancel, have each operator LEAVE with their count, and ask a supervisor`
            : `${formatShortQuantity(short)} short — report as scrap, or Cancel and have each operator LEAVE with their count`}
        </p>
      )}
      </div>

      <div className={`${fitViewport ? 'mt-3 shrink-0 bg-fd-canvas pt-2' : 'mt-6'}`}>
        <div className="grid grid-cols-2 gap-3">
          <button
            type="button"
            onClick={onCancel}
            disabled={busy}
            className={`${fitViewport ? 'min-h-14' : 'min-h-20'} rounded border border-fd-line bg-fd-sunken text-xl font-bold uppercase tracking-wide text-fd-body transition-colors hover:border-fd-line-bright disabled:opacity-40`}
          >
            Cancel
          </button>
          <button
            type="button"
            data-testid="kiosk-qty-confirm"
            onClick={handleConfirm}
            disabled={confirmDisabled}
            className={`${fitViewport ? 'min-h-14' : 'min-h-20'} rounded border border-fd-green bg-fd-green/15 text-xl font-bold uppercase tracking-wide text-fd-green transition-colors hover:bg-fd-green/25 disabled:cursor-not-allowed disabled:opacity-40`}
          >
            {confirmLocked ? confirmLockedLabel : busy ? 'Saving…' : confirmLabel}
          </button>
        </div>
        {finishAction && (
          <div className={fitViewport ? 'mt-2' : 'mt-3'}>
            <button
              type="button"
              data-testid="kiosk-qty-finish"
              onClick={finishAction.onFinish}
              disabled={busy || Boolean(finishAction.disabled)}
              aria-describedby={finishAction.reason ? 'crew-complete-blocked' : undefined}
              className={`${fitViewport ? 'min-h-14' : 'min-h-16'} w-full rounded border border-fd-green bg-fd-green/15 text-xl font-bold uppercase tracking-wide text-fd-green transition-colors hover:bg-fd-green/25 disabled:cursor-not-allowed disabled:opacity-40`}
            >
              {finishAction.label}
            </button>
            {finishAction.reason && (
              <p id="crew-complete-blocked" className="mt-1 text-center text-sm text-fd-amber">
                {finishAction.reason}
              </p>
            )}
          </div>
        )}
      </div>
    </section>
  );
}
