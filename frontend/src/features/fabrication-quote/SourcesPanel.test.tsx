import React from 'react';
import { fireEvent, render, screen } from '@testing-library/react';
import { SourcesPanel } from './SourcesPanel';
import { emptyPlan, newEvidence } from './types';
import type { QuoteFile, QuotePlan } from './types';

jest.mock('../../components/ui/PdfPreview', () => ({ __esModule: true, default: () => <div>PDF preview</div> }));
jest.mock('./StepViewer', () => ({ __esModule: true, default: () => <div>STEP preview</div> }));

const basePlan = (fileId: number, sha256: string): QuotePlan => ({
  ...emptyPlan(),
  parts: [
    {
      id: 'P1',
      name: 'Bracket',
      make_or_buy: 'make',
      costing_complete: false,
      purchase_unit_cost: null,
      evidence: newEvidence(),
    },
  ],
  roots: [{ part_id: 'P1', quantity: '10' }],
  source_reviews: [
    {
      file_id: fileId,
      sha256,
      disposition: 'reviewed',
      note: 'Verified CUT layer contours against print',
    },
  ],
});

const dxfFile = (geometry: Record<string, unknown>): QuoteFile => ({
  id: 9,
  file_name: 'bracket.dxf',
  sha256: 'a'.repeat(64),
  byte_count: 1024,
  units_override: null,
  content_type: 'application/octet-stream',
  analysis: {
    kind: 'dxf',
    parser: { name: 'ezdxf', version: '1.4.3' },
    geometry,
    issues: [],
    observations: [],
  },
});

test('prefers layer-filtered cut_candidate_length_mm over inflated measured_length_mm', () => {
  const onChange = jest.fn();
  const file = dxfFile({
    measured_length_mm: 5325.664,
    cut_candidate_length_mm: 1125.664,
    ignored_annotation_length_mm: 3500,
    etch_bend_length_mm: 400,
    duplicate_edge_length_mm: 300,
    candidate_pierce_count: 5,
    closed_contour_count: 6,
    net_candidate_area_mm2: 59685.84,
    contours: [],
  });
  render(
    <SourcesPanel
      quoteId={42}
      files={[file]}
      plan={basePlan(file.id, file.sha256)}
      onChange={onChange}
      onUpload={jest.fn().mockResolvedValue(undefined)}
      onDownload={jest.fn().mockResolvedValue(undefined)}
      uploadEnabled
      editable
      busy={false}
    />
  );

  expect(screen.getByText('Cut candidate length')).toBeInTheDocument();
  expect(screen.getByText('1,125.664 mm')).toBeInTheDocument();
  expect(screen.getByText('Measured path length (all layers)')).toBeInTheDocument();
  expect(screen.getByText('5,325.664 mm')).toBeInTheDocument();
  expect(screen.getByText(/Excluded from cut candidate:/)).toHaveTextContent('annotations 3,500 mm');
  expect(screen.getByText('Candidate pierces (cut loops)')).toBeInTheDocument();

  fireEvent.change(screen.getByLabelText('Reviewed pierce count'), { target: { value: '5' } });
  fireEvent.click(screen.getByRole('button', { name: 'Create laser operation from cut candidate length' }));

  expect(onChange).toHaveBeenCalledTimes(1);
  const updatedPlan = onChange.mock.calls[0][0] as QuotePlan;
  expect(updatedPlan.operations).toHaveLength(1);
  const recipe = updatedPlan.operations[0].recipe;
  expect(recipe.kind).toBe('laser');
  if (recipe.kind === 'laser') {
    expect(recipe.cuts[0].cut_length_mm).toBe('1125.664');
    expect(recipe.cuts[0].pierces).toBe(5);
  }
  expect(updatedPlan.operations[0].evidence.note).toContain('layer-filtered DXF cut candidate length');
});

test('falls back cleanly to measured_length_mm for legacy DXF analysis without cut_candidate_length_mm', () => {
  const onChange = jest.fn();
  const file = dxfFile({
    measured_length_mm: 420.5,
    closed_contour_count: 2,
    net_candidate_area_mm2: 9500,
    contours: [],
  });
  render(
    <SourcesPanel
      quoteId={42}
      files={[file]}
      plan={basePlan(file.id, file.sha256)}
      onChange={onChange}
      onUpload={jest.fn().mockResolvedValue(undefined)}
      onDownload={jest.fn().mockResolvedValue(undefined)}
      uploadEnabled
      editable
      busy={false}
    />
  );

  expect(screen.queryByText('Cut candidate length')).not.toBeInTheDocument();
  fireEvent.change(screen.getByLabelText('Reviewed pierce count'), { target: { value: '2' } });
  fireEvent.click(screen.getByRole('button', { name: 'Create laser operation from reviewed length' }));

  expect(onChange).toHaveBeenCalledTimes(1);
  const updatedPlan = onChange.mock.calls[0][0] as QuotePlan;
  const recipe = updatedPlan.operations[0].recipe;
  expect(recipe.kind).toBe('laser');
  if (recipe.kind === 'laser') {
    expect(recipe.cuts[0].cut_length_mm).toBe('420.5');
    expect(recipe.cuts[0].pierces).toBe(2);
  }
});
