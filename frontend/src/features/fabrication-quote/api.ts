import api from '../../services/api';
import type { ActualObservation, AiApplySection, AiCompleteQuoteResponse, AiDrawingApplyResponse, AiDrawingExtractResponse, AutoDraftApplyResponse, AutoPriceApplyResponse, AutoPricePreviewResponse, AutoPriceRequest, CalculationResult, CommercialTerms, DueDatePromiseResult, IntakeTriageReport, InventoryPricingSummary, MaterialCatalogItem, NestCandidatesResponse, ProcessProfile, ProcessProfileWrite, QuantityTier, QuotePlan, QuoteRecord, QuoteSummary, QuoteWrite, RateBookRecord, RevisionSummary, SaveCommercialTermsPayload, SyncInventoryPricingResponse } from './types';

const base = '/fabrication-quotes';
export const fabricationQuoteApi = {
  profiles: () => api.request<{ items: ProcessProfile[]; total: number }>({ method: 'GET', url: '/fabrication-quote-profiles', params: { per_page: 200 } }),
  saveProfile: (profile: ProcessProfileWrite) => api.request<ProcessProfile>({ method: 'POST', url: '/fabrication-quote-profiles', data: profile }),
  list: (params: { page?: number; per_page?: number; search?: string } = {}) => api.request<{ items: QuoteSummary[]; total: number }>({ method: 'GET', url: base, params }),
  capabilities: () => api.request<{ can_write: boolean }>({ method: 'GET', url: `${base}/capabilities` }),
  get: (id: number) => api.request<QuoteRecord>({ method: 'GET', url: `${base}/${id}` }),
  create: (write: QuoteWrite, request_key?: string) => api.request<QuoteRecord>({ method: 'POST', url: base, data: { ...write, request_key } }),
  save: (id: number, expected_revision: number, write: QuoteWrite) => api.request<QuoteRecord>({ method: 'PUT', url: `${base}/${id}`, data: { ...write, expected_revision } }),
  calculate: (plan: QuotePlan, quote_id?: number) => api.request<CalculationResult>({ method: 'POST', url: `${base}/calculate`, data: { plan, quote_id } }),
  approve: (id: number, expected_revision: number, review_note: string) => api.request<QuoteRecord>({ method: 'POST', url: `${base}/${id}/approve`, data: { expected_revision, review_note } }),
  revise: (id: number, expected_revision: number) => api.request<QuoteRecord>({ method: 'POST', url: `${base}/${id}/revise`, data: { expected_revision } }),
  handoff: (id: number, expected_revision: number) => api.request<QuoteRecord>({ method: 'POST', url: `${base}/${id}/handoff`, data: { expected_revision } }),
  upload: (id: number, expected_revision: number, file: File, units_override?: string) => {
    const data = new FormData(); data.append('file', file); data.append('expected_revision', String(expected_revision));
    if (units_override) data.append('units_override', units_override);
    return api.request<QuoteRecord>({ method: 'POST', url: `${base}/${id}/files`, data, headers: { 'Content-Type': undefined } });
  },
  download: (id: number, fileId: number) => api.request<Blob>({ method: 'GET', url: `${base}/${id}/files/${fileId}/content`, responseType: 'blob' }),
  nest: (data: unknown) => api.request<Record<string, unknown>>({ method: 'POST', url: `${base}/nest`, data }),
  nestCandidates: (id: number) => api.request<NestCandidatesResponse>({ method: 'GET', url: `${base}/${id}/nest-candidates` }),
  validateNest: (id: number, input: unknown, result: unknown) => api.request<Record<string, unknown>>({ method: 'POST', url: `${base}/${id}/nest-validate`, data: { input, result } }),
  saveNest: (id: number, expected_revision: number, input: unknown) => api.request<QuoteRecord>({ method: 'POST', url: `${base}/${id}/nests`, data: { expected_revision, input } }),
  revisions: (id: number) => api.request<{ items: RevisionSummary[] }>({ method: 'GET', url: `${base}/${id}/revisions` }),
  revision: (id: number, revision: number) => api.request<Record<string, unknown>>({ method: 'GET', url: `${base}/${id}/revisions/${revision}` }),
  export: (id: number) => api.request<Record<string, unknown>>({ method: 'GET', url: `${base}/${id}/export` }),
  actuals: (id: number) => api.request<{ items: Record<string, unknown>[] }>({ method: 'GET', url: `${base}/${id}/actuals` }),
  addActual: (id: number, observation: ActualObservation) => api.request<Record<string, unknown>>({ method: 'POST', url: `${base}/${id}/actuals`, data: observation }),
  intakeTriage: (id: number) => api.request<IntakeTriageReport>({ method: 'GET', url: `${base}/${id}/intake-triage` }),
  previewAutoDraft: (id: number, body: { default_quantity?: string; include_assumptions?: boolean; mode?: 'merge' | 'replace_unreviewed' }) => api.request<{ quote_id: number; revision: number; added_summary: AutoDraftApplyResponse['added_summary']; proposed_plan: QuotePlan; calculation: CalculationResult; triage: IntakeTriageReport }>({ method: 'POST', url: `${base}/${id}/auto-draft/preview`, data: body }),
  applyAutoDraft: (id: number, body: { expected_revision: number; default_quantity?: string; include_assumptions?: boolean; mode?: 'merge' | 'replace_unreviewed' }) => api.request<AutoDraftApplyResponse>({ method: 'POST', url: `${base}/${id}/auto-draft`, data: body }),
  aiExtractDrawing: (quoteId: number, fileId: number, body: { max_pages?: number; confidence_threshold?: number; escalate_reasoning?: boolean; confirm_non_export_controlled?: boolean }) => api.request<AiDrawingExtractResponse>({ method: 'POST', url: `${base}/${quoteId}/files/${fileId}/ai-extract`, data: body }),
  applyAiDrawingExtract: (quoteId: number, fileId: number, body: { expected_revision: number; extract_token: string; sections?: AiApplySection[]; target_part_id?: string | null; auto_complete?: boolean; accept_reviewed?: boolean }) => api.request<AiDrawingApplyResponse>({ method: 'POST', url: `${base}/${quoteId}/files/${fileId}/ai-extract/apply`, data: body }),
  aiCompleteQuote: (quoteId: number, body: { expected_revision: number; fill_missing_inputs?: boolean; accept_reviewed?: boolean }) => api.request<AiCompleteQuoteResponse>({ method: 'POST', url: `${base}/${quoteId}/ai-complete`, data: body }),
  previewAutoPrice: (id: number, body: AutoPriceRequest) => api.request<AutoPricePreviewResponse>({ method: 'POST', url: `${base}/${id}/auto-price/preview`, data: body }),
  applyAutoPrice: (id: number, body: AutoPriceRequest & { expected_revision: number }) => api.request<AutoPriceApplyResponse>({ method: 'POST', url: `${base}/${id}/auto-price`, data: body }),
  guardrailRateBookTemplate: () => api.request<RateBookRecord>({ method: 'GET', url: '/fabrication-quote-catalog/rate-books/industry-guardrail-template' }),
  precisionFabStarterPack: () => api.request<{ preset_id: string; label: string; description: string; rate_book: RateBookRecord; materials: Record<string, unknown>[] }>({ method: 'GET', url: '/fabrication-quote-catalog/presets/precision-fab' }),
  applyPrecisionFabStarterPack: (data: { effective_from?: string | null; install_rate_book?: boolean; install_materials?: boolean; overwrite_existing_skus?: boolean; calibration_status?: 'uncalibrated_guardrail' | 'shop_reviewed' }) => api.request<{ preset_id: string; effective_from: string; rate_book: RateBookRecord | null; created_material_count: number; skipped_existing_sku_count: number; skipped_existing_skus: string[]; created_materials: MaterialCatalogItem[] }>({ method: 'POST', url: '/fabrication-quote-catalog/presets/precision-fab/apply', data }),
  activeRateBook: () => api.request<RateBookRecord>({ method: 'GET', url: '/fabrication-quote-catalog/rate-books/active' }),
  listRateBooks: () => api.request<{ items: RateBookRecord[]; total: number }>({ method: 'GET', url: '/fabrication-quote-catalog/rate-books', params: { per_page: 50 } }),
  saveRateBook: (data: Record<string, unknown>) => api.request<RateBookRecord>({ method: 'POST', url: '/fabrication-quote-catalog/rate-books', data }),
  listCatalogMaterials: (params?: { use_inventory_pricing?: boolean }) => api.request<{ items: MaterialCatalogItem[]; total: number; inventory_pricing_summary?: InventoryPricingSummary }>({ method: 'GET', url: '/fabrication-quote-catalog/materials', params: { per_page: 200, use_inventory_pricing: params?.use_inventory_pricing ?? true } }),
  saveCatalogMaterial: (data: Record<string, unknown>) => api.request<MaterialCatalogItem>({ method: 'POST', url: '/fabrication-quote-catalog/materials', data }),
  syncInventoryMaterialPricing: (data?: { effective_from?: string | null; import_missing_sheets?: boolean; dry_run?: boolean }) => api.request<SyncInventoryPricingResponse>({ method: 'POST', url: '/fabrication-quote-catalog/materials/sync-inventory-pricing', data: { import_missing_sheets: true, dry_run: false, ...(data || {}) } }),
  commercial: (id: number) => api.request<CommercialTerms>({ method: 'GET', url: `${base}/${id}/commercial` }),
  saveCommercial: (id: number, data: SaveCommercialTermsPayload) => api.request<CommercialTerms>({ method: 'PUT', url: `${base}/${id}/commercial`, data }),
  computeDueDatePromise: (id: number, data: { engineering_days?: number; material_procurement_days?: number; outside_service_days?: number; include_contingent_rfq?: boolean; buffer_factor?: number }) => api.request<DueDatePromiseResult>({ method: 'POST', url: `${base}/${id}/due-date-promise`, data }),
  computeQuantityTiers: (id: number, quantities: string[]) => api.request<{ quote_id: number; currency: string; quantity_tiers: QuantityTier[] }>({ method: 'POST', url: `${base}/${id}/quantity-tiers/compute`, data: { quantities } }),
};
