import React from 'react';
import { render, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import TourHighlight from './TourHighlight';

jest.mock('./TourTooltip', () => ({
  __esModule: true,
  default: () => <div data-testid="tour-tooltip" />,
}));

jest.mock('../../context/TourContext', () => {
  const activeTour = {
    id: 'getting-started',
    steps: [
      {
        target: '[data-testid="tour-target"]',
        title: 'Navigation Sidebar',
        description: 'Access all modules from here.',
        position: 'right' as const,
        path: '/',
      },
    ],
  };
  return {
    __esModule: true,
    useTour: () => ({
      activeTour,
      currentStepIndex: 0,
      isActive: true,
    }),
  };
});

describe('TourHighlight — instrument panel ring', () => {
  const OriginalObserver = global.MutationObserver;

  beforeAll(() => {
    Element.prototype.scrollIntoView = jest.fn();
    global.MutationObserver = class {
      observe() {}
      disconnect() {}
      takeRecords() {
        return [];
      }
    } as unknown as typeof MutationObserver;
  });

  afterAll(() => {
    global.MutationObserver = OriginalObserver;
  });

  it('draws an fd-blue hairline ring around the target', async () => {
    render(
      <MemoryRouter initialEntries={['/']}>
        <div data-testid="tour-target">Sidebar</div>
        <TourHighlight />
      </MemoryRouter>
    );

    await waitFor(() => {
      const ring = document.querySelector('.border-fd-blue.rounded-sm.border-2');
      expect(ring).not.toBeNull();
    });
    expect(document.querySelector('.border-blue-400')).toBeNull();
    expect(document.querySelector('.rounded-xl')).toBeNull();
  });
});
