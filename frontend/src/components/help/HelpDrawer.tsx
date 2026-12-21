import React, { useEffect, useLayoutEffect, useRef } from 'react';
import { Link, useLocation } from 'react-router-dom';
import { BookOpenIcon, XMarkIcon } from '@heroicons/react/24/outline';
import { useAuth } from '../../context/AuthContext';
import { useHelp } from '../../context/HelpContext';
import { HELP_GUIDES, getHelpGuide } from '../../help/catalog';
import MarkdownView from '../../help/MarkdownView';
import { isKioskMode } from '../../utils/kiosk';

const FOCUSABLE_SELECTOR = [
  'a[href]',
  'button:not([disabled])',
  'textarea:not([disabled])',
  'input:not([disabled])',
  'select:not([disabled])',
  '[tabindex]:not([tabindex="-1"])',
].join(',');

function getFocusable(container: HTMLElement): HTMLElement[] {
  return Array.from(container.querySelectorAll<HTMLElement>(FOCUSABLE_SELECTOR)).filter(
    el => el.offsetParent !== null || el === document.activeElement
  );
}

function dialogIsShown(el: HTMLElement): boolean {
  if (el.hidden || el.closest('[hidden]')) return false;
  if (el.getAttribute('aria-hidden') === 'true' || el.closest('[aria-hidden="true"]')) return false;
  const style = window.getComputedStyle(el);
  return style.display !== 'none' && style.visibility !== 'hidden';
}

function explicitStackingZIndex(el: HTMLElement): number | null {
  let node: HTMLElement | null = el;
  while (node && node !== document.documentElement) {
    const raw = window.getComputedStyle(node).zIndex;
    if (raw !== 'auto' && raw !== '') {
      const value = Number(raw);
      if (!Number.isNaN(value)) return value;
    }
    node = node.parentElement;
  }
  return null;
}

function overlayIsAboveHelp(helpRoot: HTMLElement, overlay: HTMLElement): boolean {
  const helpZ = explicitStackingZIndex(helpRoot);
  const overlayZ = explicitStackingZIndex(overlay);
  if (helpZ !== null && overlayZ !== null && helpZ !== overlayZ) return overlayZ > helpZ;
  // Equal or unknown z-index: later in the document paints on top.
  return Boolean(helpRoot.compareDocumentPosition(overlay) & Node.DOCUMENT_POSITION_FOLLOWING);
}

/** Search, shortcuts, and page dialogs sit above Help; Escape should close those first. */
function overlayOpenAboveHelp(helpRoot: HTMLElement | null): boolean {
  if (!helpRoot) return false;
  return Array.from(document.querySelectorAll<HTMLElement>('[role="dialog"], [aria-modal="true"]')).some(
    el => !helpRoot.contains(el) && dialogIsShown(el) && overlayIsAboveHelp(helpRoot, el)
  );
}

export default function HelpDrawer() {
  const { isOpen, guideId, closeHelp, setGuideId, restoreHelpTours } = useHelp();
  const { isAuthenticated } = useAuth();
  const location = useLocation();
  const kiosk = isKioskMode(location.pathname, location.search) || location.pathname.startsWith('/kiosk');
  const guide = getHelpGuide(guideId) ?? HELP_GUIDES[0];
  const previousPath = useRef(location.pathname);
  const wasAuthenticated = useRef(isAuthenticated);
  const drawerRef = useRef<HTMLDivElement | null>(null);
  const panelRef = useRef<HTMLElement | null>(null);
  const restoreHelpToursRef = useRef(restoreHelpTours);
  restoreHelpToursRef.current = restoreHelpTours;

  useEffect(() => {
    if (!isOpen) return;
    const onKey = (event: KeyboardEvent) => {
      if (event.key !== 'Escape' || event.defaultPrevented) return;
      // Ctrl+K / Ctrl+/ can open search or shortcuts above Help. One Escape
      // must close that overlay only, not Help underneath it. A dialog left
      // open behind the drawer (notifications, Hank) must not steal Escape.
      if (overlayOpenAboveHelp(drawerRef.current)) return;
      event.preventDefault();
      event.stopPropagation();
      closeHelp();
    };
    window.addEventListener('keydown', onKey, true);
    return () => window.removeEventListener('keydown', onKey, true);
  }, [isOpen, closeHelp]);

  // HelpProvider sits above the router, so a path change or sign-out would
  // otherwise leave the overlay sitting on the next screen, including the
  // kiosk badge login after idle logout. Query-string rewrites on the same
  // page (BOM selecting its first record, Shop Floor stripping ?scan=) are
  // not a navigation away, so Help stays open and kiosk badge capture stays
  // paused.
  useEffect(() => {
    if (previousPath.current !== location.pathname) {
      previousPath.current = location.pathname;
      closeHelp();
    }
  }, [location.pathname, closeHelp]);

  useEffect(() => {
    if (wasAuthenticated.current && !isAuthenticated) closeHelp();
    wasAuthenticated.current = isAuthenticated;
  }, [isAuthenticated, closeHelp]);

  // aria-modal is not enough: move focus into the drawer, keep Tab inside it,
  // and restore the trigger so a keyboard user cannot operate the kiosk or
  // shop-floor controls behind the overlay.
  useLayoutEffect(() => {
    if (!isOpen) return undefined;
    const previouslyFocused = document.activeElement as HTMLElement | null;
    const panel = panelRef.current;
    if (panel) {
      const focusable = getFocusable(panel);
      (focusable[0] ?? panel).focus();
    }

    const handleFocusTrap = (event: KeyboardEvent) => {
      if (event.key !== 'Tab') return;
      const current = panelRef.current;
      if (!current) return;
      const focusable = getFocusable(current);
      if (focusable.length === 0) {
        event.preventDefault();
        current.focus();
        return;
      }
      const first = focusable[0];
      const last = focusable[focusable.length - 1];
      const activeEl = document.activeElement as HTMLElement | null;
      if (event.shiftKey) {
        if (activeEl === first || !current.contains(activeEl)) {
          event.preventDefault();
          last.focus();
        }
      } else if (activeEl === last || !current.contains(activeEl)) {
        event.preventDefault();
        first.focus();
      }
    };

    document.addEventListener('keydown', handleFocusTrap);
    return () => {
      document.removeEventListener('keydown', handleFocusTrap);
      if (previouslyFocused && typeof previouslyFocused.focus === 'function' && document.contains(previouslyFocused)) {
        previouslyFocused.focus();
        return;
      }
      // Opening Help from Help & Tours focuses a menu item that then unmounts.
      // Restore that trigger only for Help opened from the menu. A navigation
      // close after some other opener unmounts must not jump to Help & Tours.
      if (!restoreHelpToursRef.current) return;
      const helpToursTrigger = document.querySelector<HTMLElement>('[data-tour="help-menu"]');
      if (helpToursTrigger && typeof helpToursTrigger.focus === 'function') {
        helpToursTrigger.focus();
      }
    };
  }, [isOpen]);

  if (!isOpen) return null;

  return (
    <div ref={drawerRef} className="fixed inset-0 z-[60]" data-testid="help-drawer">
      <button
        type="button"
        tabIndex={-1}
        className="absolute inset-0 bg-black/50"
        aria-label="Close help"
        onClick={closeHelp}
      />
      <aside
        ref={panelRef}
        role="dialog"
        aria-modal="true"
        aria-labelledby="help-drawer-title"
        tabIndex={-1}
        className="absolute inset-y-0 right-0 flex w-full max-w-xl flex-col border-l border-fd-line bg-fd-panel shadow-xl"
      >
        <header className="flex items-start justify-between gap-3 border-b border-fd-line bg-fd-raised px-4 py-3">
          <div>
            <p className="font-mono text-[10px] uppercase tracking-[0.14em] text-fd-mute">Help Center</p>
            <h2 id="help-drawer-title" className="text-lg font-bold text-fd-ink">
              {guide.title}
            </h2>
          </div>
          <button
            type="button"
            onClick={closeHelp}
            aria-label="Close help drawer"
            className="rounded p-1 text-fd-mute hover:bg-white/5 hover:text-fd-ink"
          >
            <XMarkIcon className="h-5 w-5" />
          </button>
        </header>

        <div className="flex gap-2 overflow-x-auto border-b border-fd-line px-3 py-2">
          {HELP_GUIDES.map(item => (
            <button
              key={item.id}
              type="button"
              onClick={() => setGuideId(item.id)}
              className={`shrink-0 rounded-[3px] border px-2.5 py-1.5 text-xs font-medium ${
                item.id === guide.id
                  ? 'border-fd-blue bg-fd-blue/15 text-fd-ink'
                  : 'border-fd-line text-fd-mute hover:text-fd-body'
              }`}
            >
              {item.title}
            </button>
          ))}
        </div>

        <div className="min-h-0 flex-1 overflow-y-auto px-4 py-4">
          <MarkdownView source={guide.markdown} onOpenGuide={id => setGuideId(id as typeof guideId)} />
        </div>

        {!kiosk && (
          <footer className="border-t border-fd-line px-4 py-3">
            <Link
              to={`/help/${guide.id}`}
              onClick={closeHelp}
              className="inline-flex items-center gap-1.5 text-sm text-fd-blue hover:underline"
            >
              <BookOpenIcon className="h-4 w-4" />
              Open Help Center
            </Link>
          </footer>
        )}
      </aside>
    </div>
  );
}
