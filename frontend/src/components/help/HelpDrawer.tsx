import React, { useEffect, useRef } from 'react';
import { Link, useLocation } from 'react-router-dom';
import { BookOpenIcon, XMarkIcon } from '@heroicons/react/24/outline';
import { useAuth } from '../../context/AuthContext';
import { useHelp } from '../../context/HelpContext';
import { HELP_GUIDES, getHelpGuide } from '../../help/catalog';
import MarkdownView from '../../help/MarkdownView';
import { isKioskMode } from '../../utils/kiosk';

export default function HelpDrawer() {
  const { isOpen, guideId, closeHelp, setGuideId } = useHelp();
  const { isAuthenticated } = useAuth();
  const location = useLocation();
  const kiosk = isKioskMode(location.pathname, location.search) || location.pathname.startsWith('/kiosk');
  const guide = getHelpGuide(guideId) ?? HELP_GUIDES[0];
  const routeKey = `${location.pathname}${location.search}`;
  const previousRoute = useRef(routeKey);
  const wasAuthenticated = useRef(isAuthenticated);

  useEffect(() => {
    if (!isOpen) return;
    const onKey = (event: KeyboardEvent) => {
      if (event.key === 'Escape') closeHelp();
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [isOpen, closeHelp]);

  // HelpProvider sits above the router, so a route change or sign-out would
  // otherwise leave the overlay sitting on the next screen, including the
  // kiosk badge login after idle logout.
  useEffect(() => {
    if (previousRoute.current !== routeKey) {
      previousRoute.current = routeKey;
      closeHelp();
    }
  }, [routeKey, closeHelp]);

  useEffect(() => {
    if (wasAuthenticated.current && !isAuthenticated) closeHelp();
    wasAuthenticated.current = isAuthenticated;
  }, [isAuthenticated, closeHelp]);

  if (!isOpen) return null;

  return (
    <div className="fixed inset-0 z-[60]" data-testid="help-drawer">
      <button
        type="button"
        className="absolute inset-0 bg-black/50"
        aria-label="Close help"
        onClick={closeHelp}
      />
      <aside
        role="dialog"
        aria-modal="true"
        aria-labelledby="help-drawer-title"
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
