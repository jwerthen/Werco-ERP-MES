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
    saveRateBook: jest.fn(),
    saveCatalogMaterial: jest.fn(),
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
