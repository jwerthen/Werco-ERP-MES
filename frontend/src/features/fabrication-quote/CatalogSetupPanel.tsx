import React, { useCallback, useEffect, useState } from 'react';
import { BookOpen, CheckCircle2, Layers, PackageCheck, Plus, RefreshCw, ShieldAlert, Sparkles } from 'lucide-react';
import { fabricationQuoteApi } from './api';
import { Card, Empty, Section, SelectField, TextField, Toggle } from './components';
import { readableError } from './model';
import type {
  InventoryPricingSummary,
  MaterialCatalogItem,
  MaterialFamily,
  MaterialPricingSource,
  RateBookCalibrationStatus,
  RateBookRecord,
  WorkCenterRateEntry,
} from './types';

function pricingSourceLabel(source?: MaterialPricingSource): string {
  switch (source) {
    case 'inventory_on_hand':
      return 'Inventory · On-Hand';
    case 'inventory_latest_po':
      return 'Inventory · Latest PO';
    case 'inventory_standard_cost':
      return 'Inventory · Std Cost';
    default:
      return 'Catalog';
  }
}

interface Props {
  canWrite: boolean;
  busy: boolean;
}

const MATERIAL_FAMILIES: { value: MaterialFamily; label: string }[] = [
  { value: 'aluminum', label: 'Aluminum' },
  { value: 'carbon_steel', label: 'Carbon Steel' },
  { value: 'stainless_steel', label: 'Stainless Steel' },
  { value: 'titanium', label: 'Titanium' },
  { value: 'copper_brass', label: 'Copper / Brass' },
  { value: 'other', label: 'Other' },
];

const QUICK_SHEET_PRESETS: {
  label: string;
  sku_code: string;
  material_family: MaterialFamily;
  alloy: string;
  gauge_label: string;
  nominal_thickness_mm: string;
  sheet_width_mm: string;
  sheet_height_mm: string;
  base_unit_price: string;
}[] = [
  {
    label: 'AL 6061-T6 · 0.063" (48×120)',
    sku_code: 'AL-6061-063-48X120',
    material_family: 'aluminum',
    alloy: '6061-T6',
    gauge_label: '0.063 in',
    nominal_thickness_mm: '1.6',
    sheet_width_mm: '1219.2',
    sheet_height_mm: '3048',
    base_unit_price: '145.00',
  },
  {
    label: 'AL 6061-T6 · 0.125" (48×120)',
    sku_code: 'AL-6061-125-48X120',
    material_family: 'aluminum',
    alloy: '6061-T6',
    gauge_label: '0.125 in',
    nominal_thickness_mm: '3.175',
    sheet_width_mm: '1219.2',
    sheet_height_mm: '3048',
    base_unit_price: '265.00',
  },
  {
    label: '304 SS · 16 GA (48×120)',
    sku_code: 'SS-304-16GA-48X120',
    material_family: 'stainless_steel',
    alloy: '304',
    gauge_label: '16 GA',
    nominal_thickness_mm: '1.519',
    sheet_width_mm: '1219.2',
    sheet_height_mm: '3048',
    base_unit_price: '295.00',
  },
  {
    label: 'CRS Steel · 14 GA (48×120)',
    sku_code: 'CS-A1008-14GA-48X120',
    material_family: 'carbon_steel',
    alloy: 'A1008 CRS',
    gauge_label: '14 GA',
    nominal_thickness_mm: '1.897',
    sheet_width_mm: '1219.2',
    sheet_height_mm: '3048',
    base_unit_price: '115.00',
  },
];

const todayIso = () => new Date().toISOString().slice(0, 10);

export function CatalogSetupPanel({ canWrite, busy }: Props) {
  const [activeBook, setActiveBook] = useState<RateBookRecord | null>(null);
  const [materials, setMaterials] = useState<MaterialCatalogItem[]>([]);
  const [invSummary, setInvSummary] = useState<InventoryPricingSummary | null>(null);
  const [useInventoryPricing, setUseInventoryPricing] = useState(true);
  const [syncingInv, setSyncingInv] = useState(false);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');

  // Editable RateBook draft form
  const [rbDraft, setRbDraft] = useState<RateBookRecord | null>(null);
  const [rbEffectiveFrom, setRbEffectiveFrom] = useState(todayIso);

  // Precision Fab Starter Pack preview
  const [starterPack, setStarterPack] = useState<{
    preset_id: string;
    label: string;
    description: string;
    rate_book: RateBookRecord;
    materials: Record<string, unknown>[];
  } | null>(null);
  const [packInstallRateBook, setPackInstallRateBook] = useState(true);
  const [packInstallMaterials, setPackInstallMaterials] = useState(true);

  // New Material SKU form
  const [skuCode, setSkuCode] = useState('');
  const [matFamily, setMatFamily] = useState<MaterialFamily>('aluminum');
  const [alloy, setAlloy] = useState('6061-T6');
  const [gaugeLabel, setGaugeLabel] = useState('0.063 in');
  const [thicknessMm, setThicknessMm] = useState('1.6');
  const [sheetW, setSheetW] = useState('1219.2');
  const [sheetH, setSheetH] = useState('3048');
  const [basePrice, setBasePrice] = useState('');
  const [surcharge, setSurcharge] = useState('0');
  const [freight, setFreight] = useState('0');
  const [priceUnit, setPriceUnit] = useState<'sheet' | 'kg' | 'lb' | 'ft2' | 'm2'>('sheet');
  const [supplier, setSupplier] = useState('');
  const [isStocked, setIsStocked] = useState(true);
  const [grainRestricted, setGrainRestricted] = useState(false);
  const [matNote, setMatNote] = useState('Distributor sheet quote — review before release');

  const load = useCallback(async () => {
    setLoading(true);
    setError('');
    try {
      const [rbRes, matRes] = await Promise.allSettled([
        fabricationQuoteApi.activeRateBook(),
        fabricationQuoteApi.listCatalogMaterials({ use_inventory_pricing: useInventoryPricing }),
      ]);
      if (rbRes.status === 'fulfilled') {
        setActiveBook(rbRes.value);
      } else {
        setActiveBook(null);
      }
      if (matRes.status === 'fulfilled') {
        setMaterials(matRes.value.items);
        setInvSummary(matRes.value.inventory_pricing_summary ?? null);
      } else {
        setError(readableError(matRes.reason));
      }
    } finally {
      setLoading(false);
    }
  }, [useInventoryPricing]);

  useEffect(() => {
    void load();
  }, [load]);

  const syncInventoryPrices = async () => {
    if (!canWrite || syncingInv || saving || busy) return;
    setSyncingInv(true);
    setError('');
    setNotice('');
    try {
      const res = await fabricationQuoteApi.syncInventoryMaterialPricing({
        effective_from: todayIso(),
        import_missing_sheets: true,
        dry_run: false,
      });
      await load();
      setNotice(
        `Synced inventory pricing into MaterialCatalog: updated ${res.updated_count} SKU(s), imported ${res.imported_count} stocked sheet(s), ${res.unchanged_count} already matched.`
      );
    } catch (e) {
      setError(readableError(e));
    } finally {
      setSyncingInv(false);
    }
  };

  const loadStarterTemplate = async () => {
    setError('');
    setNotice('');
    try {
      const template = await fabricationQuoteApi.guardrailRateBookTemplate();
      setRbDraft(template);
      setRbEffectiveFrom(todayIso());
      setNotice('Loaded starter industry guardrail template. Adjust hourly rates and save to activate.');
    } catch (e) {
      setError(readableError(e));
    }
  };

  const openPrecisionFabPack = async () => {
    setError('');
    setNotice('');
    try {
      const pack = await fabricationQuoteApi.precisionFabStarterPack();
      setStarterPack(pack);
    } catch (e) {
      setError(readableError(e));
    }
  };

  const applyPrecisionFabPack = async () => {
    if (!canWrite || saving || busy) return;
    setSaving(true);
    setError('');
    setNotice('');
    try {
      const res = await fabricationQuoteApi.applyPrecisionFabStarterPack({
        effective_from: todayIso(),
        install_rate_book: packInstallRateBook,
        install_materials: packInstallMaterials,
        overwrite_existing_skus: false,
        calibration_status: 'uncalibrated_guardrail',
      });
      if (res.rate_book) setActiveBook(res.rate_book);
      if (res.created_materials.length > 0) {
        const refreshed = await fabricationQuoteApi.listCatalogMaterials();
        setMaterials(refreshed.items);
      }
      setStarterPack(null);
      const parts: string[] = [];
      if (res.rate_book) parts.push(`RateBook "${res.rate_book.name}" (rev ${res.rate_book.revision})`);
      if (packInstallMaterials) {
        parts.push(
          `${res.created_material_count} sheet SKU(s) installed` +
            (res.skipped_existing_sku_count > 0 ? `, ${res.skipped_existing_sku_count} existing preserved` : '')
        );
      }
      setNotice(`Activated Precision Fab Starter Pack: ${parts.join(' · ')}.`);
    } catch (e) {
      setError(readableError(e));
    } finally {
      setSaving(false);
    }
  };

  const editActiveRateBook = () => {
    if (!activeBook) return;
    setRbDraft(JSON.parse(JSON.stringify(activeBook)) as RateBookRecord);
    setRbEffectiveFrom(activeBook.effective_from || todayIso());
    setNotice('');
    setError('');
  };

  const updateWorkCenterRate = (idx: number, field: keyof WorkCenterRateEntry, val: string) => {
    if (!rbDraft) return;
    const next = rbDraft.rates.work_centers.map((wc, i) => (i === idx ? { ...wc, [field]: val } : wc));
    setRbDraft({ ...rbDraft, rates: { ...rbDraft.rates, work_centers: next } });
  };

  const saveRateBook = async () => {
    if (!rbDraft || !canWrite || saving || busy) return;
    setSaving(true);
    setError('');
    setNotice('');
    try {
      const payload: Record<string, unknown> = {
        name: rbDraft.name.trim(),
        currency: rbDraft.currency,
        effective_from: rbEffectiveFrom,
        valid_until: rbDraft.valid_until || null,
        calibration_status: rbDraft.calibration_status,
        rates: rbDraft.rates,
        evidence_note: rbDraft.evidence_note.trim(),
      };
      if (rbDraft.key && rbDraft.revision) {
        payload.key = rbDraft.key;
        payload.expected_revision = rbDraft.revision;
      }
      const saved = await fabricationQuoteApi.saveRateBook(payload);
      setActiveBook(saved);
      setRbDraft(null);
      setNotice(`Saved RateBook "${saved.name}" (rev ${saved.revision}, ${saved.calibration_status}).`);
    } catch (e) {
      setError(readableError(e));
    } finally {
      setSaving(false);
    }
  };

  const applyPreset = (preset: (typeof QUICK_SHEET_PRESETS)[number]) => {
    setSkuCode(preset.sku_code);
    setMatFamily(preset.material_family);
    setAlloy(preset.alloy);
    setGaugeLabel(preset.gauge_label);
    setThicknessMm(preset.nominal_thickness_mm);
    setSheetW(preset.sheet_width_mm);
    setSheetH(preset.sheet_height_mm);
    setBasePrice(preset.base_unit_price);
    setPriceUnit('sheet');
    setNotice(`Loaded starter sheet preset ${preset.sku_code}. Confirm distributor pricing before saving.`);
  };

  const saveMaterial = async () => {
    if (!canWrite || saving || busy) return;
    if (!skuCode.trim() || !alloy.trim() || !thicknessMm.trim() || !basePrice.trim()) {
      setError('Enter SKU code, alloy, thickness (mm), and base unit price.');
      return;
    }
    setSaving(true);
    setError('');
    setNotice('');
    try {
      const saved = await fabricationQuoteApi.saveCatalogMaterial({
        sku_code: skuCode.trim(),
        material_family: matFamily,
        alloy: alloy.trim(),
        form: 'sheet',
        gauge_label: gaugeLabel.trim() || null,
        nominal_thickness_mm: thicknessMm.trim(),
        sheet_width_mm: sheetW.trim() || null,
        sheet_height_mm: sheetH.trim() || null,
        currency: activeBook?.currency || 'USD',
        base_unit_price: basePrice.trim(),
        alloy_surcharge: surcharge.trim() || '0',
        freight_per_unit: freight.trim() || '0',
        scrap_credit_pct: '0',
        price_unit: priceUnit,
        effective_from: todayIso(),
        supplier_name: supplier.trim() || null,
        is_stocked: isStocked,
        grain_restricted: grainRestricted,
        evidence_note: matNote.trim() || 'Entered via quoting catalog setup',
      });
      setMaterials(prev => [saved, ...prev.filter(m => m.key !== saved.key)]);
      setSkuCode('');
      setBasePrice('');
      setNotice(`Saved MaterialCatalog SKU ${saved.sku_code} (rev ${saved.revision}).`);
    } catch (e) {
      setError(readableError(e));
    } finally {
      setSaving(false);
    }
  };

  return (
    <>
      <Section
        title="Shop RateBook & MaterialCatalog"
        description="Effective-dated, append-only cost pools and stocked sheet pricing used by one-click auto-pricing."
        action={
          <div className="fq-actions">
            {canWrite && (
              <button
                type="button"
                className="fq-btn fq-btn-primary"
                disabled={loading || saving || busy}
                onClick={() => void openPrecisionFabPack()}
              >
                <Sparkles size={14} />
                Precision Fab Starter Pack (7 WCs + 20 SKUs)
              </button>
            )}
            <button
              type="button"
              className="fq-btn fq-btn-secondary"
              disabled={loading || saving || busy}
              onClick={() => void load()}
            >
              <RefreshCw size={14} />
              Refresh catalog
            </button>
          </div>
        }
      >
        {error && (
          <div className="fq-alert" role="alert">
            {error}
          </div>
        )}
        {notice && (
          <div className="fq-notice" role="status">
            <CheckCircle2 size={16} />
            {notice}
          </div>
        )}

        {starterPack && (
          <Card title={starterPack.label}>
            <p className="fq-hint">{starterPack.description}</p>
            <div className="fq-grid fq-grid-2" style={{ marginTop: 10, marginBottom: 10 }}>
              <Toggle
                label={`Install Precision Fab RateBook (${starterPack.rate_book.rates.work_centers.length} work centers, ${starterPack.rate_book.rates.laser_speeds?.length || 0} laser speed anchors)`}
                checked={packInstallRateBook}
                onChange={setPackInstallRateBook}
              />
              <Toggle
                label={`Install ${starterPack.materials.length} Stocked & Aerospace Sheet SKUs (preserves existing SKUs)`}
                checked={packInstallMaterials}
                onChange={setPackInstallMaterials}
              />
            </div>
            <div className="fq-table-wrap">
              <table>
                <thead>
                  <tr>
                    <th>Work center</th>
                    <th>Process</th>
                    <th>Labor / hr</th>
                    <th>Machine / hr</th>
                    <th>Setup / hr</th>
                    <th>Util %</th>
                  </tr>
                </thead>
                <tbody>
                  {starterPack.rate_book.rates.work_centers.map(wc => (
                    <tr key={wc.work_center_code}>
                      <td>
                        <strong>{wc.work_center_code}</strong>
                      </td>
                      <td>{wc.process}</td>
                      <td>USD {wc.labor_rate_per_hour}</td>
                      <td>USD {wc.machine_rate_per_hour}</td>
                      <td>USD {wc.setup_rate_per_hour || '—'}</td>
                      <td>{wc.practical_utilization_pct || '60'}%</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <div className="fq-actions" style={{ marginTop: 12 }}>
              <button
                type="button"
                className="fq-btn fq-btn-primary"
                disabled={saving || busy || (!packInstallRateBook && !packInstallMaterials)}
                onClick={() => void applyPrecisionFabPack()}
              >
                <Sparkles size={14} />
                {saving ? 'Activating…' : 'Activate Precision Fab RateBook & 20-SKU Catalog'}
              </button>
              <button type="button" className="fq-btn fq-btn-secondary" onClick={() => setStarterPack(null)}>
                Cancel
              </button>
            </div>
          </Card>
        )}

        <Card title="Active shop RateBook">
          {loading ? (
            <Empty>Loading active RateBook…</Empty>
          ) : activeBook ? (
            <>
              <div className="fq-fact-grid">
                <div>
                  <span>RateBook</span>
                  <strong>
                    {activeBook.name} (rev {activeBook.revision})
                  </strong>
                </div>
                <div>
                  <span>Calibration status</span>
                  <strong>{activeBook.calibration_status.replace(/_/g, ' ')}</strong>
                </div>
                <div>
                  <span>Effective window</span>
                  <strong>
                    {activeBook.effective_from} → {activeBook.valid_until || 'Open'}
                  </strong>
                </div>
              </div>
              {activeBook.calibration_status === 'uncalibrated_guardrail' && (
                <p className="fq-hint">
                  <ShieldAlert size={13} /> Tagged as uncalibrated guardrail — review against real Werco cost pools and
                  save a <code>shop_reviewed</code> revision.
                </p>
              )}
              <div className="fq-table-wrap">
                <table>
                  <thead>
                    <tr>
                      <th>Work center</th>
                      <th>Process</th>
                      <th>Labor / hr</th>
                      <th>Machine / hr</th>
                      <th>Util %</th>
                    </tr>
                  </thead>
                  <tbody>
                    {activeBook.rates.work_centers.map(wc => (
                      <tr key={wc.work_center_code}>
                        <td>
                          <strong>{wc.work_center_code}</strong>
                        </td>
                        <td>{wc.process}</td>
                        <td>
                          {activeBook.currency} {wc.labor_rate_per_hour}
                        </td>
                        <td>
                          {activeBook.currency} {wc.machine_rate_per_hour}
                        </td>
                        <td>{wc.practical_utilization_pct || '60'}%</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
              {canWrite && !rbDraft && (
                <div className="fq-actions">
                  <button type="button" className="fq-btn fq-btn-secondary" onClick={editActiveRateBook}>
                    <BookOpen size={14} />
                    Revise RateBook rates
                  </button>
                </div>
              )}
            </>
          ) : (
            <div>
              <p className="fq-hint">
                No active RateBook is saved yet. Load the starter industry guardrail template (explicitly tagged
                uncalibrated), adjust to Werco’s shop rates, and save revision 1.
              </p>
              {canWrite && (
                <div className="fq-actions">
                  <button
                    type="button"
                    className="fq-btn fq-btn-primary"
                    disabled={saving || busy}
                    onClick={() => void loadStarterTemplate()}
                  >
                    <BookOpen size={15} />
                    Load starter guardrail RateBook template
                  </button>
                </div>
              )}
            </div>
          )}

          {rbDraft && (
            <div className="fq-subcard" style={{ marginTop: 14 }}>
              <h4>{rbDraft.key ? `Append revision ${(rbDraft.revision || 0) + 1}` : 'Save new RateBook'}</h4>
              <fieldset disabled={!canWrite || saving || busy}>
                <div className="fq-grid fq-grid-3">
                  <TextField
                    label="RateBook name"
                    value={rbDraft.name}
                    onChange={name => setRbDraft({ ...rbDraft, name })}
                  />
                  <SelectField
                    label="Calibration status"
                    value={rbDraft.calibration_status}
                    onChange={val =>
                      setRbDraft({ ...rbDraft, calibration_status: val as RateBookCalibrationStatus })
                    }
                    options={[
                      { value: 'uncalibrated_guardrail', label: 'Uncalibrated guardrail' },
                      { value: 'shop_reviewed', label: 'Shop reviewed' },
                      { value: 'calibrated', label: 'Calibrated to actuals' },
                    ]}
                  />
                  <TextField label="Effective from" value={rbEffectiveFrom} onChange={setRbEffectiveFrom} />
                </div>
                <div className="fq-table-wrap">
                  <table>
                    <thead>
                      <tr>
                        <th>Work center</th>
                        <th>Labor rate / hr</th>
                        <th>Machine rate / hr</th>
                      </tr>
                    </thead>
                    <tbody>
                      {rbDraft.rates.work_centers.map((wc, idx) => (
                        <tr key={wc.work_center_code}>
                          <td>
                            {wc.work_center_code} ({wc.process})
                          </td>
                          <td>
                            <input
                              aria-label={`${wc.work_center_code} labor rate`}
                              type="text"
                              value={wc.labor_rate_per_hour}
                              onChange={e => updateWorkCenterRate(idx, 'labor_rate_per_hour', e.target.value)}
                            />
                          </td>
                          <td>
                            <input
                              aria-label={`${wc.work_center_code} machine rate`}
                              type="text"
                              value={wc.machine_rate_per_hour}
                              onChange={e => updateWorkCenterRate(idx, 'machine_rate_per_hour', e.target.value)}
                            />
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
                <TextField
                  label="Evidence note"
                  value={rbDraft.evidence_note}
                  onChange={evidence_note => setRbDraft({ ...rbDraft, evidence_note })}
                />
              </fieldset>
              <div className="fq-actions">
                <button
                  type="button"
                  className="fq-btn fq-btn-primary"
                  disabled={!canWrite || saving || busy}
                  onClick={() => void saveRateBook()}
                >
                  {saving ? 'Saving…' : 'Save RateBook revision'}
                </button>
                <button type="button" className="fq-btn fq-btn-secondary" onClick={() => setRbDraft(null)}>
                  Cancel
                </button>
              </div>
            </div>
          )}
        </Card>
      </Section>

      <Section
        title="Stocked sheet MaterialCatalog"
        description="Effective-dated sheet SKUs automatically enriched with live company-owned ERP inventory pricing (on-hand weighted avg → latest committed PO → standard cost) when available."
        action={
          canWrite ? (
            <button
              type="button"
              className="fq-btn fq-btn-secondary"
              disabled={loading || saving || syncingInv || busy}
              onClick={() => void syncInventoryPrices()}
            >
              <PackageCheck size={14} />
              {syncingInv ? 'Syncing inventory…' : 'Sync & import from inventory'}
            </button>
          ) : undefined
        }
      >
        <div className="fq-subcard" style={{ marginBottom: 12 }}>
          <div className="fq-grid fq-grid-2">
            <Toggle
              label="Use live ERP inventory pricing when available (on-hand avg → latest PO → std cost)"
              checked={useInventoryPricing}
              onChange={setUseInventoryPricing}
            />
            <div className="fq-hint" style={{ alignSelf: 'center' }}>
              {invSummary && invSummary.enabled ? (
                <>
                  <strong>
                    {invSummary.matched_count} of {invSummary.total_catalog_items}
                  </strong>{' '}
                  catalog SKU(s) priced from live inventory ({invSummary.on_hand_count} on-hand ·{' '}
                  {invSummary.latest_po_count} latest PO · {invSummary.standard_cost_count} std cost).
                  {invSummary.unimported_inventory_sheet_count > 0 && (
                    <>
                      {' '}
                      <strong>{invSummary.unimported_inventory_sheet_count}</strong> additional stocked sheet(s) in
                      inventory ready to import.
                    </>
                  )}
                </>
              ) : (
                'Showing saved catalog snapshot prices only. Enable live inventory pricing to overlay company-owned stock costs.'
              )}
            </div>
          </div>
        </div>

        {canWrite && (
          <Card title="Add stocked sheet SKU">
            <div className="fq-actions" style={{ marginBottom: 10 }}>
              <span className="fq-hint">Starter presets:</span>
              {QUICK_SHEET_PRESETS.map(p => (
                <button
                  key={p.sku_code}
                  type="button"
                  className="fq-btn fq-btn-secondary"
                  disabled={saving || busy}
                  onClick={() => applyPreset(p)}
                >
                  {p.label}
                </button>
              ))}
            </div>
            <fieldset disabled={saving || busy}>
              <div className="fq-grid fq-grid-3">
                <TextField label="SKU code" value={skuCode} onChange={setSkuCode} placeholder="AL-6061-063-48X120" />
                <SelectField
                  label="Material family"
                  value={matFamily}
                  onChange={v => setMatFamily(v as MaterialFamily)}
                  options={MATERIAL_FAMILIES}
                />
                <TextField label="Alloy" value={alloy} onChange={setAlloy} placeholder="6061-T6" />
                <TextField label="Thickness (mm)" value={thicknessMm} onChange={setThicknessMm} />
                <TextField label="Sheet width (mm)" value={sheetW} onChange={setSheetW} />
                <TextField label="Sheet height (mm)" value={sheetH} onChange={setSheetH} />
                <TextField label="Base price" value={basePrice} onChange={setBasePrice} placeholder="145.00" />
                <TextField label="Alloy surcharge" value={surcharge} onChange={setSurcharge} />
                <TextField label="Freight / unit" value={freight} onChange={setFreight} />
                <SelectField
                  label="Price unit"
                  value={priceUnit}
                  onChange={v => setPriceUnit(v as 'sheet' | 'kg' | 'lb' | 'ft2' | 'm2')}
                  options={[
                    { value: 'sheet', label: 'Per sheet' },
                    { value: 'lb', label: 'Per lb' },
                    { value: 'kg', label: 'Per kg' },
                    { value: 'ft2', label: 'Per ft²' },
                    { value: 'm2', label: 'Per m²' },
                  ]}
                />
                <TextField label="Gauge label" value={gaugeLabel} onChange={setGaugeLabel} />
                <TextField label="Supplier" value={supplier} onChange={setSupplier} placeholder="Optional" />
              </div>
              <div className="fq-grid fq-grid-2">
                <Toggle label="Stocked in shop" checked={isStocked} onChange={setIsStocked} />
                <Toggle label="Grain restricted (0°/180° only)" checked={grainRestricted} onChange={setGrainRestricted} />
              </div>
              <TextField label="Pricing basis / evidence note" value={matNote} onChange={setMatNote} />
            </fieldset>
            <div className="fq-actions">
              <button
                type="button"
                className="fq-btn fq-btn-primary"
                disabled={saving || busy || !skuCode.trim() || !basePrice.trim()}
                onClick={() => void saveMaterial()}
              >
                <Plus size={14} />
                {saving ? 'Saving…' : 'Save material SKU'}
              </button>
            </div>
          </Card>
        )}

        {!materials.length ? (
          <Empty>
            <Layers size={24} />
            No sheet SKUs in MaterialCatalog yet. Add your stocked sheets above so auto-pricing can nest and price
            material automatically.
          </Empty>
        ) : (
          <div className="fq-table-wrap">
            <table>
              <thead>
                <tr>
                  <th>SKU</th>
                  <th>Material</th>
                  <th>Thickness</th>
                  <th>Sheet size (mm)</th>
                  <th>Effective cost</th>
                  <th>Pricing source</th>
                  <th>Stocked</th>
                </tr>
              </thead>
              <tbody>
                {materials.map(m => {
                  const inv = m.inventory_pricing;
                  const fromInv = Boolean(inv?.matched && m.pricing_source && m.pricing_source !== 'catalog');
                  const differs =
                    fromInv &&
                    (m.catalog_effective_unit_cost !== m.effective_unit_cost ||
                      m.catalog_price_unit !== m.price_unit);
                  return (
                    <tr key={`${m.key}-${m.revision}`}>
                      <td>
                        <strong>{m.sku_code}</strong>
                        <div className="fq-hint">rev {m.revision}</div>
                      </td>
                      <td>
                        {m.material_family.replace('_', ' ')} · {m.alloy}
                      </td>
                      <td>
                        {m.nominal_thickness_mm} mm{m.gauge_label ? ` (${m.gauge_label})` : ''}
                      </td>
                      <td>
                        {m.sheet_width_mm && m.sheet_height_mm ? `${m.sheet_width_mm} × ${m.sheet_height_mm}` : '—'}
                      </td>
                      <td>
                        <strong>
                          {m.currency} {m.effective_unit_cost} / {m.price_unit}
                        </strong>
                        {differs && m.catalog_effective_unit_cost && (
                          <div className="fq-hint">
                            Catalog fallback: {m.currency} {m.catalog_effective_unit_cost} /{' '}
                            {m.catalog_price_unit || m.price_unit}
                          </div>
                        )}
                      </td>
                      <td>
                        <span className={`fq-pill ${fromInv ? 'fq-pill-green' : ''}`}>
                          {pricingSourceLabel(m.pricing_source)}
                        </span>
                        {fromInv && inv && (
                          <div className="fq-hint">
                            {inv.part_number}
                            {inv.on_hand_qty && inv.on_hand_qty !== '0' ? ` · ${inv.on_hand_qty} on hand` : ''}
                            {inv.po_number ? ` · ${inv.po_number}` : ''}
                          </div>
                        )}
                      </td>
                      <td>{m.is_stocked ? 'Yes' : 'Special order'}</td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </Section>
    </>
  );
}
