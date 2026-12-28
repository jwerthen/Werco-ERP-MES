import React from 'react';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { IntakeTriagePanel } from './IntakeTriagePanel';
import { fabricationQuoteApi } from './api';
import { emptyPlan } from './types';
import type { AutoDraftApplyResponse, IntakeTriageReport } from './types';

jest.mock('./api', () => ({
  fabricationQuoteApi: {
    intakeTriage: jest.fn(),
    applyAutoDraft: jest.fn(),
  },
}));

const mocked = fabricationQuoteApi as jest.Mocked<typeof fabricationQuoteApi>;

const sampleReport = (): IntakeTriageReport => ({
  triage_version: 'intake-triage-1.0.0',
  triage_level: 'L3',
  triage_label: 'L3 · Hard Compliance Stop (Export Control)',
  triage_description: 'Export-control cues detected. Cloud AI processing is blocked.',
  cloud_ai_blocked: true,
  auto_draft_ready: true,
  gates: [
    {
      id: 'gate-1',
      code: 'export_control_hard_stop',
      category: 'compliance',
      severity: 'hard_stop',
      min_level: 'L3',
      title: 'Export control / ITAR / EAR / CUI cue detected',
      message: 'Confirm export classification before proceeding. Matched: ITAR.',
      target_tab: 'sources',
      file_id: 11,
      file_name: 'defense_bracket.pdf',
      location: 'defense_bracket.pdf p.1',
      matched_terms: ['ITAR'],
    },
  ],
  geometry_candidates: [
    {
      candidate_id: 'dxf-10',
      kind: 'dxf',
      source_file_id: 10,
      source_file_name: 'bracket.dxf',
      source_sha256: 'a'.repeat(64),
      part_name: 'bracket',
      definition_id: null,
      occurrence_count: 1,
      flat_pattern_status: 'candidate',
      clean_flat_blank: true,
      raw_measured_length_mm: 1600,
      cut_candidate_length_mm: 420.5,
      excluded_layer_length_mm: 1179.5,
      excluded_layers: ['TITLE_BORDER'],
      cut_layers: ['CUT'],
      candidate_pierces: 2,
      thickness_mm: null,
      width_mm: 100,
      height_mm: 80,
      area_mm2: 7500,
      blocking_issue_codes: [],
    },
  ],
  review_tasks: [
    {
      id: 'task-gate-1',
      priority: 1,
      severity: 'hard_stop',
      category: 'compliance',
      code: 'export_control_hard_stop',
      title: 'Export control / ITAR / EAR / CUI cue detected',
      detail: 'Confirm export classification before proceeding.',
      target_tab: 'sources',
      file_id: 11,
      path: 'files.11',
    },
    {
      id: 'task-calc-1',
      priority: 4,
      severity: 'blocking',
      category: 'processes',
      code: 'unpriced_input',
      title: 'Laser speed required',
      detail: 'Set cut speed and rates.',
      target_tab: 'processes',
      file_id: null,
      path: 'operations.0',
    },
  ],
  clarification_draft: {
    subject: 'RFQ Clarification Needed: Defense Bracket',
    question_count: 1,
    questions: [
      {
        id: 'rfi-1',
        priority: 'high',
        category: 'compliance',
        file_ref: 'defense_bracket.pdf',
        question: 'Please confirm the export-control classification for defense_bracket.pdf.',
        why_needed: 'Required to assign compliant handling.',
      },
    ],
    plain_text_body: 'Hello,\n\n1. [defense_bracket.pdf] Please confirm the export-control classification.',
  },
  summary_metrics: {
    source_file_count: 2,
    geometry_candidate_count: 1,
    clean_flat_blank_count: 1,
    hard_stop_count: 1,
    blocking_gate_count: 0,
    warning_gate_count: 0,
    review_task_count: 2,
    clarification_question_count: 1,
  },
});

beforeEach(() => {
  jest.clearAllMocks();
  mocked.intakeTriage.mockResolvedValue(sampleReport());
});

test('renders L3 hard stop, filtered DXF candidate, RFI draft, and navigates on task click', async () => {
  const onNavigateTab = jest.fn();
  const onApplied = jest.fn();

  render(
    <IntakeTriagePanel
      quoteId={42}
      revision={2}
      editable={true}
      canApply={true}
      busy={false}
      onAutoDraftApplied={onApplied}
      onNavigateTab={onNavigateTab}
    />
  );

  expect(await screen.findByText('L3 · Hard Compliance Stop (Export Control)')).toBeInTheDocument();
  expect(screen.getByText(/cloud AI routing is blocked/i)).toBeInTheDocument();
  expect(screen.getByText(/Filtered non-cut layers: TITLE_BORDER/)).toBeInTheDocument();
  expect(screen.getByText(/RFQ Clarification Needed: Defense Bracket/)).toBeInTheDocument();

  fireEvent.click(screen.getByRole('button', { name: /Go to Processes/i }));
  expect(onNavigateTab).toHaveBeenCalledWith('processes');
});

test('applies auto-draft with expected revision and notifies workspace', async () => {
  const onNavigateTab = jest.fn();
  const onApplied = jest.fn();
  const applyResponse: AutoDraftApplyResponse = {
    quote: {
      id: 42,
      title: 'Defense Bracket',
      customer_id: null,
      status: 'draft',
      revision: 3,
      plan: emptyPlan(),
      calculation: null,
      files: [],
    },
    added_summary: {
      mode: 'merge',
      triage_level: 'L3',
      cloud_ai_blocked: true,
      parts_added: 1,
      operations_added: 1,
      bom_edges_added: 0,
      assumptions_added: 1,
      added_part_ids: ['auto-part-dxf-10'],
      added_operation_ids: ['auto-op-laser-dxf-10'],
      added_assumption_ids: ['auto-gate-export_control_hard_stop-11'],
    },
    triage: sampleReport(),
  };
  mocked.applyAutoDraft.mockResolvedValue(applyResponse);

  render(
    <IntakeTriagePanel
      quoteId={42}
      revision={2}
      editable={true}
      canApply={true}
      busy={false}
      onAutoDraftApplied={onApplied}
      onNavigateTab={onNavigateTab}
    />
  );

  await screen.findByText('L3 · Hard Compliance Stop (Export Control)');
  fireEvent.change(screen.getByLabelText('Default draft quantity'), { target: { value: '25' } });
  fireEvent.click(screen.getByRole('button', { name: /Generate auto-draft from sources/i }));

  await waitFor(() =>
    expect(mocked.applyAutoDraft).toHaveBeenCalledWith(42, {
      expected_revision: 2,
      default_quantity: '25',
      include_assumptions: true,
      mode: 'merge',
    })
  );
  expect(onApplied).toHaveBeenCalledWith(applyResponse);
});

test('disables auto-draft action when draft has unsaved changes or is read-only', async () => {
  render(
    <IntakeTriagePanel
      quoteId={42}
      revision={2}
      editable={true}
      canApply={false}
      busy={false}
      onAutoDraftApplied={jest.fn()}
      onNavigateTab={jest.fn()}
    />
  );

  await screen.findByText('L3 · Hard Compliance Stop (Export Control)');
  expect(screen.getByRole('button', { name: /Generate auto-draft from sources/i })).toBeDisabled();
  expect(screen.getByText(/Save current edits first/i)).toBeInTheDocument();
});
