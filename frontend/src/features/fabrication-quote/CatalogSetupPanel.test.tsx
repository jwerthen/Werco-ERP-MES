import React from 'react';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { CatalogSetupPanel } from './CatalogSetupPanel';
import { fabricationQuoteApi } from './api';
import type { MaterialCatalogItem, RateBookRecord } from './types';

jest.mock('./api', () => ({
  fabricationQuoteApi: {
    activeRateBook: jest.fn(),
    listCatalogMaterials: jest.fn(),
    guardrailRateBookTemplate: jest.fn(),
    precisionFabStarterPack: jest.fn(),
    applyPrecisionFabStarterPack: jest.fn(),
    saveRateBook: jest.fn(),
    saveCatalogMaterial: jest.fn(),
    syncInventoryMaterialPricing: jest.fn(),
  },
}));

const mocked = fabricationQuoteApi as jest.Mocked<typeof fabricationQuoteApi>;

const starterTemplate: RateBookRecord = {
  name: 'Starter Sheet-Metal Rate Book (Uncalibrated Industry Guardrail)',
  currency: 'USD',
  calibration_status: 'uncalibrated_guardrail',
  evidence_note: 'Starter industry guardrail ranges',
  rates: {
    work_centers: [
      {
        work_center_code: 'LASER',
        process: 'laser',
        labor_rate_per_hour: '42.00',
        machine_rate_per_hour: '125.00',
        practical_utilization_pct: '60.00',
      },
    ],
    laser_speeds: [
      {
        material_family: 'aluminum',
        thickness_mm: '1.6',
        speed_mm_per_second: '150',
        pierce_seconds: '0.35',
      },
    ],
  },
};

const savedMaterial: MaterialCatalogItem = {
  id: 1,
  key: '11111111-1111-1111-1111-111111111111',
  revision: 1,
  sku_code: 'AL-6061-063-48X120',
  material_family: 'aluminum',
  alloy: '6061-T6',
  spec: null,
  form: 'sheet',
  gauge_label: '0.063 in',
  nominal_thickness_mm: '1.6',
  sheet_width_mm: '1219.2',
  sheet_height_mm: '3048',
  density_kg_m3: null,
  currency: 'USD',
  base_unit_price: '145.00',
  alloy_surcharge: '0',
  freight_per_unit: '0',
  effective_unit_cost: '145.00',
  scrap_credit_pct: '0',
  price_unit: 'sheet',
  effective_from: '2026-12-29',
  valid_until: null,
  is_effective: true,
  is_expired: false,
  supplier_name: null,
  is_stocked: true,
  grain_restricted: false,
  evidence_note: 'Distributor sheet quote',
};

beforeEach(() => {
  jest.clearAllMocks();
  mocked.activeRateBook.mockRejectedValue(new Error('404'));
  mocked.listCatalogMaterials.mockResolvedValue({ items: [], total: 0 });
  mocked.guardrailRateBookTemplate.mockResolvedValue(starterTemplate);
  mocked.saveRateBook.mockResolvedValue({
    ...starterTemplate,
    id: 1,
    key: '22222222-2222-2222-2222-222222222222',
    revision: 1,
    effective_from: '2026-12-29',
  });
  mocked.saveCatalogMaterial.mockResolvedValue(savedMaterial);
  mocked.syncInventoryMaterialPricing.mockResolvedValue({
    dry_run: false,
    effective_from: '2026-12-29',
    updated_count: 1,
    imported_count: 1,
    unchanged_count: 0,
    updated_items: [],
    imported_items: [],
    unchanged_skus: [],
  });
});

it('loads starter guardrail template, saves RateBook revision, and adds a preset sheet SKU', async () => {
  render(<CatalogSetupPanel canWrite={true} busy={false} />);

  const loadBtn = await screen.findByRole('button', { name: /Load starter guardrail RateBook template/i });
  fireEvent.click(loadBtn);

  const saveRbBtn = await screen.findByRole('button', { name: /Save RateBook revision/i });
  fireEvent.click(saveRbBtn);

  await waitFor(() => expect(mocked.saveRateBook).toHaveBeenCalledTimes(1));
  expect(await screen.findByRole('status')).toHaveTextContent(/Saved RateBook/i);

  const presetBtn = screen.getByRole('button', { name: /AL 6061-T6 · 0\.063"/i });
  fireEvent.click(presetBtn);
  const saveMatBtn = screen.getByRole('button', { name: /Save material SKU/i });
  fireEvent.click(saveMatBtn);

  await waitFor(() => expect(mocked.saveCatalogMaterial).toHaveBeenCalledTimes(1));
  expect(await screen.findByText('AL-6061-063-48X120')).toBeInTheDocument();
});

it('displays live ERP inventory pricing badges and syncs inventory prices into MaterialCatalog', async () => {
  mocked.listCatalogMaterials.mockResolvedValue({
    items: [
      {
        ...savedMaterial,
        effective_unit_cost: '140',
        catalog_effective_unit_cost: '163',
        pricing_source: 'inventory_on_hand',
        inventory_pricing: {
          matched: true,
          match_method: 'exact_sku',
          price_source: 'inventory_on_hand',
          part_id: 77,
          part_number: 'AL-6061-063-48X120',
          part_name: '0.063 x 48 x 120 6061-T6 Sheet',
          unit_cost: '140',
          price_unit: 'sheet',
          on_hand_qty: '15',
          available_qty: '13',
          lot_count: 2,
          latest_received_date: '2026-12-20',
          po_number: 'PO-2026-0115',
          po_date: null,
          vendor_name: 'Ryerson Metal Supply',
          catalog_effective_unit_cost: '163',
          catalog_price_unit: 'sheet',
        },
      },
    ],
    total: 1,
    inventory_pricing_summary: {
      enabled: true,
      total_catalog_items: 1,
      matched_count: 1,
      on_hand_count: 1,
      latest_po_count: 0,
      standard_cost_count: 0,
      catalog_fallback_count: 0,
      unimported_inventory_sheet_count: 2,
    },
  });

  render(<CatalogSetupPanel canWrite={true} busy={false} />);

  expect(await screen.findByText(/Inventory · On-Hand/i)).toBeInTheDocument();
  expect(screen.getByText(/USD 140 \/ sheet/i)).toBeInTheDocument();
  expect(screen.getByText(/Catalog fallback: USD 163 \/ sheet/i)).toBeInTheDocument();
  expect(screen.getByText(/15 on hand/i)).toBeInTheDocument();

  const syncBtn = screen.getByRole('button', { name: /Sync & import from inventory/i });
  fireEvent.click(syncBtn);

  await waitFor(() =>
    expect(mocked.syncInventoryMaterialPricing).toHaveBeenCalledWith(
      expect.objectContaining({ import_missing_sheets: true, dry_run: false })
    )
  );
  expect(await screen.findByText(/updated 1 SKU\(s\), imported 1 stocked sheet\(s\)/i)).toBeInTheDocument();
});

it('previews and activates the one-click Precision Fab Starter Pack', async () => {
  mocked.precisionFabStarterPack.mockResolvedValue({
    preset_id: 'precision_fab_v1',
    label: 'Precision Aerospace & Sheet-Metal Fab Starter Pack',
    description: '7 WCs + 20 SKUs',
    rate_book: starterTemplate,
    materials: [{ sku_code: 'AL-6061-063-48X120' }],
  });
  mocked.applyPrecisionFabStarterPack.mockResolvedValue({
    preset_id: 'precision_fab_v1',
    effective_from: '2026-12-29',
    rate_book: { ...starterTemplate, id: 9, key: '33333333-3333-3333-3333-333333333333', revision: 1, effective_from: '2026-12-29' },
    created_material_count: 20,
    skipped_existing_sku_count: 0,
    skipped_existing_skus: [],
    created_materials: [savedMaterial],
  });
  mocked.listCatalogMaterials
    .mockResolvedValueOnce({ items: [], total: 0 })
    .mockResolvedValueOnce({ items: [savedMaterial], total: 1 });

  render(<CatalogSetupPanel canWrite={true} busy={false} />);

  const packBtn = await screen.findByRole('button', { name: /Precision Fab Starter Pack/i });
  await waitFor(() => expect(packBtn).not.toBeDisabled());
  fireEvent.click(packBtn);
  const activateBtn = await screen.findByRole('button', { name: /Activate Precision Fab RateBook/i });
  fireEvent.click(activateBtn);

  await waitFor(() => expect(mocked.applyPrecisionFabStarterPack).toHaveBeenCalledTimes(1));
  expect(await screen.findByRole('status')).toHaveTextContent(/20 sheet SKU\(s\) installed/i);
});
