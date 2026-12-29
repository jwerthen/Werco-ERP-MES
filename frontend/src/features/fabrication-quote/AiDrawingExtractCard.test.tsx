import React from 'react';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { AiDrawingExtractCard } from './AiDrawingExtractCard';
import { fabricationQuoteApi } from './api';
import { emptyPlan } from './types';
import type { AiDrawingApplyResponse, AiDrawingExtractResponse } from './types';

jest.mock('./api', () => ({
  fabricationQuoteApi: {
    aiExtractDrawing: jest.fn(),
    applyAiDrawingExtract: jest.fn(),
  },
}));

const mocked = fabricationQuoteApi as jest.Mocked<typeof fabricationQuoteApi>;

const sampleExtract: AiDrawingExtractResponse = {
  quote_id: 10,
  file_id: 42,
  file_name: 'CR-4400.pdf',
  file_sha256: 'a'.repeat(64),
  total_pages: 7,
  pages_analyzed: 5,
  truncated_pages: true,
  export_control_gate: {
    egress_allowed: true,
    customer_cleared: true,
    unassigned_customer_attested: false,
    triage_level: 'L1',
  },
  model: 'claude-sonnet-4-6',
  tier: 'default',
  prompt_version: '1.0.0',
  usage: {
    input_tokens: 1500,
    output_tokens: 400,
    cache_creation_tokens: 1000,
    cache_read_tokens: 0,
    estimated_cost_usd: '0.015300',
    latency_ms: 820,
  },
  extraction: {
    drawing_legible: true,
    confidence_threshold: 0.8,
    title_block: {
      part_number: { value: 'CR-4400', status: 'proposed', confidence: 0.96, source_page: 1, verbatim_evidence: 'CR-4400', abstention_reason: null, requires_human_confirmation: false },
      part_name: { value: 'Bracket', status: 'proposed', confidence: 0.92, source_page: 1, verbatim_evidence: 'Bracket', abstention_reason: null, requires_human_confirmation: false },
      revision: { value: 'C', status: 'proposed', confidence: 0.95, source_page: 1, verbatim_evidence: 'REV C', abstention_reason: null, requires_human_confirmation: false },
      quantity: { value: 20, status: 'abstained', confidence: 0.55, source_page: 1, verbatim_evidence: 'QTY 20', abstention_reason: 'low_confidence', requires_human_confirmation: true },
      units: { value: 'in', status: 'proposed', confidence: 0.99, source_page: 1, verbatim_evidence: 'INCHES', abstention_reason: null, requires_human_confirmation: false },
    },
    material: {
      material_family: 'aluminum',
      alloy: '5052-H32',
      spec: null,
      thickness_mm: 1.6,
      thickness_raw: '0.063 IN',
      status: 'proposed',
      thickness_status: 'proposed',
      confidence: 0.93,
      source_page: 1,
      verbatim_evidence: '5052-H32 0.063 IN',
      abstention_reason: null,
    },
    forming: { bend_count: 4, bend_notes: '4 bends', status: 'proposed', confidence: 0.9, source_page: 1, verbatim_evidence: '4 bends', abstention_reason: null },
    welds: [],
    hardware: [],
    outside_processes: [],
    gdt_and_tolerances: [],
    compliance_cues: [],
    visual_export_control_detected: false,
    abstained_fields: [{ field: 'title_block.quantity', candidate_value: 20, confidence: 0.55, reason: 'low_confidence', source_page: 1 }],
    cad_conflicts: [{ field: 'material.thickness_mm', ai_value_mm: 1.6, cad_value_mm: 3.175, relative_diff_pct: 49.6 }],
    warnings: ['Only pages 1-5 of 7 were analyzed by AI; review remaining pages manually.'],
  },
  extract_token: 'signed-token.abc123',
};

beforeEach(() => {
  jest.clearAllMocks();
  mocked.aiExtractDrawing.mockResolvedValue(sampleExtract);
});

it('extracts grounded blueprint findings, shows abstentions and CAD conflicts, and applies selected sections', async () => {
  const onApplied = jest.fn();
  const applyResp: AiDrawingApplyResponse = {
    quote: { id: 10, title: 'CR-4400', customer_id: 5, status: 'draft', revision: 3, plan: emptyPlan(), calculation: null, files: [] },
    applied_summary: { parts_added: 1, operations_added: 1, hardware_added: 0, assumptions_added: 1, skipped_abstained_count: 1, sections_applied: ['title_block', 'forming'] },
    triage: {} as AiDrawingApplyResponse['triage'],
  };
  mocked.applyAiDrawingExtract.mockResolvedValue(applyResp);

  render(
    <AiDrawingExtractCard
      quoteId={10}
      fileId={42}
      fileName="CR-4400.pdf"
      revision={2}
      hasCustomer={true}
      editable={true}
      canApply={true}
      busy={false}
      onApplied={onApplied}
    />
  );

  fireEvent.click(screen.getByRole('button', { name: /Extract blueprint specs with AI/i }));
  expect(await screen.findByText(/claude-sonnet-4-6/i)).toBeInTheDocument();
  expect(mocked.aiExtractDrawing).toHaveBeenCalledWith(
    10,
    42,
    expect.objectContaining({ max_pages: 100 })
  );
  expect(screen.getByText(/CAD geometry conflict/i)).toBeInTheDocument();
  expect(screen.getByText(/Abstained \/ ungrounded claims \(1\)/i)).toBeInTheDocument();

  fireEvent.click(screen.getByRole('button', { name: /Apply, AI-price & clear reviews/i }));
  await waitFor(() =>
    expect(mocked.applyAiDrawingExtract).toHaveBeenCalledWith(
      10,
      42,
      expect.objectContaining({ auto_complete: true, accept_reviewed: true })
    )
  );
  expect(onApplied).toHaveBeenCalledWith(applyResp);
});
