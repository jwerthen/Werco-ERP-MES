/**
 * OverflowMenu — the "⋯" row action menu.
 *
 * What the Work Orders list depends on: the trigger is named per row, the menu
 * portals out of the table, keyboard users can reach and leave it (focus moves in on
 * open, arrows wrap, Escape returns focus to the trigger), choosing an item closes
 * the menu BEFORE running the action (so a dialog the action opens isn't sitting
 * under a stale menu), and a click inside never reaches the row's click-through.
 */

import React from 'react';
import { act, fireEvent, render, screen, within } from '@testing-library/react';
import { OverflowMenu, OverflowMenuItem } from './OverflowMenu';

const LABEL = 'More actions for WO-1001';

function makeItems(overrides: Partial<Record<'duplicate' | 'template' | 'delete', Partial<OverflowMenuItem>>> = {}) {
  const onDuplicate = jest.fn();
  const onTemplate = jest.fn();
  const onDelete = jest.fn();
  const items: OverflowMenuItem[] = [
    { key: 'duplicate', label: 'Duplicate', onSelect: onDuplicate, ...overrides.duplicate },
    { key: 'template', label: 'Save as template', onSelect: onTemplate, ...overrides.template },
    { key: 'delete', label: 'Delete', danger: true, onSelect: onDelete, ...overrides.delete },
  ];
  return { items, onDuplicate, onTemplate, onDelete };
}

const trigger = () => screen.getByRole('button', { name: LABEL });
const openMenu = () => {
  fireEvent.click(trigger());
  return screen.getByRole('menu', { name: LABEL });
};

describe('OverflowMenu', () => {
  it('renders a labelled, collapsed trigger and no menu until clicked', () => {
    const { items } = makeItems();
    render(<OverflowMenu items={items} label={LABEL} />);

    expect(trigger()).toHaveAttribute('title', 'More actions');
    expect(trigger()).toHaveAttribute('aria-haspopup', 'menu');
    expect(trigger()).toHaveAttribute('aria-expanded', 'false');
    expect(trigger()).not.toHaveAttribute('aria-controls');
    expect(screen.queryByRole('menu')).not.toBeInTheDocument();
  });

  it('opens a portaled menu of text-labelled items wired to the trigger, and toggles shut', () => {
    const { items } = makeItems();
    const { container } = render(<OverflowMenu items={items} label={LABEL} />);

    const menu = openMenu();
    expect(trigger()).toHaveAttribute('aria-expanded', 'true');
    expect(trigger()).toHaveAttribute('aria-controls', menu.id);
    // Portaled to document.body, out of the component's own subtree (a table's
    // overflow wrapper would otherwise clip it).
    expect(container).not.toContainElement(menu);
    expect(document.body).toContainElement(menu);
    expect(
      within(menu)
        .getAllByRole('menuitem')
        .map(el => el.textContent)
    ).toEqual(['Duplicate', 'Save as template', 'Delete']);

    fireEvent.click(trigger());
    expect(screen.queryByRole('menu')).not.toBeInTheDocument();
    expect(trigger()).toHaveAttribute('aria-expanded', 'false');
  });

  it('moves focus to the first enabled item on open', () => {
    const { items } = makeItems({ duplicate: { disabled: true } });
    render(<OverflowMenu items={items} label={LABEL} />);

    const menu = openMenu();
    expect(within(menu).getByRole('menuitem', { name: 'Save as template' })).toHaveFocus();
  });

  it('closes on Escape and returns focus to the trigger', () => {
    const { items } = makeItems();
    render(<OverflowMenu items={items} label={LABEL} />);

    const menu = openMenu();
    fireEvent.keyDown(menu, { key: 'Escape' });
    expect(screen.queryByRole('menu')).not.toBeInTheDocument();
    expect(trigger()).toHaveFocus();
  });

  it('stops Escape before a window-level listener (e.g. an enclosing Modal) sees it', () => {
    const { items } = makeItems();
    const outer = jest.fn();
    window.addEventListener('keydown', outer);
    try {
      render(<OverflowMenu items={items} label={LABEL} />);
      fireEvent.keyDown(openMenu(), { key: 'Escape' });
      expect(outer).not.toHaveBeenCalled();
    } finally {
      window.removeEventListener('keydown', outer);
    }
  });

  it('arrow keys move focus through enabled items and wrap; Home/End jump', () => {
    const { items } = makeItems({ template: { disabled: true } });
    render(<OverflowMenu items={items} label={LABEL} />);

    const menu = openMenu();
    const duplicate = within(menu).getByRole('menuitem', { name: 'Duplicate' });
    const del = within(menu).getByRole('menuitem', { name: 'Delete' });
    expect(duplicate).toHaveFocus();

    // The disabled item is skipped.
    fireEvent.keyDown(menu, { key: 'ArrowDown' });
    expect(del).toHaveFocus();
    // Wraps forward…
    fireEvent.keyDown(menu, { key: 'ArrowDown' });
    expect(duplicate).toHaveFocus();
    // …and backward.
    fireEvent.keyDown(menu, { key: 'ArrowUp' });
    expect(del).toHaveFocus();
    fireEvent.keyDown(menu, { key: 'Home' });
    expect(duplicate).toHaveFocus();
    fireEvent.keyDown(menu, { key: 'End' });
    expect(del).toHaveFocus();
  });

  it('choosing an item returns focus to the trigger BEFORE the action runs, so a dialog it opens can restore focus there', () => {
    let focusedDuringAction: Element | null = null;
    const { items } = makeItems({
      duplicate: { onSelect: () => { focusedDuringAction = document.activeElement; } },
    });
    render(<OverflowMenu items={items} label={LABEL} />);

    const menu = openMenu();
    fireEvent.click(within(menu).getByRole('menuitem', { name: 'Duplicate' }));

    // <Modal> captures document.activeElement on open and restores it on close; a
    // menu item about to unmount would leave it nowhere to return to.
    expect(focusedDuringAction).toBe(trigger());
    expect(screen.queryByRole('menu')).not.toBeInTheDocument();
    expect(trigger()).toHaveFocus();
  });

  it('Tab closes the menu without trapping focus', () => {
    const { items } = makeItems();
    render(<OverflowMenu items={items} label={LABEL} />);

    fireEvent.keyDown(openMenu(), { key: 'Tab' });
    expect(screen.queryByRole('menu')).not.toBeInTheDocument();
  });

  it('clicking an item closes the menu and calls only that item’s onSelect, once', () => {
    const { items, onDuplicate, onTemplate, onDelete } = makeItems();
    render(<OverflowMenu items={items} label={LABEL} />);

    fireEvent.click(within(openMenu()).getByRole('menuitem', { name: 'Save as template' }));

    expect(onTemplate).toHaveBeenCalledTimes(1);
    expect(onDuplicate).not.toHaveBeenCalled();
    expect(onDelete).not.toHaveBeenCalled();
    expect(screen.queryByRole('menu')).not.toBeInTheDocument();
    expect(trigger()).toHaveAttribute('aria-expanded', 'false');
  });

  it('a disabled item cannot be chosen', () => {
    const { items, onDelete } = makeItems({ delete: { disabled: true } });
    render(<OverflowMenu items={items} label={LABEL} />);

    const menu = openMenu();
    const del = within(menu).getByRole('menuitem', { name: 'Delete' });
    expect(del).toBeDisabled();
    fireEvent.click(del);
    expect(onDelete).not.toHaveBeenCalled();
    expect(screen.getByRole('menu')).toBeInTheDocument();
  });

  it('renders nothing at all with zero items', () => {
    const { container } = render(<OverflowMenu items={[]} label={LABEL} />);
    expect(container).toBeEmptyDOMElement();
    expect(screen.queryByRole('button')).not.toBeInTheDocument();
  });

  it('closes on an outside mousedown but not on a mousedown inside the menu', () => {
    const { items } = makeItems();
    render(
      <div>
        <OverflowMenu items={items} label={LABEL} />
        <p>elsewhere</p>
      </div>
    );

    const menu = openMenu();
    fireEvent.mouseDown(within(menu).getByRole('menuitem', { name: 'Duplicate' }));
    expect(screen.getByRole('menu')).toBeInTheDocument();

    fireEvent.mouseDown(screen.getByText('elsewhere'));
    expect(screen.queryByRole('menu')).not.toBeInTheDocument();
  });

  it('opening does not close itself through the focus → page-scroll path', () => {
    // A real browser scrolls the page to bring a focused element into view. Focusing
    // an item while the menu was still parked off-screen (top -9999) scrolled the page
    // the instant it opened, and that scroll closed it. jsdom never scrolls on focus,
    // so emulate the browser: a focus without preventScroll scrolls the page. Focus
    // must wait for the measured position and pass preventScroll, and the menu must
    // survive the scroll's re-measure frame.
    const frames: FrameRequestCallback[] = [];
    const rafSpy = jest.spyOn(window, 'requestAnimationFrame').mockImplementation(cb => {
      frames.push(cb);
      return frames.length;
    });
    const flushFrames = () =>
      act(() => {
        frames.splice(0).forEach(cb => cb(0));
      });
    const realFocus = HTMLElement.prototype.focus;
    const focusCalls: Array<{ el: HTMLElement; preventScroll: boolean; top: string }> = [];
    const focusSpy = jest.spyOn(HTMLElement.prototype, 'focus').mockImplementation(function (
      this: HTMLElement,
      options?: FocusOptions
    ) {
      const menu = this.closest('[role="menu"]') as HTMLElement | null;
      focusCalls.push({ el: this, preventScroll: Boolean(options?.preventScroll), top: menu?.style.top ?? '' });
      if (menu && !options?.preventScroll) fireEvent.scroll(document);
      realFocus.call(this, options);
    });
    try {
      const { items } = makeItems();
      render(<OverflowMenu items={items} label={LABEL} />);

      const menu = openMenu();
      expect(screen.getByRole('menu', { name: LABEL })).toBe(menu);
      const itemFocus = focusCalls.filter(call => menu.contains(call.el));
      expect(itemFocus).toHaveLength(1);
      expect(itemFocus[0].preventScroll).toBe(true);
      // Focus waited for the measured position, never the off-screen parking spot.
      expect(itemFocus[0].top).not.toBe('-9999px');
      expect(within(menu).getByRole('menuitem', { name: 'Duplicate' })).toHaveFocus();
      flushFrames();
      expect(screen.getByRole('menu', { name: LABEL })).toBe(menu);
    } finally {
      focusSpy.mockRestore();
      rafSpy.mockRestore();
    }
  });

  it('re-opening after a close measures and focuses again', () => {
    const { items } = makeItems();
    render(<OverflowMenu items={items} label={LABEL} />);

    fireEvent.keyDown(openMenu(), { key: 'Escape' });
    expect(trigger()).toHaveFocus();
    const menu = openMenu();
    expect(menu.style.top).not.toBe('-9999px');
    expect(within(menu).getByRole('menuitem', { name: 'Duplicate' })).toHaveFocus();
  });

  describe('scroll and resize follow the trigger instead of closing', () => {
    let frames: FrameRequestCallback[] = [];

    beforeEach(() => {
      frames = [];
      jest.spyOn(window, 'requestAnimationFrame').mockImplementation(cb => {
        frames.push(cb);
        return frames.length;
      });
      jest.spyOn(window, 'cancelAnimationFrame').mockImplementation(() => undefined);
    });
    afterEach(() => jest.restoreAllMocks());

    const rectAt = (top: number): DOMRect =>
      ({
        top,
        bottom: top + 24,
        left: 400,
        right: 424,
        width: 24,
        height: 24,
        x: 400,
        y: top,
        toJSON: () => ({}),
      }) as DOMRect;

    it('a page scroll while the trigger is in view keeps the menu open and moves it with the row', () => {
      const { items } = makeItems();
      render(<OverflowMenu items={items} label={LABEL} />);
      const rect = jest.spyOn(trigger(), 'getBoundingClientRect').mockReturnValue(rectAt(100));

      const menu = openMenu();
      expect(menu.style.top).toBe('128px'); // trigger bottom 124 + 4

      rect.mockReturnValue(rectAt(300));
      fireEvent.scroll(document);
      // Nothing moves until the frame runs; then it follows the trigger.
      expect(menu.style.top).toBe('128px');
      runFrames();
      expect(screen.getByRole('menu', { name: LABEL })).toBe(menu);
      expect(menu.style.top).toBe('328px');

      // A scroll inside the menu itself is harmless too.
      fireEvent.scroll(menu);
      runFrames();
      expect(screen.getByRole('menu', { name: LABEL })).toBe(menu);
    });

    it('closes once a scroll carries the trigger fully above the viewport', () => {
      const { items } = makeItems();
      render(<OverflowMenu items={items} label={LABEL} />);
      const rect = jest.spyOn(trigger(), 'getBoundingClientRect').mockReturnValue(rectAt(100));
      openMenu();

      rect.mockReturnValue(rectAt(-25)); // bottom -1
      fireEvent.scroll(document);
      expect(screen.getByRole('menu')).toBeInTheDocument();
      runFrames();
      expect(screen.queryByRole('menu')).not.toBeInTheDocument();
      expect(trigger()).toHaveAttribute('aria-expanded', 'false');
    });

    it('closes once a resize leaves the trigger below the viewport, but not while it is partly visible', () => {
      const { items } = makeItems();
      render(<OverflowMenu items={items} label={LABEL} />);
      const rect = jest.spyOn(trigger(), 'getBoundingClientRect').mockReturnValue(rectAt(100));
      openMenu();

      // Top edge exactly at the bottom of the viewport: still (just) on screen.
      rect.mockReturnValue(rectAt(window.innerHeight));
      fireEvent(window, new Event('resize'));
      runFrames();
      expect(screen.getByRole('menu')).toBeInTheDocument();

      rect.mockReturnValue(rectAt(window.innerHeight + 1));
      fireEvent(window, new Event('resize'));
      runFrames();
      expect(screen.queryByRole('menu')).not.toBeInTheDocument();
    });

    function runFrames() {
      act(() => {
        frames.splice(0).forEach(cb => cb(0));
      });
    }
  });

  it('a click inside the portaled menu does not bubble to an ancestor onClick', () => {
    // React bubbles portal events through the COMPONENT tree, so without the
    // menu's stopPropagation a row's click-through would fire on every choice.
    const { items, onDuplicate } = makeItems();
    const rowClick = jest.fn();
    render(
      // Same shape as a clickable table row's wrapper.
      <div role="presentation" onClick={rowClick} onKeyDown={() => undefined}>
        <OverflowMenu items={items} label={LABEL} />
      </div>
    );

    fireEvent.click(trigger());
    rowClick.mockClear(); // the trigger itself sits in the row; only the menu is under test
    const menu = screen.getByRole('menu', { name: LABEL });
    fireEvent.click(menu);
    fireEvent.click(within(menu).getByRole('menuitem', { name: 'Duplicate' }));

    expect(onDuplicate).toHaveBeenCalledTimes(1);
    expect(rowClick).not.toHaveBeenCalled();
  });
});
