import React, { useCallback, useEffect, useId, useLayoutEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { EllipsisHorizontalIcon } from '@heroicons/react/24/outline';

export interface OverflowMenuItem {
  key: string;
  label: string;
  onSelect: () => void;
  icon?: React.ComponentType<{ className?: string }>;
  disabled?: boolean;
  /** Renders the item red (Delete). */
  danger?: boolean;
}

export interface OverflowMenuProps {
  items: OverflowMenuItem[];
  /** Accessible name of the trigger, e.g. `More actions for WO-1001`. */
  label: string;
  className?: string;
}

const MENU_WIDTH = 208;

/**
 * A "⋯" button that opens a short action menu.
 *
 * The menu is portaled to `document.body` (like `<ComboBox>`'s listbox) because its
 * first caller sits in a `<DataTable>` row inside an `overflow-x-auto` wrapper, which
 * would clip an in-flow menu on the last rows. It sits at `z-[55]`: above the fixed
 * `z-50` sidebar, below `<Modal>`'s `z-[60]`, so a dialog an item opens covers it.
 *
 * Escape is handled by a capture-phase `window` listener for the same reason
 * ComboBox does it: a React `stopPropagation()` cannot sit between two portals'
 * window listeners. It closes the menu and returns focus to the trigger. Scrolling
 * or resizing re-positions it against its trigger; it closes only once the trigger
 * has scrolled out of the viewport.
 */
export function OverflowMenu({ items, label, className = '' }: OverflowMenuProps) {
  const [open, setOpen] = useState(false);
  const [position, setPosition] = useState<{ top: number; left: number } | null>(null);
  const triggerRef = useRef<HTMLButtonElement>(null);
  const menuRef = useRef<HTMLDivElement>(null);
  const menuId = useId();

  const close = useCallback((restoreFocus: boolean) => {
    setOpen(false);
    setPosition(null);
    if (restoreFocus) triggerRef.current?.focus();
  }, []);

  const measure = useCallback(() => {
    const trigger = triggerRef.current;
    if (!trigger) return;
    const rect = trigger.getBoundingClientRect();
    // The row scrolled out of view: a menu pointing at nothing is worse than none.
    if (rect.bottom < 0 || rect.top > window.innerHeight) {
      setOpen(false);
      setPosition(null);
      return;
    }
    const menuHeight = menuRef.current?.offsetHeight ?? items.length * 36 + 8;
    const below = rect.bottom + 4;
    const top =
      below + menuHeight > window.innerHeight && rect.top - menuHeight - 4 > 0 ? rect.top - menuHeight - 4 : below;
    const left = Math.max(8, Math.min(rect.right - MENU_WIDTH, window.innerWidth - MENU_WIDTH - 8));
    setPosition(prev => (prev && prev.top === top && prev.left === left ? prev : { top, left }));
  }, [items.length]);

  useLayoutEffect(() => {
    if (open) measure();
  }, [open, measure]);

  useEffect(() => {
    // Wait for the measured position: focusing the menu while it is still parked
    // off-screen would scroll the page, and a scroll closes the menu.
    if (!open || !position) return;
    const firstEnabled = menuRef.current?.querySelector<HTMLButtonElement>('[role="menuitem"]:not([disabled])');
    firstEnabled?.focus({ preventScroll: true });
  }, [open, position]);

  useEffect(() => {
    if (!open) return;
    const onKey = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        event.stopPropagation();
        event.preventDefault();
        close(true);
      }
    };
    const onPointer = (event: MouseEvent) => {
      const target = event.target as Node;
      if (menuRef.current?.contains(target) || triggerRef.current?.contains(target)) return;
      close(false);
    };
    // Scrolling or resizing moves the menu with its row instead of closing it: a
    // click often lands while the page is still settling from a scroll.
    let frame = 0;
    const onMove = () => {
      cancelAnimationFrame(frame);
      frame = requestAnimationFrame(measure);
    };
    window.addEventListener('keydown', onKey, true);
    document.addEventListener('mousedown', onPointer);
    window.addEventListener('resize', onMove);
    window.addEventListener('scroll', onMove, true);
    return () => {
      window.removeEventListener('keydown', onKey, true);
      document.removeEventListener('mousedown', onPointer);
      window.removeEventListener('resize', onMove);
      window.removeEventListener('scroll', onMove, true);
      cancelAnimationFrame(frame);
    };
  }, [open, close, measure]);

  const onMenuKeyDown = (event: React.KeyboardEvent<HTMLDivElement>) => {
    const buttons = Array.from(
      menuRef.current?.querySelectorAll<HTMLButtonElement>('[role="menuitem"]:not([disabled])') ?? []
    );
    if (buttons.length === 0) return;
    const index = buttons.indexOf(document.activeElement as HTMLButtonElement);
    let next = -1;
    if (event.key === 'ArrowDown') next = (index + 1) % buttons.length;
    else if (event.key === 'ArrowUp') next = (index - 1 + buttons.length) % buttons.length;
    else if (event.key === 'Home') next = 0;
    else if (event.key === 'End') next = buttons.length - 1;
    else if (event.key === 'Tab') {
      close(false);
      return;
    }
    if (next >= 0) {
      event.preventDefault();
      buttons[next].focus({ preventScroll: true });
    }
  };

  if (items.length === 0) return null;

  return (
    <>
      <button
        ref={triggerRef}
        type="button"
        className={`p-1 rounded text-surface-400 hover:text-werco-600 hover:bg-werco-50 transition-colors ${className}`}
        aria-label={label}
        title="More actions"
        aria-haspopup="menu"
        aria-expanded={open}
        aria-controls={open ? menuId : undefined}
        onClick={() => setOpen((value) => !value)}
      >
        <EllipsisHorizontalIcon className="h-5 w-5" aria-hidden="true" />
      </button>
      {open &&
        createPortal(
          <div
            ref={menuRef}
            id={menuId}
            role="menu"
            aria-label={label}
            tabIndex={-1}
            onKeyDown={onMenuKeyDown}
            // A click inside must not reach a row's click-through handler: React
            // bubbles portal events through the component tree, not the DOM.
            onClick={(event) => event.stopPropagation()}
            className="fixed z-[55] border border-fd-line bg-fd-panel py-1 shadow-lg"
            style={{
              top: position?.top ?? -9999,
              left: position?.left ?? -9999,
              width: MENU_WIDTH,
            }}
          >
            {items.map((item) => {
              const Icon = item.icon;
              return (
                <button
                  key={item.key}
                  type="button"
                  role="menuitem"
                  disabled={item.disabled}
                  onClick={() => {
                    // Focus the trigger BEFORE the action runs: a dialog it opens
                    // records document.activeElement to restore on close, and the
                    // menu item is about to unmount.
                    close(true);
                    item.onSelect();
                  }}
                  className={`flex w-full items-center gap-2 px-3 py-2 text-left text-sm transition-colors disabled:cursor-not-allowed disabled:opacity-50 focus:outline-none ${
                    item.danger
                      ? 'text-red-400 hover:bg-red-500/10 focus:bg-red-500/10'
                      : 'text-surface-700 hover:bg-slate-700/40 focus:bg-slate-700/40'
                  }`}
                >
                  {Icon && <Icon className="h-4 w-4 shrink-0" aria-hidden="true" />}
                  {item.label}
                </button>
              );
            })}
          </div>,
          document.body
        )}
    </>
  );
}

export default OverflowMenu;
