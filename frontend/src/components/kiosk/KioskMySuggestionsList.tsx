import React from 'react';
import type { MySuggestionItem } from '../../types/partChange';
import { formatCentralDate, formatCentralDateTime } from '../../utils/centralTime';
import { formatChangeDate } from '../../utils/partChangeLabels';
import { kioskSuggestionStatus } from './kioskSuggestionStatus';

/** Shown when a response exists but the server withheld its text from this credential. */
export const RESPONSE_WITHHELD_CREW = 'Engineering responded — open it at /kiosk or a desk';
export const RESPONSE_WITHHELD_DESK = 'Engineering responded — open it at a desk';

/**
 * The row title. The FLOOR fallback is "Suggestion on {part_number}" and nothing else — never the
 * description (owner decision Q4), which the payload does not carry anyway. Do not swap this for
 * `changeEntryTitle`: its fallback is the description's first line.
 */
export function mySuggestionTitle(item: Pick<MySuggestionItem, 'title' | 'part_number'>): string {
  const title = (item.title || '').trim();
  if (title) return title;
  const part = (item.part_number || '').trim();
  return part ? `Suggestion on ${part}` : 'Suggestion';
}

/** True when the office has answered, whether or not this credential may read the words. */
export function mySuggestionHasResponse(item: MySuggestionItem): boolean {
  // The server's own answer wins; the field-by-field fallback covers an older API without it.
  if (typeof item.has_response === 'boolean') return item.has_response || Boolean(item.response_text_withheld);
  return Boolean(
    (item.response_text && item.response_text.trim()) ||
    item.responded_at ||
    item.response_on ||
    item.response_text_withheld ||
    item.has_new_response
  );
}

function contextLine(item: MySuggestionItem): string {
  const parts: string[] = [];
  const part = (item.part_number || '').trim();
  if (part) {
    const rev = (item.part_revision || '').trim();
    parts.push(rev ? `${part} Rev ${rev}` : part);
  }
  if (item.work_order_number) parts.push(item.work_order_number);
  const unit = (item.unit_number || '').trim();
  if (unit) parts.push(`Unit ${unit}`);
  return parts.join(' · ');
}

function responseWhen(item: MySuggestionItem): string {
  if (item.responded_at) return formatCentralDateTime(item.responded_at);
  if (item.response_on) return formatChangeDate(item.response_on);
  return '';
}

interface KioskMySuggestionsListProps {
  items: ReadonlyArray<MySuggestionItem>;
  /** What to say when a response exists but its text was withheld (the crew station's badge-only scan). */
  withheldMessage?: string;
  emptyText?: string;
}

/**
 * The operator's own floor suggestions with the office's response (Unit Change Log PR 8), shared
 * by the /kiosk modal and the crew station's "My jobs" sheet. Read-only: nothing here writes.
 *
 * The response text is office free text rendered AS TEXT (`whitespace-pre-wrap`, never HTML), so
 * ASME markup such as `<REF>` shows verbatim. The description is never rendered — the item type
 * does not even carry it.
 */
export default function KioskMySuggestionsList({
  items,
  withheldMessage = RESPONSE_WITHHELD_CREW,
  emptyText = 'You have no suggestions to show.',
}: KioskMySuggestionsListProps) {
  if (items.length === 0) {
    return (
      <p
        data-testid="kiosk-my-suggestions-empty"
        className="rounded-[3px] border border-fd-line bg-fd-sunken px-4 py-3 text-lg text-fd-mute"
      >
        {emptyText}
      </p>
    );
  }

  return (
    <ul className="space-y-2" data-testid="kiosk-my-suggestions-list">
      {items.map(item => {
        const status = kioskSuggestionStatus(item.status);
        const context = contextLine(item);
        const responded = mySuggestionHasResponse(item);
        const text = item.response_text && item.response_text.trim() ? item.response_text : null;
        const when = responseWhen(item);
        const byLine = ['Response', (item.response_by_name || '').trim(), when].filter(Boolean).join(' · ');
        return (
          <li
            key={item.id}
            data-testid={`kiosk-my-suggestion-${item.id}`}
            className={`rounded-[3px] border bg-fd-raised px-4 py-3 ${
              item.has_new_response ? 'border-fd-cyan/70' : 'border-fd-line'
            }`}
          >
            <div className="flex flex-wrap items-center gap-x-3 gap-y-1.5">
              <span className="font-mono text-sm font-bold text-fd-cyan">{item.label}</span>
              <span
                data-testid="kiosk-my-suggestion-status"
                className={`inline-flex items-center rounded-[3px] border px-2 py-0.5 font-mono text-[11px] font-semibold uppercase tracking-[0.08em] ${status.className}`}
              >
                {status.label}
              </span>
              {item.has_new_response && (
                <span
                  data-testid="kiosk-my-suggestion-new"
                  className="inline-flex items-center rounded-[3px] bg-fd-cyan px-2 py-0.5 font-mono text-[11px] font-bold uppercase tracking-[0.1em] text-fd-sunken"
                >
                  New
                </span>
              )}
              <span className="flex-1" />
              {item.created_at && (
                <span className="font-mono text-[11px] uppercase text-fd-mute">
                  Sent {formatCentralDate(item.created_at)}
                </span>
              )}
            </div>
            <p className="mt-1.5 text-lg font-semibold text-fd-ink">{mySuggestionTitle(item)}</p>
            {context && <p className="font-mono text-[13px] text-fd-body">{context}</p>}

            {responded &&
              (text || !item.response_text_withheld ? (
                <div
                  data-testid="kiosk-my-suggestion-response"
                  className="mt-2.5 rounded-[3px] border-l-2 border-fd-cyan bg-fd-panel px-3 py-2"
                >
                  <p className="font-mono text-[11px] font-semibold uppercase tracking-[0.08em] text-fd-cyan">
                    {byLine}
                  </p>
                  {text && <p className="mt-1 whitespace-pre-wrap break-words text-base text-fd-ink">{text}</p>}
                </div>
              ) : (
                <p
                  data-testid="kiosk-my-suggestion-response-withheld"
                  className="mt-2.5 rounded-[3px] border-l-2 border-fd-cyan bg-fd-panel px-3 py-2 text-base text-fd-body"
                >
                  {withheldMessage}
                </p>
              ))}
          </li>
        );
      })}
    </ul>
  );
}
