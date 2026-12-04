import { fireEvent, screen, within } from '@testing-library/react';

/**
 * The Work Orders list keeps Duplicate / Save as template / Delete behind a row's
 * "⋯" `<OverflowMenu>`. The menu portals to `document.body`, so it is found on
 * `screen`, not inside the table the trigger sits in.
 *
 * `scope` is where the trigger is looked up — pass the desktop `<table>`, since the
 * mobile card list mounts too in jsdom and carries its own trigger per row.
 */
export function openRowActionMenu(scope: HTMLElement, workOrderNumber: string): HTMLElement {
  const label = `More actions for ${workOrderNumber}`;
  fireEvent.click(within(scope).getByRole('button', { name: label }));
  return screen.getByRole('menu', { name: label });
}

/** Open the row's "⋯" menu and click the item with this exact label. */
export function chooseRowAction(scope: HTMLElement, workOrderNumber: string, itemLabel: string): void {
  const menu = openRowActionMenu(scope, workOrderNumber);
  fireEvent.click(within(menu).getByRole('menuitem', { name: itemLabel }));
}
