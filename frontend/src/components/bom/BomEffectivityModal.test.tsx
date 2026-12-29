import React from 'react';
import { render, screen, waitFor } from '@testing-library/react';
import api from '../../services/api';
import BomEffectivityModal from './BomEffectivityModal';

jest.mock('../../services/api', () => ({
  __esModule: true,
  default: {
    auditBomEffectivity: jest.fn(),
    resolveBomEffectivity: jest.fn(),
  },
}));

const mockedApi = api as jest.Mocked<typeof api>;

describe('BomEffectivityModal', () => {
  beforeEach(() => {
    jest.clearAllMocks();
  });

  it('displays resolved effective revision, overlap conflicts, and effectivity audit issues', async () => {
    mockedApi.auditBomEffectivity.mockResolvedValue({
      part_id: 42,
      part_number: 'ASY-EFF-100',
      part_name: 'Effectivity Assembly',
      is_clean: false,
      has_blocking_errors: true,
      error_count: 1,
      warning_count: 1,
      revisions: [
        {
          bom_id: 1,
          revision: 'A',
          status: 'released',
          is_active: false,
          bom_type: 'standard',
          effective_date: '2026-01-01T06:00:00',
          obsolete_date: '2026-06-01T06:00:00',
          component_count: 4,
        },
        {
          bom_id: 2,
          revision: 'B',
          status: 'released',
          is_active: true,
          bom_type: 'standard',
          effective_date: '2026-05-15T06:00:00',
          obsolete_date: null,
          component_count: 5,
        },
      ],
      issues: [
        {
          severity: 'error',
          code: 'overlapping_effectivity_window',
          bom_ids: [1, 2],
          revisions: ['A', 'B'],
          message: 'Released revisions A and B have overlapping effectivity windows starting 2026-05-15.',
        },
        {
          severity: 'warning',
          code: 'inactive_bom_component',
          bom_ids: [2],
          revisions: ['B'],
          message: 'Released revision B references inactive/deleted component CMP-OLD-2 (line 10).',
        },
      ],
    });
    mockedApi.resolveBomEffectivity.mockResolvedValue({
      part_id: 42,
      part_number: 'ASY-EFF-100',
      part_name: 'Effectivity Assembly',
      as_of_date: '2026-05-20',
      resolved: {
        bom_id: 2,
        revision: 'B',
        status: 'released',
        is_active: true,
        bom_type: 'standard',
        effective_date: '2026-05-15T06:00:00',
        obsolete_date: null,
        component_count: 5,
      },
      overlap_conflict: true,
      matching_bom_count: 2,
      matching_boms: [],
      total_bom_revisions: 2,
    });

    render(<BomEffectivityModal partId={42} partLabel="ASY-EFF-100" onClose={jest.fn()} />);

    await waitFor(() => {
      expect(mockedApi.auditBomEffectivity).toHaveBeenCalledWith(42);
      expect(mockedApi.resolveBomEffectivity).toHaveBeenCalledWith(42, undefined);
    });

    expect(await screen.findByText(/Overlap Conflict \(2\)/i)).toBeInTheDocument();
    expect(screen.getByText(/overlapping effectivity windows/i)).toBeInTheDocument();
    expect(screen.getByText(/inactive\/deleted component CMP-OLD-2/i)).toBeInTheDocument();
  });
});
