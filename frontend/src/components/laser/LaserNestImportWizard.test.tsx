import React from 'react';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import LaserNestImportWizard from './LaserNestImportWizard';
import { LaserNestPackagePreview } from '../../types';
import api from '../../services/api';
import { selectComboBoxOption } from '../../test-utils/comboBox';

jest.mock('../../services/api', () => ({
  __esModule: true,
  default: {
    previewLaserNestPackage: jest.fn(),
    importLaserNestPackage: jest.fn(),
    previewLaserNestPackageStandalone: jest.fn(),
    importLaserNestPackageStandalone: jest.fn(),
    getParts: jest.fn(),
  },
}));

const mockApi = api as jest.Mocked<typeof api>;

/** A two-row preview: one clean high-confidence PDF, one low-confidence PDF. */
const preview: LaserNestPackagePreview = {
  package_name: 'nests.zip',
  nest_count: 2,
  total_planned_runs: 7,
  nests: [
    {
      source_file: 'sheet-1.pdf',
      nest_name: 'Sheet 1',
      cnc_number: '8001',
      cnc_file_name: null,
      planned_runs: 5,
      material: '304 SS',
      thickness: '0.125"',
      sheet_size: '48x96',
      confidence: 'high',
    },
    {
      source_file: 'sheet-2.pdf',
      nest_name: 'Sheet 2',
      cnc_number: '8002',
      cnc_file_name: null,
      planned_runs: 2,
      material: 'AL 6061',
      thickness: '0.090"',
      sheet_size: '48x96',
      confidence: 'low',
    },
  ],
};

/** Pick a ZIP, run Preview, and wait for the editable grid to render. */
async function previewPackage(previewMock: jest.Mock = mockApi.previewLaserNestPackage as unknown as jest.Mock) {
  const zip = new File(['PK'], 'nests.zip', { type: 'application/zip' });
  fireEvent.change(screen.getByLabelText(/zip package/i), { target: { files: [zip] } });
  fireEvent.click(screen.getByRole('button', { name: /^preview$/i }));
  await waitFor(() => expect(previewMock).toHaveBeenCalled());
  // The grid headers only appear on the review step.
  await screen.findByRole('button', { name: /^import 2 nests$/i });
}

describe('LaserNestImportWizard', () => {
  beforeEach(() => {
    jest.clearAllMocks();
    mockApi.previewLaserNestPackage.mockResolvedValue(preview);
    mockApi.importLaserNestPackage.mockResolvedValue({
      child_work_order: { id: 909, work_order_number: 'WO-0909' },
    });
  });

  it('previews the package and renders an editable row per nest', async () => {
    render(<LaserNestImportWizard open workOrderId={42} onClose={jest.fn()} onImported={jest.fn()} />);
    await previewPackage();

    expect(mockApi.previewLaserNestPackage).toHaveBeenCalledWith(
      42,
      expect.objectContaining({ file: expect.any(File) })
    );

    // Each row's CNC number is pre-filled into an editable cell keyed by source file.
    expect(screen.getByLabelText('CNC number for sheet-1.pdf')).toHaveValue('8001');
    expect(screen.getByLabelText('Material for sheet-1.pdf')).toHaveValue('304 SS');
    expect(screen.getByLabelText('Runs for sheet-1.pdf')).toHaveValue(5);
    expect(screen.getByLabelText('CNC number for sheet-2.pdf')).toHaveValue('8002');
    // The low-confidence row is flagged.
    expect(screen.getByText(/1 low-confidence/i)).toBeInTheDocument();
  });

  it('editing a cell updates only that row', async () => {
    render(<LaserNestImportWizard open workOrderId={42} onClose={jest.fn()} onImported={jest.fn()} />);
    await previewPackage();

    fireEvent.change(screen.getByLabelText('Material for sheet-1.pdf'), { target: { value: 'Titanium' } });

    expect(screen.getByLabelText('Material for sheet-1.pdf')).toHaveValue('Titanium');
    // Sibling row untouched.
    expect(screen.getByLabelText('Material for sheet-2.pdf')).toHaveValue('AL 6061');
  });

  it('Remove drops a row and updates the import button count/label', async () => {
    render(<LaserNestImportWizard open workOrderId={42} onClose={jest.fn()} onImported={jest.fn()} />);
    await previewPackage();

    fireEvent.click(screen.getByRole('button', { name: /remove sheet-2\.pdf/i }));

    // Row gone, count + button label drop to one (and singularize).
    expect(screen.queryByLabelText('CNC number for sheet-2.pdf')).not.toBeInTheDocument();
    expect(await screen.findByRole('button', { name: /^import 1 nest$/i })).toBeInTheDocument();
    expect(screen.getByText(/^1 nest$/)).toBeInTheDocument();
  });

  it('imports the confirmed rows with source_file and edited values', async () => {
    const onImported = jest.fn();
    render(<LaserNestImportWizard open workOrderId={42} workCenterId={3} onClose={jest.fn()} onImported={onImported} />);
    await previewPackage();

    // Edit one cell, then drop the second row so only the edited row imports.
    fireEvent.change(screen.getByLabelText('Material for sheet-1.pdf'), { target: { value: 'Inconel' } });
    fireEvent.change(screen.getByLabelText('Runs for sheet-1.pdf'), { target: { value: '8' } });
    fireEvent.click(screen.getByRole('button', { name: /remove sheet-2\.pdf/i }));

    fireEvent.click(await screen.findByRole('button', { name: /^import 1 nest$/i }));

    await waitFor(() => expect(mockApi.importLaserNestPackage).toHaveBeenCalledTimes(1));
    const [woId, payload] = mockApi.importLaserNestPackage.mock.calls[0];
    expect(woId).toBe(42);
    expect(payload.work_center_id).toBe(3);
    expect(payload.rows).toEqual([
      expect.objectContaining({
        source_file: 'sheet-1.pdf',
        cnc_number: '8001',
        material: 'Inconel',
        planned_runs: 8,
      }),
    ]);
    // The dropped row is not sent.
    expect(payload.rows?.some((r) => r.source_file === 'sheet-2.pdf')).toBe(false);
    // On success the parent is handed the created child WO id.
    await waitFor(() => expect(onImported).toHaveBeenCalledWith(909));
  });

  it('blocks import and surfaces the offending row when a CNC number is blank', async () => {
    render(<LaserNestImportWizard open workOrderId={42} onClose={jest.fn()} onImported={jest.fn()} />);
    await previewPackage();

    fireEvent.change(screen.getByLabelText('CNC number for sheet-1.pdf'), { target: { value: '   ' } });
    fireEvent.click(screen.getByRole('button', { name: /^import 2 nests$/i }));

    expect(await screen.findByText(/enter a cnc number for sheet-1\.pdf/i)).toBeInTheDocument();
    expect(mockApi.importLaserNestPackage).not.toHaveBeenCalled();
  });

  it('blocks import and names the row when a run count is over the 9,999-per-nest limit', async () => {
    // The server refuses it too (400), but with a raw validation dump; the wizard
    // says it in words first, and sends nothing.
    render(<LaserNestImportWizard open workOrderId={42} onClose={jest.fn()} onImported={jest.fn()} />);
    await previewPackage();

    fireEvent.change(screen.getByLabelText('Runs for sheet-1.pdf'), { target: { value: '10000' } });
    fireEvent.click(screen.getByRole('button', { name: /^import 2 nests$/i }));

    expect(await screen.findByText(/runs for sheet-1\.pdf must be at most 9,999/i)).toBeInTheDocument();
    expect(mockApi.importLaserNestPackage).not.toHaveBeenCalled();
  });

  it('imports a run count of exactly 9,999', async () => {
    render(<LaserNestImportWizard open workOrderId={42} onClose={jest.fn()} onImported={jest.fn()} />);
    await previewPackage();

    fireEvent.change(screen.getByLabelText('Runs for sheet-1.pdf'), { target: { value: '9999' } });
    fireEvent.click(screen.getByRole('button', { name: /^import 2 nests$/i }));

    await waitFor(() => expect(mockApi.importLaserNestPackage).toHaveBeenCalledTimes(1));
    const [, payload] = mockApi.importLaserNestPackage.mock.calls[0];
    expect(payload.rows?.[0]).toEqual(expect.objectContaining({ source_file: 'sheet-1.pdf', planned_runs: 9999 }));
  });
});

/**
 * STANDALONE mode — no workOrderId prop. The wizard must hit the
 * /work-orders/laser-nest-packages/standalone endpoints (no WO in the URL) and
 * hand the created released laser WO's id to onImported. The parented
 * endpoints must never fire.
 */
describe('LaserNestImportWizard — standalone mode (no workOrderId)', () => {
  beforeEach(() => {
    jest.clearAllMocks();
    mockApi.previewLaserNestPackageStandalone.mockResolvedValue(preview);
    mockApi.importLaserNestPackageStandalone.mockResolvedValue({
      package: preview,
      child_work_order: { id: 1201, work_order_number: 'WO-1201' },
    });
    mockApi.getParts.mockResolvedValue([
      { id: 90, part_number: 'ASM-100', name: 'Panel assembly', part_type: 'assembly' },
    ] as never);
  });

  async function pickStandaloneAssembly() {
    const assembly = await screen.findByLabelText('Assembly / unit');
    await waitFor(() => expect(mockApi.getParts).toHaveBeenCalled());
    selectComboBoxOption(assembly, /ASM-100/);
  }

  it('previews via the standalone endpoint and explains that a new laser WO will be created', async () => {
    render(<LaserNestImportWizard open onClose={jest.fn()} onImported={jest.fn()} />);

    // Standalone copy: the planner is told the import creates a fresh WO.
    expect(screen.getByText(/creates a new draft laser cutting work order/i)).toBeInTheDocument();
    expect(screen.getByRole('checkbox', { name: /release immediately/i })).not.toBeChecked();

    await previewPackage(mockApi.previewLaserNestPackageStandalone as unknown as jest.Mock);

    expect(mockApi.previewLaserNestPackageStandalone).toHaveBeenCalledWith(
      expect.objectContaining({ file: expect.any(File) })
    );
    // The parented endpoint must not be touched in standalone mode.
    expect(mockApi.previewLaserNestPackage).not.toHaveBeenCalled();
    // The editable grid still works identically.
    expect(screen.getByLabelText('CNC number for sheet-1.pdf')).toHaveValue('8001');
  });

  it('imports via the standalone endpoint and hands back the created WO id', async () => {
    const onImported = jest.fn();
    render(<LaserNestImportWizard open workCenterId={7} onClose={jest.fn()} onImported={onImported} />);
    await previewPackage(mockApi.previewLaserNestPackageStandalone as unknown as jest.Mock);
    await pickStandaloneAssembly();

    fireEvent.click(screen.getByRole('button', { name: /^import 2 nests$/i }));

    await waitFor(() => expect(mockApi.importLaserNestPackageStandalone).toHaveBeenCalledTimes(1));
    const [payload] = mockApi.importLaserNestPackageStandalone.mock.calls[0];
    expect(payload.work_center_id).toBe(7);
    expect(payload.rows?.[0]).toEqual(expect.objectContaining({ unit_part_id: 90 }));
    expect(payload.release).toBe(false);
    expect(payload.rows).toHaveLength(2);
    expect(payload.rows?.map((r) => r.source_file)).toEqual(['sheet-1.pdf', 'sheet-2.pdf']);
    expect(mockApi.importLaserNestPackage).not.toHaveBeenCalled();
    // The parent gets the standalone WO id so it can navigate to it.
    await waitFor(() => expect(onImported).toHaveBeenCalledWith(1201));
  });
});
