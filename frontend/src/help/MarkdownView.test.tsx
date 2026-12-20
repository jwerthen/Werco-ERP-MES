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
});
