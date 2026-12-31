import React, { useCallback, useEffect, useId, useMemo, useRef, useState } from 'react';
import { MagnifyingGlassIcon, XMarkIcon } from '@heroicons/react/24/outline';
import { FormField } from '../ui';
import type { WorkOrderOperation } from '../../types';
import {
  buildWorkOrderJumpMatches,
  filterWorkOrderJumpMatches,
  type WorkOrderJumpMatch,
} from '../../utils/workOrderJumpSearch';

/** Closed Hank stays mounted with role=dialog, hidden, and display:none. */
function shownDialogOpen(): boolean {
  return Array.from(document.querySelectorAll<HTMLElement>('[role="dialog"]')).some(el => {
    if (el.hidden || el.closest('[hidden]')) return false;
    if (el.getAttribute('aria-hidden') === 'true' || el.closest('[aria-hidden="true"]')) return false;
    const style = window.getComputedStyle(el);
    return style.display !== 'none' && style.visibility !== 'hidden';
  });
}

export interface WorkOrderJumpSearchProps {
  operations: readonly WorkOrderOperation[];
  /** True when the job has laser nests: the label and empty copy talk about nests. */
  nestJob: boolean;
  onJump: (match: WorkOrderJumpMatch) => void;
  onClearHighlight?: () => void;
}

/**
 * Instant, client-side jump search for a work order's nests or operations.
 * Typing narrows the match list; picking a row (or Enter) asks the page to
 * scroll to that nest / operation and highlight it. Esc clears.
 */
export function WorkOrderJumpSearch({ operations, nestJob, onJump, onClearHighlight }: WorkOrderJumpSearchProps) {
  const [query, setQuery] = useState('');
  const [resultsOpen, setResultsOpen] = useState(false);
  const inputRef = useRef<HTMLInputElement>(null);
  const listId = useId();
  const matches = useMemo(() => buildWorkOrderJumpMatches(operations), [operations]);
  const results = useMemo(() => filterWorkOrderJumpMatches(matches, query), [matches, query]);
  const label = nestJob ? 'Find a nest or operation' : 'Find an operation';
  const help = nestJob
    ? 'Nest name, CNC number, program name, or part number. Enter jumps to the first match. Esc clears.'
    : 'Operation name, number, or part number. Enter jumps to the first match. Esc clears.';

  const clear = useCallback(() => {
    setQuery('');
    setResultsOpen(false);
    onClearHighlight?.();
  }, [onClearHighlight]);

  const jumpTo = (match: WorkOrderJumpMatch) => {
    setResultsOpen(false);
    onJump(match);
    inputRef.current?.focus();
  };

  const jumpFirst = () => {
    if (results[0]) jumpTo(results[0]);
  };

  // Clicking a match unmounts the focused result button, so focus leaves the
  // input. Esc still has to clear, including after that click.
  useEffect(() => {
    if (!query) return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key !== 'Escape' || event.defaultPrevented) return;
      if (shownDialogOpen()) return;
      const target = event.target;
      if (target instanceof HTMLElement && target !== inputRef.current) {
        const tag = target.tagName;
        if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT' || target.isContentEditable) return;
      }
      event.preventDefault();
      clear();
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [clear, query]);

  return (
    <div className="mb-3" data-testid="wo-jump-search">
      <FormField label={label} help={help}>
        {field => (
          <div className="relative">
            <MagnifyingGlassIcon
              aria-hidden="true"
              className="pointer-events-none absolute left-3 top-1/2 h-5 w-5 -translate-y-1/2 text-fd-mute"
            />
            <input
              {...field}
              ref={inputRef}
              type="search"
              value={query}
              autoComplete="off"
              enterKeyHint="go"
              placeholder={nestJob ? 'Nest, CNC#, program, or part' : 'Operation or part'}
              aria-controls={resultsOpen && query.trim() ? listId : undefined}
              aria-autocomplete="list"
              className="input min-h-11 w-full py-2 pl-10 pr-12 text-base [&::-webkit-search-cancel-button]:hidden"
              onChange={event => {
                const next = event.target.value;
                // Chrome clears a type=search field on Escape. If a shown dialog
                // owns that key, still drop the highlight so it cannot outlive the query.
                if (!next) {
                  clear();
                  return;
                }
                setQuery(next);
                setResultsOpen(true);
              }}
              onKeyDown={event => {
                if (event.key === 'Enter') {
                  event.preventDefault();
                  jumpFirst();
                } else if (event.key === 'Escape') {
                  // Leave the key for the dialog. Do not preventDefault: Modal and
                  // Hank skip Escape once it is already prevented.
                  if (shownDialogOpen()) return;
                  event.preventDefault();
                  clear();
                }
              }}
            />
            {query ? (
              <button
                type="button"
                onClick={clear}
                aria-label="Clear search"
                className="absolute right-1 top-1/2 inline-flex min-h-11 min-w-11 -translate-y-1/2 items-center justify-center rounded-sm text-fd-mute hover:text-fd-ink focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-fd-blue"
              >
                <XMarkIcon aria-hidden="true" className="h-5 w-5" />
              </button>
            ) : null}
          </div>
        )}
      </FormField>

      {resultsOpen && query.trim() ? (
        <div className="mt-2">
          <p className="sr-only" role="status">
            {results.length === 0
              ? 'No matches'
              : `${results.length} ${results.length === 1 ? 'match' : 'matches'}`}
          </p>
          {results.length === 0 ? (
            <p className="rounded-sm border border-fd-line bg-fd-sunken px-3 py-3 text-sm text-fd-mute">
              No nest or operation matches that search.
            </p>
          ) : (
            <ul
              id={listId}
              aria-label={nestJob ? 'Matching nests and operations' : 'Matching operations'}
              className="max-h-64 divide-y divide-fd-line overflow-y-auto rounded-sm border border-fd-line bg-fd-sunken"
            >
              {results.map(match => (
                <li key={match.key}>
                  <button
                    type="button"
                    onClick={() => jumpTo(match)}
                    className="flex min-h-11 w-full flex-col items-start justify-center px-3 py-2 text-left hover:bg-slate-800/70 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-fd-blue"
                  >
                    <span className="font-mono text-sm font-semibold text-fd-ink">{match.title}</span>
                    {match.subtitle ? <span className="text-xs text-fd-mute">{match.subtitle}</span> : null}
                  </button>
                </li>
              ))}
            </ul>
          )}
        </div>
      ) : null}
    </div>
  );
}

export default WorkOrderJumpSearch;
