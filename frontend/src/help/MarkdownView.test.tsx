import React from 'react';
import { fireEvent, render, screen } from '@testing-library/react';
import MarkdownView from './MarkdownView';

describe('MarkdownView heading anchors', () => {
  beforeEach(() => {
    Element.prototype.scrollIntoView = jest.fn();
  });

  it('assigns GitHub-style ids to headings and scrolls the matching section', () => {
    render(
      <MarkdownView
        source={`## Your work queue: what to run first

See [Roles](#roles--permissions).

## Roles & permissions
`}
      />
    );

    expect(screen.getByRole('heading', { name: 'Your work queue: what to run first' })).toHaveAttribute(
      'id',
      'your-work-queue-what-to-run-first'
    );
    expect(screen.getByRole('heading', { name: 'Roles & permissions' })).toHaveAttribute('id', 'roles--permissions');

    fireEvent.click(screen.getByRole('link', { name: 'Roles' }));
    expect(Element.prototype.scrollIntoView).toHaveBeenCalled();
  });

  it('keeps React Router history state when a heading hash is clicked', () => {
    const routerState = { idx: 4, key: 'help-hash', usr: { from: 'help' } };
    window.history.replaceState(routerState, '', '/help/getting-started');

    render(
      <MarkdownView
        source={`See [Roles](#roles--permissions).

## Roles & permissions
`}
      />
    );

    fireEvent.click(screen.getByRole('link', { name: 'Roles' }));

    expect(window.history.state).toEqual(routerState);
    expect(window.location.pathname).toBe('/help/getting-started');
    expect(window.location.hash).toBe('#roles--permissions');

    window.history.replaceState(null, '', '/');
  });

  it('does not scroll a matching id outside the help root', () => {
    const outside = document.createElement('div');
    outside.id = 'roles--permissions';
    outside.scrollIntoView = jest.fn();
    document.body.appendChild(outside);

    render(<MarkdownView source={'See [Roles](#roles--permissions).\n'} />);
    fireEvent.click(screen.getByRole('link', { name: 'Roles' }));

    expect(outside.scrollIntoView).not.toHaveBeenCalled();
    outside.remove();
  });
});
