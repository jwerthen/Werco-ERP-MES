import type {
  BOMExploded,
  ImportCommitRequest,
  ImportCommitResponse,
  ImportPreview,
  PartWhereUsedResponse,
} from '../types/engineering';
import type {
  MaterialPriceHistoryParams,
  MaterialPriceHistoryResponse,
  MaterialPriceHistoryDetailParams,
  MaterialPriceHistoryDetail,
} from '../types/materialPriceHistory';
import type { EmailRecipientsSettings } from '../types/emailRecipients';
import type {
  ChangeLogImportCommitRequest,
  ChangeLogImportPreviewRequest,
  ChangeLogImportResponse,
} from '../types/partChangeImport';
import type { LowStockAlert } from '../types/lowStock';
import type {
  LaserNestPartRow,
  LaserNestPartUpdate,
  NestPartsAiReadResponse,
  NestPartsAiReadUploadRequest,
  NestPartsMatchRequest,
  NestPartsMatchResponse,
  PartNestList,
  UnmatchedNestPartListParams,
  UnmatchedNestPartListResponse,
} from '../types/nestParts';
import type { UserDepartments } from '../types/userDepartments';
import type {
  CustomReportRequest,
  CustomReportResult,
  ReportDataSourceCatalog,
  ReportTemplate,
  ReportTemplateCreate,
  ReportTemplateUpdate,
} from '../types/reportBuilder';
import type {
  ApiToken,
  ApiTokenCreateInput,
  ApiTokenIssued,
  ApiTokenListParams,
  ApiTokenListResponse,
} from '../types/apiToken';
import type {
  CustomerContractCreateInput,
  CustomerContractUpdateInput,
  CustomerExportControl,
} from '../types/exportControl';
import type { InventoryOwnershipChange, InventoryOwnershipChangeResult, OwnershipType } from '../types/ownership';
import type {
  NestTieCoverageResponse,
  ProposedNestTie,
  UntiedNestListParams,
  UntiedNestListResponse,
  UntiedSheetReportResponse,
  WorkOrderNestTieSummary,
} from '../types/untiedNests';
import type {
  NestPartsBackfillAiReadRequest,
  NestPartsBackfillAiReadResponse,
  NestPartsBackfillCommitRequest,
  NestPartsBackfillCommitResponse,
  NestPartsBackfillCommitUnitRequest,
  NestPartsBackfillCommitUnitResponse,
  NestPartsBackfillPreviewRequest,
  NestPartsBackfillPreviewResponse,
  NestPartsMatchRequest as BackfillNestPartsMatchRequest,
  NestPartsMatchResponse as BackfillNestPartsMatchResponse,
} from '../types/laserNestPartsBackfill';
import {
  normalizeDocumentAccessReview,
  type DocumentAccessChangeRequest,
  type DocumentAccessChangeResult,
  type DocumentAccessLevel,
  type DocumentAccessReview,
  type UserExportAuthorizationRequest,
} from '../types/documentAccess';
import axios, { AxiosInstance, AxiosError, AxiosRequestConfig } from 'axios';
import { normalizeAxiosErrorDetail, parseBlobErrorBody } from '../utils/apiError';
import { floorPinReauthMessage, isFloorPinReauthRequired } from './badgeSignOn';

/** `/auth/refresh` answers 403 `Account is locked` for a temporary lockout. */
function isTemporaryAccountLock(error: unknown): boolean {
  const response = (error as { response?: { status?: unknown; data?: { detail?: unknown } } } | null)?.response;
  return response?.status === 403 && response.data?.detail === 'Account is locked';
}

/** `/auth/refresh` is limited to 30 requests per minute per IP. */
function isRefreshRateLimited(error: unknown): boolean {
  const response = (error as { response?: { status?: unknown } } | null)?.response;
  return response?.status === 429;
}

/**
 * A lock or a refresh 429 is temporary: keep the session and wait before the
 * next `/auth/refresh`. Retrying either on every request would burn the 30/min
 * limit and a later 429 used to log the session out.
 */
function isRetryableRefreshRefusal(error: unknown): boolean {
  return isTemporaryAccountLock(error) || isRefreshRateLimited(error);
}

/** Stay under the 30/min refresh limit while a lock or 429 is in force. */
const REFRESH_RETRY_BACKOFF_MS = 30_000;
import { PIN_REAUTH_REASON, setSignInNotice } from '../utils/signInNotice';
import { isBadgeSignIn, MUST_CHANGE_PASSWORD_DETAIL } from '../utils/passwordChangeGate';
import { downloadFilename } from '../utils/contentDisposition';
import { parseProductionCalendar } from '../utils/productionCalendar';
import {
  LoginResponse,
  UserCreate,
  PartCreate,
  PartUpdate,
  PartListParams,
  WorkCenterCreate,
  WorkCenterUpdate,
  CustomerCreate,
  CustomerNameOption,
  CustomerStatsResponse,
} from '../types/api';
import {
  User,
  UserEngineeringAuthorizationRequest,
  Company,
  FloorPinPolicyResponse,
  Part,
  PartRevisionBumpRequest,
  PartRevisionBumpResult,
  PartRevisionCarryPreview,
  PartRevisionHistoryEntry,
  PartRenumberImpact,
  PartRenumberResult,
  WorkCenter,
  LaserNestManualInput,
  LaserNestManualResponse,
  LaserNestUpdateInput,
  LaserNestPdfExtraction,
  LaserNestPackagePreview,
  LaserNestImportRow,
  LaserNestPackageImportResult,
  LaserNestReplacePayload,
  LaserNestReplaceResult,
  LaserNestReplaceValues,
  LaserNestRevisionList,
  LaserNestRevisionLogParams,
  TemplateNestList,
  TemplateNestReplacePayload,
  TemplateNestReplaceResult,
  SheetMatchProvenance,
  DispatchBoardResponse,
  RunOrderUpdateResponse,
  RunOrderUpdateRequest,
  DispatchWorkOrderBoardResponse,
  DispatchLane,
  WorkOrderOrderUpdateRequest,
  OperationOrderUpdateRequest,
  OperationDocumentsResponse,
  MaterialAllocation,
  MaterialAllocationCreatePayload,
  MaterialAllocationUpdatePayload,
  MaterialConsumptionLine,
  MaterialReturnRequest,
  MaterialReturnResult,
  BackflushPreviewResponse,
  PartBackflushReadiness,
  BOMUomMismatchParams,
  BOMUomMismatchReport,
  WorkOrderDuplicateResult,
  WorkOrderRestoreResponse,
  WorkOrderResumeResponse,
  WorkOrderBulkReleaseRequest,
  WorkOrderBulkReleaseResponse,
  WorkOrderChangePartRequest,
  WorkOrderChangePartResponse,
  WorkOrderBulkChangePartRequest,
  WorkOrderBulkChangePartResponse,
  WorkOrderTemplate,
  WorkOrderTemplateCreatePayload,
  WorkOrderTemplateListResult,
  WorkOrderTemplateRefreshPayload,
  WorkOrderTemplateUpdatePayload,
  WorkOrderTemplateUsePayload,
  WorkOrderTemplateUseResult,
  InventoryTransaction,
  InventoryTransactionParams,
  ResumeOperationResult,
  ClearedReceipt,
  InventoryCombinePreview,
  InventoryCombineRequest,
  InventoryCombineResult,
  PartActivationResult,
  ShopFloorCompleteOperationRequest,
  OfficeOperationCompleteOptions,
  OfficeOperationCompleteResult,
  OperationInspectionRequest,
  OperationInspectionResponse,
  WorkOrderOperationUpdatePayload,
  WorkOrderOperationAddPayload,
  WorkOrderOperation,
  OperationRoutingReasonPayload,
  OperationsMoveWorkCenterPayload,
  OperationsMoveWorkCenterResponse,
  OperationsResequencePayload,
  OperationsResequenceResponse,
  RoutingChangeResponse,
} from '../types';
import { ScanResolveRequest, ScanResolveResult } from '../types/scan';
import type {
  CommentCreateInput,
  CommentEntityType,
  CommentResponse,
  CommentUpdateInput,
  MentionableUser,
  WatchState,
} from '../types/comments';
import type {
  AslImportResponse,
  AslVendor,
  SupplierApprovalCheck,
  VendorApprovalUpdate,
  VendorReevaluationDue,
} from '../types/supplierApproval';
import type {
  POFlowdownProfile,
  POFlowdownProfileUpdate,
  POQualityClause,
  POQualityClauseCreate,
  POQualityClauseUpdate,
} from '../types/poFlowdown';
import type {
  MaintenanceAsset,
  MaintenanceAssetHistory,
  MaintenanceAssetInput,
  MaintenanceAssetUpdate,
  MaintenanceLogCreate,
  MaintenanceLogEntry,
  MaintenanceSchedule,
  MaintenanceScheduleUpdate,
  MaintenanceWorkOrder,
  MaintenanceWorkCenterHistory,
  MaintenanceWorkOrderCompleted,
  MaintenanceWorkOrderLogs,
  PmImportResponse,
} from '../types/maintenance';
import {
  SPCCapability,
  SPCChartData,
  SPCCharacteristic,
  SPCCharacteristicCreate,
  SPCCharacteristicUpdate,
  SPCControlLimit,
  SPCDashboard,
  SPCMeasurement,
  SPCMeasurementBatchCreate,
  SPCOutOfControlAlert,
  SPCViolationsResponse,
} from '../types/spc';
import {
  AIInteractionEventInput,
  AIOutcomeInput,
  AIRecommendation,
  AIRecommendationApplyResult,
  AIRecommendationFeedbackInput,
  AIRecommendationInput,
  AIRecommendationStatus,
} from '../types/aiLearning';
import {
  NaturalLanguageSearchResponse,
  WorkOrderBlocker,
  WorkOrderBlockerInput,
  WorkOrderBlockerStatus,
  WorkOrderBlockerWriteResult,
} from '../types/aiForward';
import { AIUsageSummaryResponse } from '../types/aiUsage';
import { DisplayToken, DisplayTokenCreateInput, DisplayTokenIssued, SetupCodeResponse } from '../types/wallboard';
import { ScrapReasonCode } from '../types/scrapReason';
import {
  AdoptionMetricsResponse,
  FlowMetricsResponse,
  FpyResponse,
  ScrapParetoResponse,
  ShipOtdReportResponse,
  WipAgingResponse,
} from '../types/leanAnalytics';
import { CopilotChatRequest, CopilotChatResponse, CopilotStreamEvent, CopilotStreamHandlers } from '../types/copilot';
import type { HankBriefing } from '../types/hank';
import type {
  LaborReviewListParams,
  LaborReviewListResponse,
  SetClockOutRequest,
  SetClockOutResponse,
  TimeEntryApprovalResult,
} from '../types/laborReview';
import type {
  BulkApproveItem,
  BulkApproveResponse,
  ClockPromptAnswerResponse,
  ClockPromptAnswerValue,
  ClockPromptSurface,
  LaborAiPreview,
  LaborAiRunResponse,
  LaborAiSettingsResponse,
  LaborAiSettingsUpdate,
  LaborAiSummary,
  LaborStandardsListParams,
  LaborStandardsListResponse,
} from '../types/laborAi';
import type { HankCapabilities, HankTask, HankTaskCreate, HankTaskCommand, HankTaskList } from '../types/hankTasks';
import type { HankWatchCreate } from '../types/hankWatches';
import type { HankPreferencesCommand, HankPreferencesResponse, HankPreferencesUpdate } from '../types/hankPreferences';
import type { ChangeOwnPasswordRequest, ChangeOwnPasswordResponse } from '../types/password';
import type {
  HankEvidence,
  HankHandoff,
  HankHandoffCreate,
  HankHandoffList,
  HankRoutine,
  HankRoutineValues,
  HankRoutineRun,
  HankRoutineAdvance,
  HankWorkQueue,
  HankWorkState,
} from '../types/hankWork';
import type {
  HankIntakeBatch,
  HankIntakeBatchList,
  HankIntakeFile,
  HankIntakePlan,
  HankIntakeReceivingDraft,
  HankIntakePurchaseOrderDraft,
  HankSourcePreview,
} from '../types/hankIntake';
import {
  EntityImportResponse,
  ImportTemplateIndexResponse,
  PurchaseOrderImportResponse,
  UserImportResponse,
  WorkOrderImportResponse,
} from '../types/importKit';
import { RoutingImportResponse } from '../types/engineering';
import type { LotTraceResponse, SerialTraceResponse, TraceSearchResult } from '../types/traceability';
import type { ReceiveInventoryRequest } from '../types/inventoryReceive';
import {
  NotificationCatalogEntry,
  NotificationItem,
  NotificationListParams,
  NotificationListResponse,
  NotificationPreferences,
  NotificationPreferencesUpdate,
  TestSmsResponse,
} from '../types/notification';
import {
  AddressValidationRequest,
  AddressValidationResult,
  BuyBolRequest,
  BuyBolResult,
  BuyLabelRequest,
  BuyLabelResult,
  CarrierAccount,
  CarrierAccountCreate,
  CarrierAccountUpdate,
  CarrierConnectionTestResult,
  CompanyShippingProfile,
  CompanyShippingProfileUpdate,
  CertificateOfConformance,
  MarkShippedResult,
  ReadyToShipRow,
  ReleaseExceptionAcknowledgment,
  ShipmentDetail,
  ShipmentSummary,
  RateQuote,
  RateShopRequest,
  SchedulePickupRequest,
  SchedulePickupResult,
  ShipmentTracking,
  VoidRefundResult,
} from '../types/shipping';
import { PrintLabelResponse, PrintProfile, PrintProfileUpdate } from '../types/print';
import {
  SigninStationCreate,
  SigninStationListResponse,
  SigninStationResponse,
  VisitorLogListResponse,
  VisitorLogResponse,
  VisitorManualEntryRequest,
} from '../types/visitor';
import type { WorkOrderOperationsPreview, WorkOrderProcessSheetGapResponse } from '../types/workOrderProcessSheet';
import { KioskStationCreate, KioskStationListResponse, KioskStationResponse } from '../types/kioskStation';
import {
  FAIPrefillResult,
  OperationStepRecord,
  OperationStepRecordInput,
  OperationStepSupersedeInput,
  OperationStepsView,
  ProcessSheet,
  ProcessSheetCreateInput,
  ProcessSheetListItem,
  ProcessSheetListParams,
  ProcessSheetStep,
  ProcessSheetStepInput,
  ProcessSheetUpdateInput,
  QualityHoldInput,
  QualityHoldResult,
  StepAttachmentResult,
} from '../types/processSheet';

const API_BASE_URL = process.env.REACT_APP_API_URL || 'http://localhost:8000/api/v1';

// ETag cache for conditional requests
interface CacheEntry {
  etag: string;
  data: unknown;
  timestamp: number;
}

type RefreshSubscriber = {
  resolve: (token: string) => void;
  reject: (error: unknown) => void;
};

// Global cache for ETag-based conditional requests
const etagCache = new Map<string, CacheEntry>();
const ETAG_CACHE_MAX_SIZE = 500;

// Evict oldest entries when cache exceeds max size
function pruneEtagCache(): void {
  if (etagCache.size <= ETAG_CACHE_MAX_SIZE) return;
  // Map iterates in insertion order; delete oldest entries
  const excess = etagCache.size - ETAG_CACHE_MAX_SIZE;
  let removed = 0;
  for (const key of Array.from(etagCache.keys())) {
    if (removed >= excess) break;
    etagCache.delete(key);
    removed++;
  }
}

// Cache TTL in milliseconds (5 minutes)
const CACHE_TTL = 5 * 60 * 1000;

// Import Center uploads: dry-run validation is a bounded server-side parse, so 120s is
// generous. Commits write per-row (with audit logging, and bcrypt for user imports), so a
// legitimate max-size commit can run past 120s — aborting the client while the server keeps
// importing would misreport an in-flight import as a failure. Allow commits up to 10 minutes.
const importTimeout = (dryRun: boolean): number => (dryRun ? 120_000 : 600_000);

/** Append the replace `values` JSON field only when at least one field changed (absent = unchanged). */
function appendReplaceValues(formData: FormData, values?: LaserNestReplaceValues): void {
  if (values && Object.keys(values).length > 0) formData.append('values', JSON.stringify(values));
}

class ApiService {
  /** Feature APIs share the authenticated, tenant-aware transport and refresh logic. */
  async request<T>(config: AxiosRequestConfig): Promise<T> {
    const response = await this.api.request<T>(config);
    return response.data;
  }

  /** Admin > System Health: worker heartbeat, cron jobs and the notification backlog (Admin only, read-only). */
  async getSystemHealth(): Promise<import('../types/systemHealth').SystemHealth> {
    return (await this.api.get('/admin/system-health')).data;
  }

  async getRuntimeMetricSummary(params: {
    days?: number;
    page?: number;
    device?: string;
    release?: string;
    route?: string;
  }): Promise<import('../types/runtimeMetrics').RuntimeMetricSummary> {
    return (await this.api.get('/runtime-metrics/summary', { params })).data;
  }

  async setRuntimeMetricsEnabled(enabled: boolean): Promise<{ enabled: boolean; retention_days: number }> {
    const response = await this.changeRuntimeMetrics('PUT', '/config', { enabled });
    return response.json();
  }

  async clearRuntimeMetrics(): Promise<void> {
    await this.changeRuntimeMetrics('DELETE', '/samples');
  }

  private async changeRuntimeMetrics(method: 'PUT' | 'DELETE', path: string, body?: { enabled: boolean }) {
    // These company-wide actions must never be replayed by the shared Axios
    // refresh interceptor using a different company selected while they waited.
    const token = this.token;
    if (!token) throw new Error('Sign in before changing performance settings.');
    const response = await fetch(`${API_BASE_URL.replace(/\/$/, '')}/runtime-metrics${path}`, {
      method,
      credentials: 'omit',
      headers: {
        Authorization: `Bearer ${token}`,
        'Content-Type': 'application/json',
        'X-Requested-With': 'XMLHttpRequest',
      },
      body: body ? JSON.stringify(body) : undefined,
    });
    if (!response.ok) throw new Error('Performance settings could not be changed. Refresh and try again.');
    return response;
  }

  async previewDocumentDelivery(
    entityType: import('../types/documentDelivery').DeliveryEntity,
    entityId: number,
    newAttempt = false
  ): Promise<import('../types/documentDelivery').DocumentDelivery> {
    return (
      await this.api.post('/document-deliveries/preview', {
        entity_type: entityType,
        entity_id: entityId,
        new_attempt: newAttempt,
      })
    ).data;
  }

  async listDocumentDeliveries(
    entityType: import('../types/documentDelivery').DeliveryEntity,
    entityId: number
  ): Promise<import('../types/documentDelivery').DocumentDelivery[]> {
    return (await this.api.get('/document-deliveries', { params: { entity_type: entityType, entity_id: entityId } }))
      .data;
  }

  async sendDocumentDelivery(
    id: number,
    data: import('../types/documentDelivery').DocumentDeliverySend
  ): Promise<import('../types/documentDelivery').DocumentDelivery> {
    return (await this.api.post(`/document-deliveries/${id}/send`, data)).data;
  }

  async getDocumentDeliveryAttachment(id: number): Promise<Blob> {
    return (await this.api.get(`/document-deliveries/${id}/attachment`, { responseType: 'blob' })).data;
  }

  async reconcileDocumentDelivery(
    id: number,
    data: { expected_version: number; outcome: 'accepted' | 'failed'; verification_note: string }
  ): Promise<import('../types/documentDelivery').DocumentDelivery> {
    return (await this.api.post(`/document-deliveries/${id}/reconcile`, data)).data;
  }
  async getWorkingCalendar(workCenterId: number): Promise<import('../types/workingCalendar').WorkingCalendar> {
    return (await this.api.get(`/scheduling/work-centers/${workCenterId}/calendar`)).data;
  }

  async updateWorkingCalendar(
    workCenterId: number,
    data: import('../types/workingCalendar').WorkingCalendarUpdate
  ): Promise<import('../types/workingCalendar').WorkingCalendar> {
    return (await this.api.put(`/scheduling/work-centers/${workCenterId}/calendar`, data)).data;
  }

  /**
   * The production calendar: day start, shift patterns and today's shifts as UTC instants.
   * A body of any other shape rejects (`parseProductionCalendar`), so every caller's
   * existing failure path handles it instead of a render throwing on a missing field.
   */
  async getProductionCalendar(): Promise<import('../types/productionCalendar').ProductionCalendar> {
    return parseProductionCalendar((await this.api.get('/production-calendar')).data);
  }

  /** Replace the WHOLE production calendar (Admin). A stale `expected_version` is 409. */
  async updateProductionCalendar(
    data: import('../types/productionCalendar').ProductionCalendarUpdate
  ): Promise<import('../types/productionCalendar').ProductionCalendar> {
    return (await this.api.put('/production-calendar', data)).data;
  }

  /** Which production day and shift an instant (default now) belongs to at a work center. */
  async resolveProductionMoment(params?: {
    at?: string;
    work_center_id?: number;
  }): Promise<import('../types/productionCalendar').ProductionMoment> {
    return (await this.api.get('/production-calendar/resolve', { params })).data;
  }

  /**
   * Set work centers' weekly working hours from their shifts. `dry_run: true` writes
   * nothing; a commit (`dry_run: false`) must pass the dry run's calendar version.
   */
  async syncWorkingCalendarsFromShifts(params: {
    dry_run: boolean;
    expected_version?: number;
  }): Promise<import('../types/productionCalendar').WorkingCalendarSyncResult> {
    return (await this.api.post('/production-calendar/working-calendars/sync', null, { params })).data;
  }

  async previewSchedulingImpact(
    data: import('../types/schedulingImpact').SchedulingImpactRequest
  ): Promise<import('../types/schedulingImpact').SchedulingImpactResponse> {
    return (await this.api.post('/scheduling/impact-preview', data)).data;
  }

  async applySchedulingImpact(
    planToken: string
  ): Promise<import('../types/schedulingImpact').SchedulingImpactApplyResponse> {
    return (await this.api.post('/scheduling/impact-apply', { plan_token: planToken })).data;
  }
  async getOperationalInbox(): Promise<import('../types/operationsInbox').OperationalInboxResponse> {
    return (await this.api.get('/operations-inbox/')).data;
  }

  async updateOperationalInbox(
    source: import('../types/operationsInbox').OperationalSource,
    id: number,
    data: import('../types/operationsInbox').OperationalInboxUpdate
  ): Promise<import('../types/operationsInbox').OperationalInboxItem> {
    return (await this.api.patch(`/operations-inbox/${source}/${id}`, data)).data;
  }
  async listWorkspaceRecords<T = Record<string, unknown>>(
    namespace: string,
    kind: 'view' | 'draft' = 'view'
  ): Promise<import('../types/workspace').WorkspaceRecord<T>[]> {
    const response = await this.api.get(`/user-workspaces/${encodeURIComponent(namespace)}`, { params: { kind } });
    return response.data;
  }

  async saveWorkspaceRecord<T>(
    namespace: string,
    key: string,
    value: import('../types/workspace').WorkspaceWrite<T>
  ): Promise<import('../types/workspace').WorkspaceRecord<T>> {
    const response = await this.api.put(
      `/user-workspaces/${encodeURIComponent(namespace)}/${encodeURIComponent(key)}`,
      value
    );
    return response.data;
  }

  async deleteWorkspaceRecord(namespace: string, key: string, kind: 'view' | 'draft', version: number): Promise<void> {
    await this.api.delete(`/user-workspaces/${encodeURIComponent(namespace)}/${encodeURIComponent(key)}`, {
      params: { kind, version },
    });
  }

  async listTeamWorkspaceRecords<T>(
    namespace: string
  ): Promise<{ items: import('../types/workspace').WorkspaceRecord<T>[]; can_manage: boolean }> {
    return (await this.api.get(`/user-workspaces/team/${encodeURIComponent(namespace)}`)).data;
  }
  async saveTeamWorkspaceRecord<T>(
    namespace: string,
    key: string,
    value: import('../types/workspace').WorkspaceWrite<T>
  ): Promise<import('../types/workspace').WorkspaceRecord<T>> {
    return (
      await this.api.put(`/user-workspaces/team/${encodeURIComponent(namespace)}/${encodeURIComponent(key)}`, value)
    ).data;
  }
  async deleteTeamWorkspaceRecord(namespace: string, key: string, version: number): Promise<void> {
    await this.api.delete(`/user-workspaces/team/${encodeURIComponent(namespace)}/${encodeURIComponent(key)}`, {
      params: { version },
    });
  }

  async reviewMRPPurchaseBatch(
    actionIds: number[]
  ): Promise<{ lines: import('../types/mrpBatch').MRPPurchaseReviewLine[]; max_lines: number }> {
    const params = new URLSearchParams();
    actionIds.forEach(id => params.append('action_ids', String(id)));
    return (await this.api.get('/mrp/purchase-batch/review', { params })).data;
  }

  async createMRPPurchaseBatch(
    payload: import('../types/mrpBatch').MRPPurchaseBatchPayload
  ): Promise<import('../types/mrpBatch').MRPPurchaseBatchResult> {
    return (await this.api.post('/mrp/purchase-batch/drafts', payload)).data;
  }

  async getMRPSupplyReview(actionId: number) {
    return (await this.api.get(`/mrp/actions/${actionId}/supply-review`)).data;
  }

  async createMRPSupplyDraft(actionId: number, payload: unknown) {
    return (await this.api.post(`/mrp/actions/${actionId}/supply-draft`, payload)).data;
  }
  private api: AxiosInstance;
  private token: string | null = null;
  private refreshToken: string | null = null;
  private isRefreshing = false;
  private refreshSubscribers: RefreshSubscriber[] = [];
  private refreshPromise: Promise<void> | null = null;
  private tokenExpiresAt: number | null = null;
  private refreshBackoffUntil = 0;
  private lastRefreshBackoffError: unknown = null;

  constructor() {
    this.api = axios.create({
      baseURL: API_BASE_URL,
      headers: {
        'Content-Type': 'application/json',
        // CSRF defense: Custom header that cannot be set by cross-origin requests
        'X-Requested-With': 'XMLHttpRequest',
      },
    });

    // Load tokens from sessionStorage (more secure than localStorage — scoped per tab)
    this.token = sessionStorage.getItem('token');
    this.refreshToken = sessionStorage.getItem('refreshToken');
    const expiresAt = sessionStorage.getItem('tokenExpiresAt');
    this.tokenExpiresAt = expiresAt ? parseInt(expiresAt, 10) : null;

    if (this.token) {
      this.api.defaults.headers.common['Authorization'] = `Bearer ${this.token}`;
    }

    // Request interceptor - check token expiration before requests
    this.api.interceptors.request.use(
      async config => {
        // Skip token refresh for auth endpoints
        if (config.url?.includes('/auth/login') || config.url?.includes('/auth/refresh')) {
          return config;
        }

        // Check if token is about to expire (within 60 seconds)
        if (this.tokenExpiresAt && Date.now() >= this.tokenExpiresAt - 60000) {
          if (this.refreshToken) {
            try {
              await this.ensureFreshAccessToken();
              config.headers['Authorization'] = `Bearer ${this.token}`;
            } catch (refreshError) {
              // The server ended the session (floor_pin_reauth_required): end it here
              // and don't send a request it would refuse the same way.
              if (isFloorPinReauthRequired(refreshError)) {
                this.endSessionForPinReauth(refreshError);
                throw refreshError;
              }
              // Refresh failed, will get 401 and redirect to login
            }
          }
        }
        return config;
      },
      error => Promise.reject(error)
    );

    // Response interceptor for error handling and token refresh
    this.api.interceptors.response.use(
      response => response,
      async (error: AxiosError) => {
        // Collapse FastAPI 422 `detail` arrays into a readable string up front, so
        // every consumer that displays `error.response.data.detail` gets a string —
        // rendering the raw array as a React child (esp. in a toast, which mounts
        // above the router's error boundary) unmounts the whole SPA. No-op for the
        // string / structured-object detail shapes. See utils/apiErrors.ts.
        normalizeAxiosErrorDetail(error);

        const originalRequest = error.config as AxiosRequestConfig & { _retry?: boolean };

        // The login/refresh endpoints authenticate the request themselves, so a
        // 401 from them means "bad credentials" / "expired refresh" — not an
        // expired session. Let the caller surface that error instead of forcing a
        // logout + hard redirect (which would swallow the login form's message).
        // /auth/employee-login is one of them too: its 401 is a bad badge or the
        // floor-PIN challenge (`floor_pin_required`), which the badge sign-on helper
        // (services/badgeSignOn.ts) answers — never a reason to refresh or sign out.
        const isAuthEndpoint =
          !!originalRequest?.url &&
          (originalRequest.url.includes('/auth/login') ||
            originalRequest.url.includes('/auth/employee-login') ||
            originalRequest.url.includes('/auth/refresh'));

        // `floor_pin_reauth_required` (on ANY request): the session's sign-on no longer
        // meets the floor-PIN rule — a badge + PIN session whose PIN was reset, cleared
        // or promoted away, or a badge-only one once a PIN is required. Refresh answers
        // the same code, so never try one: end the session now, on the same path a
        // refused refresh takes, and say why on the sign-in screen.
        if (!isAuthEndpoint && isFloorPinReauthRequired(error)) {
          this.endSessionForPinReauth(error);
          return Promise.reject(error);
        }

        // If 401 and we haven't already retried and have a refresh token
        if (error.response?.status === 401 && !originalRequest._retry && this.refreshToken && !isAuthEndpoint) {
          if (this.isRefreshing) {
            // Wait for the ongoing refresh to complete
            return new Promise((resolve, reject) => {
              this.refreshSubscribers.push({
                resolve: (token: string) => {
                  originalRequest.headers = originalRequest.headers || {};
                  originalRequest.headers['Authorization'] = `Bearer ${token}`;
                  resolve(this.api(originalRequest));
                },
                reject,
              });
            });
          }

          originalRequest._retry = true;

          try {
            await this.refreshAccessToken();
            originalRequest.headers = originalRequest.headers || {};
            originalRequest.headers['Authorization'] = `Bearer ${this.token}`;
            return this.api(originalRequest);
          } catch (refreshError) {
            // A temporary account lock or a refresh 429 can recover. Keep the
            // tokens and reject this request. Any other refresh failure still
            // ends the session, with the reason when the server ended it over
            // the floor-PIN rule.
            if (isFloorPinReauthRequired(refreshError)) {
              this.endSessionForPinReauth(refreshError);
            } else if (!isRetryableRefreshRefusal(refreshError)) {
              this.logout();
              this.redirectToLoginUnlessKiosk();
            }
            return Promise.reject(refreshError);
          }
        }

        if (error.response?.status === 401 && !isAuthEndpoint) {
          this.logout();
          this.redirectToLoginUnlessKiosk();
        }

        // An admin reset sets must_change_password on the live row. The open
        // password session still holds the old flag until the next 403. Badge
        // sessions skip the gate, so they are not sent to /change-password.
        if (
          error.response?.status === 403 &&
          error.response.data &&
          typeof error.response.data === 'object' &&
          (error.response.data as { detail?: unknown }).detail === MUST_CHANGE_PASSWORD_DETAIL &&
          !isBadgeSignIn() &&
          !window.location.pathname.startsWith('/kiosk') &&
          window.location.pathname !== '/change-password'
        ) {
          try {
            const stored = sessionStorage.getItem('user');
            if (stored) {
              const parsed = JSON.parse(stored);
              if (parsed && typeof parsed === 'object') {
                sessionStorage.setItem('user', JSON.stringify({ ...parsed, must_change_password: true }));
              }
            }
          } catch {
            // The navigation below reloads /users/me, which is allowed through the gate.
          }
          window.location.href = '/change-password';
        }
        return Promise.reject(error);
      }
    );
  }

  /**
   * Hard-redirect to the login page after a dead session — EXCEPT on the
   * /kiosk surface. The kiosk is an unattended shop terminal: navigating it to
   * /login would strand the station on the office login form. There we only
   * clear the session (logout() above already dispatched
   * `werco:auth-token-changed`, which AuthContext listens for to flip
   * `isAuthenticated`, so OperatorKiosk falls back to its badge screen without
   * a reload) and let the caller's promise reject.
   */
  private redirectToLoginUnlessKiosk(reasonQuery = ''): void {
    if (window.location.pathname.startsWith('/kiosk')) return;
    // A protected request can finish after logout has already opened login.
    // Preserve its reason/return destination instead of redirecting login to itself.
    if (/^\/login\/?$/i.test(window.location.pathname)) return;
    const returnTo = window.location.pathname + window.location.search + window.location.hash;
    window.location.href = `/login?${reasonQuery}returnTo=${encodeURIComponent(returnTo)}`;
  }

  /**
   * End a session the server refused with `floor_pin_reauth_required`: the refused-
   * refresh path (logout + redirect, the kiosk staying put on its badge screen) plus
   * the reason. The message waits in sessionStorage for the sign-in screen (Login, or
   * the kiosk badge screen); the Login redirect opens Employee ID, since only badge
   * sessions are ever ended this way.
   */
  private endSessionForPinReauth(error: unknown): void {
    setSignInNotice(floorPinReauthMessage(error));
    this.logout();
    this.redirectToLoginUnlessKiosk(`reason=${PIN_REAUTH_REASON}&mode=employee&`);
  }

  /**
   * End the session when `/auth/refresh` refused it. Returns true when the
   * session was ended. A temporary account lock is a 403, and the current
   * access token is still accepted, so that refusal returns false and a
   * WebSocket reconnect can retry. A refresh 429, network errors, and 5xx do
   * the same. An invalid refresh token (401) and `floor_pin_reauth_required`
   * end it.
   */
  endSessionIfRefreshRejected(error: unknown): boolean {
    if (isFloorPinReauthRequired(error)) {
      this.endSessionForPinReauth(error);
      return true;
    }
    const status = axios.isAxiosError(error) ? error.response?.status : undefined;
    if (status === 401) {
      this.logout();
      this.redirectToLoginUnlessKiosk();
      return true;
    }
    return false;
  }

  /**
   * Return a live access token, refreshing first when the stored one is missing
   * or within 60 seconds of expiry. HTTP interceptors, Hank streams, and
   * WebSocket reconnect all share this door so a socket never retries a stale
   * JWT into a handshake 403.
   */
  async ensureFreshAccessToken(): Promise<string | null> {
    const expiresSoon = this.tokenExpiresAt != null && Date.now() >= this.tokenExpiresAt - 60000;
    if (this.token && !expiresSoon) {
      return this.token;
    }
    if (!this.refreshToken) {
      return this.token;
    }
    await this.refreshAccessToken();
    return this.token;
  }

  private refreshBackoffActive(): boolean {
    return Date.now() < this.refreshBackoffUntil && this.lastRefreshBackoffError != null;
  }

  private rememberRefreshBackoff(error: unknown): void {
    if (!isRetryableRefreshRefusal(error)) {
      return;
    }
    this.lastRefreshBackoffError = error;
    this.refreshBackoffUntil = Date.now() + REFRESH_RETRY_BACKOFF_MS;
  }

  private clearRefreshBackoff(): void {
    this.refreshBackoffUntil = 0;
    this.lastRefreshBackoffError = null;
  }

  private async refreshAccessToken(): Promise<void> {
    if (!this.refreshToken) {
      throw new Error('No refresh token available');
    }
    if (this.refreshPromise) {
      return this.refreshPromise;
    }
    // A lock or 429 already refused refresh. Reuse that refusal until the
    // backoff ends so later requests do not spend the 30/min refresh budget.
    if (this.refreshBackoffActive()) {
      throw this.lastRefreshBackoffError;
    }

    this.isRefreshing = true;
    this.refreshPromise = (async () => {
      try {
        const response = await axios.post(
          `${API_BASE_URL}/auth/refresh`,
          {
            refresh_token: this.refreshToken,
          },
          {
            headers: {
              'Content-Type': 'application/json',
              'X-Requested-With': 'XMLHttpRequest',
            },
          }
        );

        const { access_token, refresh_token, expires_in } = response.data;

        this.setTokens(access_token, refresh_token, expires_in);

        // Notify all waiting requests
        this.refreshSubscribers.forEach(subscriber => subscriber.resolve(access_token));
        this.refreshSubscribers = [];
      } catch (error) {
        this.rememberRefreshBackoff(error);
        this.refreshSubscribers.forEach(subscriber => subscriber.reject(error));
        this.refreshSubscribers = [];
        throw error;
      } finally {
        this.isRefreshing = false;
        this.refreshPromise = null;
      }
    })();

    return this.refreshPromise;
  }

  /**
   * Fetch with ETag-based conditional request support.
   * Returns cached data on 304 Not Modified, reducing bandwidth.
   *
   * @param url - API endpoint path
   * @param config - Optional axios config
   * @returns Promise with response data and metadata
   */
  private async fetchWithCache(
    url: string,
    config?: AxiosRequestConfig
  ): Promise<{ data: any; fromCache: boolean; changed: boolean; stale?: boolean }> {
    const cacheKey = url + (config?.params ? JSON.stringify(config.params) : '');
    const cached = etagCache.get(cacheKey);

    // Build headers with If-None-Match if we have a cached ETag
    const headers: Record<string, string> = {};
    if (cached?.etag) {
      headers['If-None-Match'] = cached.etag;
    }

    try {
      const response = await this.api.get(url, {
        ...config,
        headers: { ...config?.headers, ...headers },
        validateStatus: status => status === 200 || status === 304,
      });

      // 304 Not Modified - return cached data
      if (response.status === 304 && cached) {
        cached.timestamp = Date.now(); // A successful validation refreshes the cache's age.
        return { data: cached.data, fromCache: true, changed: false };
      }

      // 200 OK - update cache with new ETag
      const etag = response.headers['etag'];
      if (etag) {
        etagCache.set(cacheKey, {
          etag: etag.replace(/"/g, ''),
          data: response.data,
          timestamp: Date.now(),
        });
        pruneEtagCache();
      }

      // Check if data actually changed (for UI optimization)
      const changed = !cached || JSON.stringify(cached.data) !== JSON.stringify(response.data);

      return { data: response.data, fromCache: false, changed };
    } catch (error) {
      // On error, return stale cache if available and not too old
      if (cached && Date.now() - cached.timestamp < CACHE_TTL) {
        console.warn('API error, returning stale cache:', error);
        return { data: cached.data, fromCache: true, changed: false, stale: true };
      }
      throw error;
    }
  }

  /**
   * Clear the ETag cache (useful on logout or data mutations)
   */
  clearCache() {
    etagCache.clear();
  }

  /**
   * Clear specific cache entry
   */
  invalidateCache(urlPattern: string) {
    const keysToDelete: string[] = [];
    etagCache.forEach((_, key) => {
      if (key.includes(urlPattern)) {
        keysToDelete.push(key);
      }
    });
    keysToDelete.forEach(key => etagCache.delete(key));
  }

  /** Drop cached shop-floor dashboard state after a mutation that changes it,
   *  so the next dashboard fetch revalidates instead of serving a stale 304 body. */
  private invalidateDashboardCache() {
    this.invalidateCache('/shop-floor/dashboard');
  }

  /**
   * Drop every cached body a material-tie mutation invalidates.
   *
   * The Dispatch Board renders an operation-scoped tie as a chip, so a stale
   * 304 there would show pre-tie chips immediately after a planner ties (or
   * unties) material. The work order's own reads — the Materials tab, the
   * detail page, the tie list itself — are invalidated by URL prefix; the
   * substring match deliberately over-invalidates sibling ids (`/work-orders/12`
   * also clears `/work-orders/123`), which costs one revalidation and never
   * serves a stale tie.
   */
  private invalidateMaterialTieCache(workOrderId: number) {
    this.invalidateCache('/shop-floor/dispatch-board');
    this.invalidateCache(`/work-orders/${workOrderId}`);
  }

  /**
   * Drop every cached body a PART mutation invalidates.
   *
   * `invalidateMaterialTieCache` above covers the dispatch board and
   * `/work-orders/{id}` and nothing else, so a `/parts/{id}` write falls
   * entirely outside it. That matters for `backflush_components`: the flag rides
   * on the part row, is echoed by `GET /parts/{id}` AND by the list endpoints
   * (`_part_to_response` hand-builds it), and it changes what a backflush
   * preview resolves — so a stale 304 on any of those would show a part still
   * reading "off" after it was switched on.
   *
   * The `/parts` prefix deliberately over-invalidates (`/parts/12` also clears
   * `/parts/123` and the list), which costs one revalidation and never serves a
   * stale flag.
   */
  private invalidatePartCache(partId: number) {
    this.invalidateCache('/parts');
    this.invalidateCache(`/parts/${partId}`);
  }

  setToken(token: string) {
    this.token = token;
    sessionStorage.setItem('token', token);
    this.api.defaults.headers.common['Authorization'] = `Bearer ${token}`;
    window.dispatchEvent(new Event('werco:auth-token-changed'));
  }

  setTokens(accessToken: string, refreshToken: string, expiresIn: number) {
    this.token = accessToken;
    this.refreshToken = refreshToken;
    this.tokenExpiresAt = Date.now() + expiresIn * 1000;

    sessionStorage.setItem('token', accessToken);
    sessionStorage.setItem('refreshToken', refreshToken);
    sessionStorage.setItem('tokenExpiresAt', this.tokenExpiresAt.toString());

    this.api.defaults.headers.common['Authorization'] = `Bearer ${accessToken}`;
    this.clearRefreshBackoff();
    window.dispatchEvent(new Event('werco:auth-token-changed'));
  }

  logout() {
    this.token = null;
    this.refreshToken = null;
    this.tokenExpiresAt = null;
    this.clearRefreshBackoff();

    sessionStorage.removeItem('token');
    sessionStorage.removeItem('refreshToken');
    sessionStorage.removeItem('tokenExpiresAt');

    delete this.api.defaults.headers.common['Authorization'];
    this.clearCache();
    window.dispatchEvent(new Event('werco:auth-token-changed'));
  }

  // Auth
  // `identifier` is an email OR an employee ID -- /auth/login resolves either, and the
  // OAuth2 password-flow field it travels in is already called `username`, not `email`.
  async login(identifier: string, password: string): Promise<LoginResponse> {
    const formData = new URLSearchParams();
    formData.append('username', identifier);
    formData.append('password', password);

    const response = await this.api.post<LoginResponse>('/auth/login', formData, {
      headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
    });
    return response.data;
  }

  /**
   * Badge / employee-ID sign-in. `pin` is the floor PIN, sent only when answering the
   * `floor_pin_required` challenge — a badge-only request carries no `pin` key at all.
   * Callers go through `signOnWithBadge` (services/badgeSignOn.ts), never this directly.
   */
  async loginWithEmployeeId(employeeId: string, pin?: string): Promise<LoginResponse> {
    const body = pin === undefined ? { employee_id: employeeId } : { employee_id: employeeId, pin };
    const response = await this.api.post<LoginResponse>('/auth/employee-login', body);
    return response.data;
  }

  async logoutWithEmployeeId(employeeId: string) {
    const response = await this.api.post('/auth/employee-logout', { employee_id: employeeId });
    return response.data;
  }

  async register(userData: UserCreate): Promise<User> {
    const response = await this.api.post<User>('/auth/register', userData);
    return response.data;
  }

  async registerPublic(data: {
    // Email and employee_id are each individually optional, but the caller must
    // supply at least one -- the backend mints a synthetic address for a
    // badge-only registrant. Register.tsx enforces the "at least one" rule.
    email?: string;
    first_name: string;
    last_name: string;
    employee_id?: string;
    password: string;
  }): Promise<{ message: string; is_first_user: boolean }> {
    const response = await this.api.post<{ message: string; is_first_user: boolean }>('/auth/register-public', data);
    return response.data;
  }

  async getSetupStatus(): Promise<{ has_users: boolean; is_setup_required: boolean }> {
    const response = await this.api.get<{ has_users: boolean; is_setup_required: boolean }>('/auth/setup-status');
    return response.data;
  }

  async getCurrentUser(): Promise<User> {
    const response = await this.api.get<User>('/users/me');
    return response.data;
  }

  async getTourCompletions(): Promise<{ completed: Array<{ tour_id: string; completed_at: string }> }> {
    const response = await this.api.get<{ completed: Array<{ tour_id: string; completed_at: string }> }>(
      '/users/me/tour-completions'
    );
    return response.data;
  }

  async completeTour(tourId: string): Promise<{ completed: Array<{ tour_id: string; completed_at: string }> }> {
    const response = await this.api.put<{ completed: Array<{ tour_id: string; completed_at: string }> }>(
      `/users/me/tour-completions/${encodeURIComponent(tourId)}`
    );
    return response.data;
  }

  async resetTourCompletions(): Promise<{ completed: Array<{ tour_id: string; completed_at: string }> }> {
    const response = await this.api.delete<{ completed: Array<{ tour_id: string; completed_at: string }> }>(
      '/users/me/tour-completions'
    );
    return response.data;
  }

  // Work Centers
  async getWorkCenters(activeOnly = true): Promise<WorkCenter[]> {
    // The list route defaults to 100 rows, and that default page is cached.
    // Ask for the route maximum so a picker does not stitch a cached first
    // page to a later live page. The route orders by id, so a second page
    // neither skips nor repeats a machine.
    const pageSize = 5000;
    const rows: WorkCenter[] = [];
    for (let skip = 0; ; skip += pageSize) {
      const response = await this.api.get<WorkCenter[]>('/work-centers/', {
        params: { active_only: activeOnly, skip, limit: pageSize },
      });
      const page = Array.isArray(response.data) ? response.data : [];
      rows.push(...page);
      if (page.length < pageSize) return rows;
    }
  }

  async getWorkCenterTypes(): Promise<{ types: string[] }> {
    const response = await this.api.get('/work-centers/types');
    return response.data;
  }

  async createWorkCenter(data: WorkCenterCreate): Promise<WorkCenter> {
    const response = await this.api.post<WorkCenter>('/work-centers/', data);
    return response.data;
  }

  async importWorkCentersCsv(file: File, dryRun = false): Promise<EntityImportResponse> {
    const formData = new FormData();
    formData.append('file', file);
    const response = await this.api.post('/work-centers/import-csv', formData, {
      headers: { 'Content-Type': 'multipart/form-data' },
      params: { dry_run: dryRun },
      timeout: importTimeout(dryRun),
    });
    return response.data;
  }

  async updateWorkCenter(id: number, data: WorkCenterUpdate): Promise<WorkCenter> {
    const response = await this.api.put<WorkCenter>(`/work-centers/${id}`, data);
    return response.data;
  }

  async updateWorkCenterStatus(id: number, status: string): Promise<WorkCenter> {
    const response = await this.api.post<WorkCenter>(`/work-centers/${id}/status`, null, { params: { status } });
    return response.data;
  }

  // Admin Settings - Work Center Types
  async getEmailRecipients(): Promise<EmailRecipientsSettings> {
    const response = await this.api.get('/admin/settings/email-recipients');
    return response.data;
  }

  async updateEmailRecipients(eventKey: string, userIds: number[] | null): Promise<EmailRecipientsSettings> {
    const response = await this.api.put(`/admin/settings/email-recipients/${encodeURIComponent(eventKey)}`, {
      user_ids: userIds,
    });
    return response.data;
  }

  async updateAndonAlwaysNotify(userIds: number[] | null): Promise<EmailRecipientsSettings> {
    const response = await this.api.put('/admin/settings/andon-always-notify', {
      user_ids: userIds,
    });
    return response.data;
  }

  async getAdminWorkCenterTypes(): Promise<{ types: string[]; in_use?: string[] }> {
    const response = await this.api.get('/admin/settings/work-center-types');
    return response.data;
  }

  async updateAdminWorkCenterTypes(types: string[]): Promise<{ types: string[]; in_use?: string[] }> {
    const response = await this.api.put('/admin/settings/work-center-types', { types });
    return response.data;
  }

  // Parts
  async getParts(params?: PartListParams): Promise<Part[]> {
    if (params?.limit) {
      const response = await this.api.get<Part[]>('/parts/', { params });
      return response.data;
    }

    const pageSize = 500;
    const allParts: Part[] = [];
    let skip = params?.skip ?? params?.offset ?? 0;

    while (true) {
      const response = await this.api.get<Part[]>('/parts/', {
        params: { ...params, skip, limit: pageSize },
      });
      allParts.push(...response.data);
      if (response.data.length < pageSize) break;
      skip += pageSize;
    }

    return allParts;
  }

  async getPart(id: number): Promise<Part> {
    const response = await this.api.get<Part>(`/parts/${id}`);
    return response.data;
  }

  async createPart(data: PartCreate): Promise<Part> {
    const response = await this.api.post<Part>('/parts/', data);
    return response.data;
  }

  async importPartsCsv(file: File, dryRun = false): Promise<EntityImportResponse> {
    const formData = new FormData();
    formData.append('file', file);
    const response = await this.api.post('/parts/import-csv', formData, {
      headers: { 'Content-Type': 'multipart/form-data' },
      params: { dry_run: dryRun },
      timeout: importTimeout(dryRun),
    });
    return response.data;
  }

  async getSuggestedPartNumber(
    description: string,
    partType: string
  ): Promise<{ suggested_part_number: string | null; existing: boolean }> {
    const response = await this.api.get('/parts/generate-number', {
      params: { description, part_type: partType },
    });
    return response.data;
  }

  async updatePart(id: number, data: PartUpdate): Promise<Part> {
    const response = await this.api.put<Part>(`/parts/${id}`, data);
    return response.data;
  }

  /**
   * The one door that changes a part's revision (ADMIN/MANAGER). Writes an append-only
   * history row and a required audit row; a same-value or already-used label is 409, a
   * missing reason 422. `PUT /parts/{id}` refuses a changed revision (409).
   */
  async bumpPartRevision(id: number, data: PartRevisionBumpRequest): Promise<PartRevisionBumpResult> {
    const response = await this.api.post<PartRevisionBumpResult>(`/parts/${id}/revision`, data);
    return response.data;
  }

  /**
   * What the part's NEXT revision change would send back to `needs_reconfirmation`
   * (`GET /parts/{id}/revision-carry-preview`, PR 11). Pure read; the same server query every bump
   * door runs. A plain GET, not `fetchWithETag`: the dialogs read it on open and want it fresh.
   */
  async getRevisionCarryPreview(id: number): Promise<PartRevisionCarryPreview> {
    const response = await this.api.get<PartRevisionCarryPreview>(`/parts/${id}/revision-carry-preview`);
    return response.data;
  }

  /** A part's revision history, newest first. Pure read. */
  async getPartRevisions(id: number): Promise<PartRevisionHistoryEntry[]> {
    const response = await this.api.get<PartRevisionHistoryEntry[]>(`/parts/${id}/revisions`);
    return response.data;
  }

  // ── Part change log (Unit Change Log PR 4a) ────────────────────────────────────────────────
  // Reads: anyone who can open the part. Writes: server-gated per verb (role / Engineering grant /
  // not-the-author / `expected_version` CAS → 409), and every write refuses API tokens. Callers are
  // non-optimistic: each verb returns the SERVER's entry with its events.

  /** One part's change log. `status` is a repeated query param (any of). */
  async getPartChangeLog(
    partId: number,
    params: import('../types/partChange').PartChangeListParams = {}
  ): Promise<import('../types/partChange').PartChangeListResponse> {
    const query = new URLSearchParams();
    Object.entries(params).forEach(([key, value]) => {
      if (value === undefined || value === null || value === '') return;
      if (Array.isArray(value)) value.forEach(item => query.append(key, String(item)));
      else query.append(key, String(value));
    });
    return (await this.api.get(`/parts/${partId}/change-log`, { params: query })).data;
  }

  /**
   * The signed-in person's own floor suggestions and the office's responses
   * (`GET /shop-floor/my-change-suggestions`, Unit Change Log PR 8). A plain GET on purpose, NOT
   * `fetchWithETag`: the ETag cache is keyed by URL, and this URL is the same for every operator
   * who signs in at a shared kiosk tablet, so a cached 304 could hand one person another's list.
   */
  async getMyChangeSuggestions(
    params: { limit?: number } = {}
  ): Promise<import('../types/partChange').MySuggestionsResponse> {
    const query = params.limit !== undefined ? { params: { limit: params.limit } } : undefined;
    return (await this.api.get('/shop-floor/my-change-suggestions', query)).data;
  }

  /** One entry with its events, oldest first. 404 when it is not this company's. */
  async getPartChangeEntry(entryId: number): Promise<import('../types/partChange').PartChangeEntryDetail> {
    return (await this.api.get(`/part-change-log/${entryId}`)).data;
  }

  async createPartChangeEntry(
    payload: import('../types/partChange').PartChangeCreatePayload
  ): Promise<import('../types/partChange').PartChangeEntryDetail> {
    return (await this.api.post('/part-change-log', payload)).data;
  }

  /**
   * Record an engineering change from one line of the unit's BOM (`POST /parts/{id}/change-log`),
   * optionally bumping the line's COMPONENT revision in the same transaction. Engineering only
   * (role or grant), never an API token; non-optimistic like every change-log write.
   */
  async recordPartChangeFromBom(
    partId: number,
    payload: import('../types/partChange').PartChangeFromBomPayload
  ): Promise<import('../types/partChange').PartBomChangeRecordResponse> {
    return (await this.api.post(`/parts/${partId}/change-log`, payload)).data;
  }

  /**
   * Raise a floor suggestion from the kiosk against a running operation
   * (`POST /shop-floor/operations/{id}/change-suggestions`, Unit Change Log PR 5a). The server
   * derives every link (part / component / WO / unit # / nest / find #) from the operation and
   * changes nothing about production. Non-optimistic: the caller shows the server's refusal verbatim.
   */
  async suggestPartChangeFromOperation(
    operationId: number,
    payload: import('../types/partChange').FloorSuggestionPayload
  ): Promise<import('../types/partChange').PartChangeEntryDetail> {
    return (await this.api.post(`/shop-floor/operations/${operationId}/change-suggestions`, payload)).data;
  }

  /**
   * PR 5c: upload the optional evidence photo for a floor suggestion, BEFORE the suggestion itself
   * (`POST /shop-floor/operations/{id}/change-suggestions/photo`, multipart `file`). The in-fence
   * upload — kiosk tokens are 403 on /documents/upload. Send the returned `document_id` as the
   * suggestion's `photo_document_id`.
   */
  async uploadFloorSuggestionPhoto(
    operationId: number,
    file: File
  ): Promise<import('../types/partChange').FloorSuggestionPhotoResult> {
    const formData = new FormData();
    formData.append('file', file);
    const response = await this.api.post(`/shop-floor/operations/${operationId}/change-suggestions/photo`, formData, {
      headers: { 'Content-Type': 'multipart/form-data' },
    });
    return response.data;
  }

  /** Respond to / decide a floor suggestion (Admin / Manager or the Engineering grant). */
  async respondPartChangeEntry(
    entryId: number,
    payload: import('../types/partChange').PartChangeRespondPayload
  ): Promise<import('../types/partChange').PartChangeEntryDetail> {
    return (await this.api.post(`/part-change-log/${entryId}/respond`, payload)).data;
  }

  /** Production-verify an engineering change on a work order of this part (never by its author). */
  async verifyPartChangeEntry(
    entryId: number,
    payload: import('../types/partChange').PartChangeVerifyPayload
  ): Promise<import('../types/partChange').PartChangeEntryDetail> {
    return (await this.api.post(`/part-change-log/${entryId}/verify`, payload)).data;
  }

  /** Close a floor suggestion by naming the engineering change that carried it out. */
  async markPartChangeImplemented(
    entryId: number,
    payload: import('../types/partChange').PartChangeImplementedPayload
  ): Promise<import('../types/partChange').PartChangeEntryDetail> {
    return (await this.api.post(`/part-change-log/${entryId}/implemented`, payload)).data;
  }

  async withdrawPartChangeEntry(
    entryId: number,
    payload: import('../types/partChange').PartChangeWithdrawPayload
  ): Promise<import('../types/partChange').PartChangeEntryDetail> {
    return (await this.api.post(`/part-change-log/${entryId}/withdraw`, payload)).data;
  }

  /** PR 7b: Still needed / Obsolete on an entry carried to a new customer revision. */
  async reconfirmPartChangeEntry(
    entryId: number,
    payload: import('../types/partChange').PartChangeReconfirmPayload
  ): Promise<import('../types/partChange').PartChangeEntryDetail> {
    return (await this.api.post(`/part-change-log/${entryId}/reconfirm`, payload)).data;
  }

  async supersedePartChangeEntry(
    entryId: number,
    payload: import('../types/partChange').PartChangeSupersedePayload
  ): Promise<import('../types/partChange').PartChangeEntryDetail> {
    return (await this.api.post(`/part-change-log/${entryId}/supersede`, payload)).data;
  }

  /**
   * PR 10b: carry an engineering change to other members of its same-as group. One outcome per
   * target (created / already carried / skipped); a refusal (wrong group, wrong unit, stale
   * version) stops the whole call and writes nothing. Non-optimistic: callers render the result.
   */
  async carryPartChangeEntry(
    entryId: number,
    payload: import('../types/partChange').PartChangeCarryPayload
  ): Promise<import('../types/partChange').PartChangeCarryResult> {
    const response = await this.api.post(`/part-change-log/${entryId}/carry`, payload);
    this.invalidateCache('/parts');
    return response.data;
  }

  /**
   * The unit's change log as an XLSX in the legacy workbook's own layout (PR 4d). Admin / Manager /
   * Quality or the Engineering grant; audited server-side before the file is built.
   */
  async exportPartChangeLog(
    partId: number,
    params: { revision?: string } = {}
  ): Promise<{ blob: Blob; filename: string }> {
    const response = await this.api.get(`/parts/${partId}/change-log/export`, {
      params: params.revision ? { revision: params.revision } : undefined,
      responseType: 'blob',
    });
    return {
      blob: response.data,
      filename: downloadFilename(response.headers?.['content-disposition'], `part-${partId}-change-log.xlsx`),
    };
  }

  /**
   * Change-log workbook import (PR 4d), Admin / Manager only. The preview writes nothing and
   * returns `source_hash` + a `plan_hash` per sheet; the commit echoes both for the sheets chosen
   * (409 when the file, the initials map or the database changed since — preview again).
   */
  async previewPartChangeLogImport(request: ChangeLogImportPreviewRequest): Promise<ChangeLogImportResponse> {
    const formData = new FormData();
    formData.append('file', request.file);
    formData.append('customer_id', String(request.customer_id));
    formData.append('initials_map', JSON.stringify(request.initials_map));
    const response = await this.api.post('/part-change-log/import/preview', formData, {
      headers: { 'Content-Type': 'multipart/form-data' },
      timeout: importTimeout(true),
    });
    return response.data;
  }

  async commitPartChangeLogImport(request: ChangeLogImportCommitRequest): Promise<ChangeLogImportResponse> {
    const formData = new FormData();
    formData.append('file', request.file);
    formData.append('customer_id', String(request.customer_id));
    formData.append('initials_map', JSON.stringify(request.initials_map));
    formData.append('sheet_names', JSON.stringify(request.sheet_names));
    formData.append('expected_source_hash', request.expected_source_hash);
    formData.append('expected_plan_hashes', JSON.stringify(request.expected_plan_hashes));
    const response = await this.api.post('/part-change-log/import/commit', formData, {
      headers: { 'Content-Type': 'multipart/form-data' },
      timeout: importTimeout(false),
    });
    return response.data;
  }

  async deletePart(id: number) {
    const response = await this.api.delete(`/parts/${id}`);
    return response.data;
  }

  // Materials & Supplies
  async getMaterials(params?: PartListParams): Promise<Part[]> {
    if (params?.limit) {
      const response = await this.api.get<Part[]>('/materials/', { params });
      return response.data;
    }

    const pageSize = 500;
    const allMaterials: Part[] = [];
    let skip = params?.skip ?? params?.offset ?? 0;

    while (true) {
      const response = await this.api.get<Part[]>('/materials/', {
        params: { ...params, skip, limit: pageSize },
      });
      allMaterials.push(...response.data);
      if (response.data.length < pageSize) break;
      skip += pageSize;
    }

    return allMaterials;
  }

  async createMaterial(data: PartCreate): Promise<Part> {
    const response = await this.api.post<Part>('/materials/', data);
    return response.data;
  }

  async matchMaterialSku(q: string): Promise<{ query: string; matches: Array<{ part_id: number; part_number: string; name: string; score: number; reason: string }> }> {
    const response = await this.api.get('/materials/sku-match', { params: { q } });
    return response.data;
  }

  async getMaterialNearDuplicates(params: { part_number: string; name?: string; exclude_id?: number }): Promise<{ part_number: string; name: string; matches: Array<{ part_id: number; part_number: string; name: string; score: number; reason: string }> }> {
    const response = await this.api.get('/materials/near-duplicates', { params });
    return response.data;
  }

  async buildMaterialSku(payload: {
    stock_form: string;
    alloy?: string;
    thickness?: string;
    width?: string;
    length?: string;
    size?: string;
    finish?: string;
  }): Promise<{
    part_number: string;
    name: string;
    part_type: string;
    unit_of_measure: string;
    description: string;
    near_duplicates: Array<{ part_id: number; part_number: string; name: string; score: number; reason: string }>;
  }> {
    const response = await this.api.post('/materials/sku-builder', payload);
    return response.data;
  }

  /**
   * What renumbering this part would do. PURE READ — writes nothing server-side.
   *
   * `newPartNumber` is optional and deliberately unvalidated client-side: the
   * endpoint takes a plain string so an operator can ask "what would happen if I
   * used this?" about a number the write would reject, and see the reason. A
   * client-side pattern check here would defeat that.
   */
  async getPartRenumberImpact(id: number, newPartNumber?: string): Promise<PartRenumberImpact> {
    const response = await this.api.get<PartRenumberImpact>(`/parts/${id}/renumber-impact`, {
      params: newPartNumber ? { new_part_number: newPartNumber } : undefined,
    });
    return response.data;
  }

  /**
   * Change a part's number in place, retiring the old one.
   *
   * `expectedPartNumber` is a compare-and-swap precondition, not decoration: a
   * Part carries no optimistic-lock version, so the old number string is the only
   * concurrency control there is. Send what the client last READ, and a 409 means
   * somebody renumbered it in the meantime.
   */
  async renumberPart(
    id: number,
    payload: { new_part_number: string; expected_part_number: string; reason: string }
  ): Promise<PartRenumberResult> {
    const response = await this.api.post<PartRenumberResult>(`/parts/${id}/renumber`, payload);
    return response.data;
  }

  /**
   * Mark a part INACTIVE without deleting it.
   *
   * The gap this closes: `PartUpdate` carries neither `is_active` nor `status`,
   * so until these two verbs existed the only writer of `parts.is_active` was
   * `delete_material` — which also sets `is_deleted`. An empty leftover SKU could
   * therefore be tombstoned or left on every picker, and nothing in between.
   *
   * SERVER-GATED, therefore NON-OPTIMISTIC: keep a loading state and render only
   * what the server returns. Two refusals it is built to produce:
   *   - **409 `part_still_has_stock`** when the part still has on-hand and
   *     `acknowledge_remaining_stock` is false. Deactivating does not move,
   *     consume or delete that stock; the acknowledgement is the operator saying
   *     they know it is staying there.
   *   - **404** on a soft-deleted part — "restore it first". That refusal is
   *     load-bearing rather than tidy: `is_active` doubles as the soft-delete
   *     MASK (`delete_material` sets `is_deleted` AND `is_active=False` AND
   *     `status="obsolete"`), so a verb that could write `is_active` on a
   *     tombstoned row would be clearing a delete mask — the 2026-08-16 `Vendor`
   *     trap, in the parts table.
   *
   * `reason` is required and lands on the audit trail.
   */
  async deactivatePart(
    partId: number,
    payload: { reason: string; acknowledge_remaining_stock?: boolean; acknowledge_where_used?: boolean }
  ): Promise<PartActivationResult> {
    const response = await this.api.post<PartActivationResult>(`/parts/${partId}/deactivate`, payload);
    this.invalidatePartActivationCache(partId);
    return response.data;
  }

  /**
   * Put an inactive part back on the pickers.
   *
   * The mirror of `deactivatePart` and subject to the same 404 on a soft-deleted
   * part, for the same reason: restoring a DELETE is `restore`'s job, not this
   * one's. `reason` is optional here — switching a part back on is the
   * permissive direction, and the audit row records who did it either way.
   *
   * `no_op: true` means the part was already active. That is a success; say so
   * plainly rather than reporting a failure for a record that is already right.
   */
  async activatePart(partId: number, payload?: { reason?: string }): Promise<PartActivationResult> {
    const response = await this.api.post<PartActivationResult>(`/parts/${partId}/activate`, payload ?? {});
    this.invalidatePartActivationCache(partId);
    return response.data;
  }

  /**
   * Drop the cached bodies an is_active/status flip invalidates.
   *
   * `invalidatePartCache` covers the `/parts` prefix and nothing else, but the
   * SAME rows are served by `/materials/` — which is where the Materials &
   * Supplies screen reads them from, and the screen these two verbs exist for.
   * Missing it would leave a just-deactivated item still reading "active" on the
   * list that deactivated it, off a 304.
   */
  private invalidatePartActivationCache(partId: number) {
    this.invalidatePartCache(partId);
    this.invalidateCache('/materials');
  }

  async updateMaterial(id: number, data: PartUpdate): Promise<Part> {
    const response = await this.api.put<Part>(`/materials/${id}`, data);
    return response.data;
  }

  async deleteMaterial(id: number) {
    const response = await this.api.delete(`/materials/${id}`);
    return response.data;
  }

  async importMaterialsCsv(file: File, dryRun = false): Promise<EntityImportResponse> {
    const formData = new FormData();
    formData.append('file', file);
    const response = await this.api.post('/materials/import-csv', formData, {
      headers: { 'Content-Type': 'multipart/form-data' },
      params: { dry_run: dryRun },
      timeout: importTimeout(dryRun),
    });
    return response.data;
  }

  // BOM (Bill of Materials)
  async getBOMs(params?: { status?: string; active_only?: boolean; part_id?: number; skip?: number; limit?: number }) {
    if (params?.limit) {
      const response = await this.api.get('/bom/', { params });
      return response.data;
    }

    const pageSize = 500;
    const allBOMs: any[] = [];
    let skip = params?.skip ?? 0;

    while (true) {
      const response = await this.api.get('/bom/', {
        params: { ...params, skip, limit: pageSize },
      });
      allBOMs.push(...response.data);
      if (response.data.length < pageSize) break;
      skip += pageSize;
    }

    return allBOMs;
  }

  async getBOM(id: number) {
    const response = await this.api.get(`/bom/${id}`);
    return response.data;
  }

  async getBOMByPart(partId: number) {
    const response = await this.api.get(`/bom/by-part/${partId}`);
    return response.data;
  }

  /**
   * Every live BOM of one part, one per revision, active or not (Unit Change Log PR 7c — the
   * revision picker). Soft-deleted BOMs never appear. `GET /bom/?part_id=` filters server-side, so
   * this is one small page, not the company's whole BOM list; the result is filtered to `partId`
   * here as well, as a belt against an older API that ignores the filter.
   */
  async getBOMsForPart(partId: number): Promise<import('../types/engineering').BOM[]> {
    const rows: import('../types/engineering').BOM[] = await this.getBOMs({ part_id: partId, active_only: false });
    return rows.filter(row => row.part_id === partId);
  }

  /**
   * Two BOM revisions side by side (PR 7c). A pure read: the server pairs the lines and returns
   * unmatched (blank / ambiguous key) lines separately; the client never re-diffs.
   */
  async compareBOMs(fromBomId: number, toBomId: number): Promise<import('../types/bomCompare').BOMCompareResult> {
    const response = await this.api.get('/bom/compare', {
      params: { from_bom_id: fromBomId, to_bom_id: toBomId },
    });
    return response.data;
  }

  /**
   * Every live BOM revision of one part (active and inactive), for the revision panel. The server
   * filters by `part_id`; the client keeps a defensive filter on the same key.
   */
  async getPartBOMs(partId: number): Promise<import('../types/engineering').BOM[]> {
    const response = await this.api.get<import('../types/engineering').BOM[]>('/bom/', {
      params: { part_id: partId, active_only: false },
    });
    return (response.data ?? []).filter(row => row.part_id === partId);
  }

  /**
   * New customer revision (PR 7b): bump through the revision door + copy the active BOM into a
   * DRAFT, inactive BOM at the new label + carry open all-units changes to re-confirmation, in one
   * server transaction. Admin / Manager / Supervisor by role; API tokens 403. Non-optimistic.
   */
  async createCustomerRevision(
    partId: number,
    data: import('../types/engineering').CustomerRevisionRequest
  ): Promise<import('../types/engineering').CustomerRevisionResult> {
    const response = await this.api.post<import('../types/engineering').CustomerRevisionResult>(
      `/parts/${partId}/customer-revision`,
      data
    );
    return response.data;
  }

  /**
   * Copy a part's ACTIVE BOM to its current recorded revision (PR 9): a DRAFT, inactive BOM at
   * `parts.revision`, nothing else. Admin / Manager / Supervisor by role; API tokens 403. The server
   * refuses (409) a stale `expected_revision`, a changed active BOM, an invalid label, and a label
   * that already has a BOM (a deleted one counts). Non-optimistic.
   */
  async copyBomToCurrentRevision(
    partId: number,
    data: import('../types/engineering').BOMRevisionCopyRequest
  ): Promise<import('../types/engineering').BOMRevisionCopyResult> {
    const response = await this.api.post<import('../types/engineering').BOMRevisionCopyResult>(
      `/parts/${partId}/bom-revision-copy`,
      data
    );
    return response.data;
  }

  /**
   * One BOM revision as a spreadsheet (PR 7c; ADMIN / MANAGER — the `/exports/*` roles). The
   * export is audited server-side and written through export_safety.
   */
  async exportBOM(bomId: number, format: 'xlsx' | 'csv' = 'xlsx'): Promise<{ blob: Blob; filename: string }> {
    const response = await this.api.get('/exports/bom/export', {
      params: { bom_id: bomId, format },
      responseType: 'blob',
    });
    return {
      blob: response.data,
      filename: downloadFilename(response.headers?.['content-disposition'], `bom-${bomId}.${format}`),
    };
  }

  /**
   * Make a RELEASED BOM revision the part's active BOM (PR 7b). Admin / Manager by role; 409 on a
   * draft, on a blocking backflush diagnostic, or when a concurrent activate won. The previously
   * active BOM stays released and goes inactive. Work orders keep the BOM they were built from.
   */
  async activateBOM(bomId: number): Promise<import('../types/engineering').BOMActivateResult> {
    const response = await this.api.post<import('../types/engineering').BOMActivateResult>(`/bom/${bomId}/activate`);
    return response.data;
  }

  async createBOM(data: any) {
    const response = await this.api.post('/bom/', data);
    return response.data;
  }

  async updateBOM(id: number, data: any) {
    const response = await this.api.put(`/bom/${id}`, data);
    return response.data;
  }

  async releaseBOM(id: number) {
    const response = await this.api.post(`/bom/${id}/release`);
    return response.data;
  }

  async unreleaseBOM(id: number) {
    const response = await this.api.post(`/bom/${id}/unrelease`);
    return response.data;
  }

  async deleteBOM(id: number) {
    const response = await this.api.delete(`/bom/${id}`);
    return response.data;
  }

  async bulkTagBOMItems(bomId: number, payload: { item_ids: number[]; tags: string; mode: 'add' | 'replace' | 'remove' }) {
    const response = await this.api.post(`/bom/${bomId}/items/bulk-tag`, payload);
    return response.data;
  }

  async addBOMItem(bomId: number, data: any) {
    const response = await this.api.post(`/bom/${bomId}/items`, data);
    return response.data;
  }

  async updateBOMItem(itemId: number, data: any) {
    const response = await this.api.put(`/bom/items/${itemId}`, data);
    return response.data;
  }

  async deleteBOMItem(itemId: number) {
    const response = await this.api.delete(`/bom/items/${itemId}`);
    return response.data;
  }

  async importBOMDocument(formData: FormData) {
    const response = await this.api.post('/bom/import', formData, {
      headers: { 'Content-Type': 'multipart/form-data' },
    });
    return response.data;
  }

  async previewBOMImport(formData: FormData): Promise<ImportPreview> {
    const response = await this.api.post<ImportPreview>('/bom/import/preview', formData, {
      headers: { 'Content-Type': 'multipart/form-data' },
    });
    return response.data;
  }

  async commitBOMImport(data: ImportCommitRequest): Promise<ImportCommitResponse> {
    const response = await this.api.post<ImportCommitResponse>('/bom/import/commit', data);
    return response.data;
  }

  // Routing import wizard — multipart upload, dry-run preview then commit.
  // Both endpoints take the same `file` form field (CSV or XLSX) and return the
  // identical RoutingImportResponse shape; commit writes routing-by-routing.
  async previewRoutingImport(formData: FormData): Promise<RoutingImportResponse> {
    const response = await this.api.post<RoutingImportResponse>('/routing/import/preview', formData, {
      headers: { 'Content-Type': 'multipart/form-data' },
      timeout: importTimeout(true),
    });
    return response.data;
  }

  async commitRoutingImport(formData: FormData): Promise<RoutingImportResponse> {
    const response = await this.api.post<RoutingImportResponse>('/routing/import/commit', formData, {
      headers: { 'Content-Type': 'multipart/form-data' },
      timeout: importTimeout(false),
    });
    return response.data;
  }

  async explodeBOM(id: number, maxLevels = 10): Promise<BOMExploded> {
    const response = await this.api.get(`/bom/${id}/explode`, { params: { max_levels: maxLevels } });
    return response.data;
  }

  async flattenBOM(id: number, maxLevels = 10) {
    const response = await this.api.get(`/bom/${id}/flatten`, { params: { max_levels: maxLevels } });
    return response.data;
  }

  /**
   * Single-level where-used for ANY part (leaf and purchased parts included): every BOM line in
   * the active company that names this part as its component, on a live BOM of a live parent.
   * 404 for another tenant's or a deleted part. Replaces the unused BOM-keyed `whereUsed(bomId)`,
   * which 404s for exactly the parts that need it.
   */
  async getPartWhereUsed(partId: number): Promise<PartWhereUsedResponse> {
    const response = await this.api.get<PartWhereUsedResponse>(`/parts/${partId}/where-used`);
    return response.data;
  }

  // Work Orders
  //
  // `deleted_only: true` inverts the endpoint's soft-delete filter and returns ONLY the
  // company's soft-deleted work orders (each carrying is_deleted / deleted_at /
  // deleted_by_name), which is the ONLY way to see one — every other read hard-filters
  // them out, so nothing can be restored without it. The server also drops its default
  // complete/closed/cancelled exclusion on that view, so a finished-then-deleted job is
  // still listed. Leave the key OFF for the normal list: axios omits `undefined` params,
  // so a call that does not pass it sends the byte-identical query string it always has.
  async getWorkOrders(params?: {
    status?: string;
    search?: string;
    limit?: number;
    skip?: number;
    deleted_only?: boolean;
    /** Only this part's work orders (404 when the part is not this company's). */
    part_id?: number;
    /** Keep COMPLETE / CLOSED / CANCELLED in the list when no `status` is given. */
    all_statuses?: boolean;
    /** Only parents POST /work-orders/{id}/link-parent would accept for this laser job. */
    eligible_laser_parent_for?: number;
  }) {
    if (params?.limit) {
      const response = await this.api.get('/work-orders/', {
        params: { ...params, _ts: Date.now() },
      });
      return response.data;
    }

    const pageSize = 500;
    const allWorkOrders: any[] = [];
    let skip = params?.skip ?? 0;

    while (true) {
      const response = await this.api.get('/work-orders/', {
        params: { ...params, skip, limit: pageSize, _ts: Date.now() },
      });
      allWorkOrders.push(...response.data);
      if (response.data.length < pageSize) break;
      skip += pageSize;
    }

    return allWorkOrders;
  }

  async browseWorkOrders(
    params: import('../types/workOrderBrowse').WorkOrderBrowseParams = {}
  ): Promise<import('../types/workOrderBrowse').WorkOrderBrowseResponse> {
    return (await this.api.get('/work-orders/browse', { params })).data;
  }

  async getFlowCockpit(
    params: import('../types/flowCockpit').FlowCockpitParams = {},
    signal?: AbortSignal
  ): Promise<import('../types/flowCockpit').FlowCockpitResponse> {
    return (await this.api.get('/work-orders/flow-cockpit', { params, signal })).data;
  }

  async bulkCancelWorkOrders(
    ids: number[]
  ): Promise<import('../types/flowCockpit').WorkOrderBulkTriageResponse> {
    const response = await this.api.post('/work-orders/bulk-cancel', { work_order_ids: ids });
    this.invalidateDashboardCache();
    return response.data;
  }

  async bulkArchiveWorkOrders(
    ids: number[]
  ): Promise<import('../types/flowCockpit').WorkOrderBulkTriageResponse> {
    const response = await this.api.post('/work-orders/bulk-archive', { work_order_ids: ids });
    this.invalidateDashboardCache();
    return response.data;
  }

  /** Read-only Due Dates page (calendar / timeline / due board). Never writes. */
  async getWorkOrderDueDates(
    params: import('../types/workOrderDueDates').WorkOrderDueDateParams,
    signal?: AbortSignal
  ): Promise<import('../types/workOrderDueDates').WorkOrderDueDatesResponse> {
    return (await this.api.get('/work-orders/due-dates', { params, signal })).data;
  }

  async getCustomerPurchaseOrders(
    params: import('../types/customerPurchaseOrders').CustomerPOListParams = {},
    signal?: AbortSignal
  ): Promise<import('../types/customerPurchaseOrders').CustomerPOListResponse> {
    return (await this.api.get('/work-orders/customer-pos', { params, signal })).data;
  }

  async getCustomerPODashboard(
    params: import('../types/customerPurchaseOrders').CustomerPODashboardParams,
    signal?: AbortSignal
  ): Promise<import('../types/customerPurchaseOrders').CustomerPODashboardResponse> {
    return (await this.api.get('/work-orders/customer-po-dashboard', { params, signal })).data;
  }

  async getCustomerPOSuggestions(
    params: import('../types/customerPurchaseOrders').CustomerPOSuggestionParams,
    signal?: AbortSignal
  ): Promise<import('../types/customerPurchaseOrders').CustomerPOSuggestionsResponse> {
    return (await this.api.get('/work-orders/customer-po-suggestions', { params, signal })).data;
  }

  async getCustomerIdentityNearMatches(
    params: { customer_name?: string; customer_po?: string },
    signal?: AbortSignal
  ): Promise<{ customer_matches: string[]; po_matches: { customer_name: string | null; customer_po: string }[] }> {
    return (await this.api.get('/work-orders/customer-identity-near-matches', { params, signal })).data;
  }

  async getWorkOrder(id: number, signal?: AbortSignal) {
    const response = await this.api.get(`/work-orders/${id}`, {
      params: { _ts: Date.now() },
      ...(signal ? { signal } : {}),
    });
    return response.data;
  }

  async createWorkOrder(data: any) {
    const response = await this.api.post('/work-orders/', data);
    return response.data;
  }

  /** Draft production unit work orders a batch release can attach. */
  async listBatchReleaseEligibleUnits(params: { part_id: number; search?: string }) {
    const response = await this.api.get('/work-orders/batch-release/eligible-units', { params });
    return response.data;
  }

  /** Dry-run of a batch release. Writes nothing. */
  async previewBatchRelease(data: {
    part_id: number;
    batch_quantity: number;
    unit_numbers?: string[];
    unit_work_order_ids?: number[];
    customer_po?: string | null;
    due_date?: string | null;
    customer_name?: string | null;
    group_work_centers?: Record<string, number>;
  }) {
    const response = await this.api.post('/work-orders/batch-release/preview', data);
    return response.data;
  }

  /** Create the draft work orders a batch release plans. */
  async createBatchRelease(data: {
    part_id: number;
    batch_quantity: number;
    unit_numbers?: string[];
    unit_work_order_ids?: number[];
    customer_po?: string | null;
    due_date?: string | null;
    customer_name?: string | null;
    group_work_centers?: Record<string, number>;
  }) {
    const response = await this.api.post('/work-orders/batch-release', data);
    return response.data;
  }

  async updateWorkOrder(id: number, data: any) {
    const response = await this.api.put(`/work-orders/${id}`, data);
    return response.data;
  }

  /**
   * Copy a work order's PLAN onto a new DRAFT work order.
   *
   * Copied: operations (with their setup/run instructions), any laser nests
   * attached to them, and any sheet-part ties. NOT copied: the production
   * record — quantities complete/scrapped, actual hours, lot/serial.
   *
   * `due_date` is deliberately a caller decision, not an inheritance: passing
   * the source's old date would land the new work order overdue the moment it
   * exists, on the dispatch board and in OTD. Send `null` to leave it unset.
   * The server is the gate (admin/manager/supervisor), so callers must stay
   * non-optimistic and render only what comes back.
   */
  async duplicateWorkOrder(
    id: number,
    data: { quantity_ordered: number; due_date?: string | null }
  ): Promise<WorkOrderDuplicateResult> {
    const response = await this.api.post<WorkOrderDuplicateResult>(`/work-orders/${id}/duplicate`, {
      quantity_ordered: data.quantity_ordered,
      due_date: data.due_date ?? null,
    });
    // The response is an ENVELOPE, not a bare work order. Typing the post call
    // is what keeps that true: `response.data` is `any`, so an unwrapped return
    // here type-checks clean and only fails in front of a planner — as "undefined
    // created as a draft" and a navigation to /work-orders/undefined.
    return response.data;
  }

  // ---------------------------------------------------------------------------
  // Work Order Templates — /api/v1/work-order-templates
  //
  // A template is a NAME plus its own captured copy of a work order's plan (owner
  // decision 2026-11-30): editing the job it was saved from does not change it;
  // only `refreshWorkOrderTemplate` re-captures it. Use builds new DRAFT work
  // orders from that stored plan. Every verb here is role-gated
  // (admin/manager/supervisor), so callers stay non-optimistic and render only
  // what comes back.
  //
  // Each call is typed at the axios boundary (`get<T>` / `post<T>`), because
  // `response.data` is `any`: an unwrapped or mis-shaped return type-checks clean
  // and fails only in front of a planner — which is exactly how the duplicate
  // envelope once shipped as "undefined created as a draft".
  // ---------------------------------------------------------------------------

  /**
   * The catalog. `search` is a case-insensitive substring match on name AND notes.
   *
   * Returns the ENVELOPE (`{ templates, total }`), not a bare array: the list is
   * unpaged and small, and keeping the wrapper means a server shape change fails
   * loudly here instead of rendering an empty catalog.
   */
  async listWorkOrderTemplates(params?: { search?: string }): Promise<WorkOrderTemplateListResult> {
    const search = params?.search?.trim();
    const response = await this.api.get<WorkOrderTemplateListResult>('/work-order-templates', {
      params: search ? { search } : undefined,
    });
    return response.data;
  }

  /** One template plus the summary of its STORED plan. 404 when it is not live in this company. */
  async getWorkOrderTemplate(id: number): Promise<WorkOrderTemplate> {
    const response = await this.api.get<WorkOrderTemplate>(`/work-order-templates/${id}`);
    return response.data;
  }

  /**
   * Save a work order's plan under a name: the plan is captured now and stored on
   * the template. **The source work order is not modified.**
   *
   * 404 when the source is not live in the active company; 409 when another live
   * template already holds the name (compared case-insensitively).
   */
  async createWorkOrderTemplate(data: WorkOrderTemplateCreatePayload): Promise<WorkOrderTemplate> {
    const response = await this.api.post<WorkOrderTemplate>('/work-order-templates', data);
    return response.data;
  }

  /**
   * Edit the label, not the plan.
   *
   * `null` is MEANINGFUL for `notes` / `default_quantity` — it clears them — while
   * an omitted key leaves the stored value alone, so the payload is forwarded
   * as-is rather than being normalized here.
   */
  async updateWorkOrderTemplate(id: number, data: WorkOrderTemplateUpdatePayload): Promise<WorkOrderTemplate> {
    const response = await this.api.put<WorkOrderTemplate>(`/work-order-templates/${id}`, data);
    return response.data;
  }

  /**
   * Re-capture the template's stored plan from a live work order — the ONLY verb
   * that changes what a template produces. The work order is not modified.
   *
   * Keys are forwarded only when set: the body is `extra="forbid"`, an omitted
   * `work_order_id` means "the current source", and `expected_plan_captured_at`
   * is the compare-and-swap guard (409 when someone refreshed it since). 404 for a
   * deleted or foreign work order; 503 when the required audit row cannot be saved.
   */
  async refreshWorkOrderTemplate(id: number, data: WorkOrderTemplateRefreshPayload = {}): Promise<WorkOrderTemplate> {
    const body: WorkOrderTemplateRefreshPayload = {};
    if (data.work_order_id !== undefined) body.work_order_id = data.work_order_id;
    if (data.reason !== undefined && data.reason.trim() !== '') body.reason = data.reason.trim();
    if (data.expected_plan_captured_at) body.expected_plan_captured_at = data.expected_plan_captured_at;
    const response = await this.api.post<WorkOrderTemplate>(`/work-order-templates/${id}/refresh`, body);
    return response.data;
  }

  /** Soft delete. Frees the name immediately; a second delete answers 404. */
  async deleteWorkOrderTemplate(id: number): Promise<{ message: string; id: number }> {
    const response = await this.api.delete<{ message: string; id: number }>(`/work-order-templates/${id}`);
    return response.data;
  }

  /**
   * Run the STORED plan again — ONE new work order, or several, each with its own
   * number and its own copy of the plan. New number(s), a new due date, **DRAFT**.
   *
   * Returns a STRICT SUPERSET of the `WorkOrderDuplicateResult` envelope
   * `duplicateWorkOrder` returns — the skip lists are the point, and both dialogs
   * render them through one shared view — plus `created_count` / `work_orders`
   * for the batch. `work_orders[0]` is `work_order`.
   *
   * Every body field is optional, and the omit-vs-null discipline here is
   * load-bearing rather than tidy:
   *
   *  - `due_date` is sent as an explicit `null` when blank rather than omitted:
   *    unscheduled is a decision, and the source's date is never inherited.
   *  - `quantity_ordered` is OMITTED when undefined, not nulled. Omitted is what
   *    lets the server resolve the template's default and then the source work
   *    order's quantity; `null` would fail its `gt=0` validator instead of
   *    falling through to that resolution.
   *  - `count` is OMITTED when it is 1 and `unit_numbers` when the list is
   *    empty, so a single use puts EXACTLY the bytes on the wire it always has.
   *    The body is `extra="forbid"`, and the one-at-a-time path is the one every
   *    existing test and every deployed client already exercises: it should not
   *    start carrying new keys because a batch feature exists beside it.
   */
  async useWorkOrderTemplate(id: number, data: WorkOrderTemplateUsePayload = {}): Promise<WorkOrderTemplateUseResult> {
    const body: WorkOrderTemplateUsePayload = { due_date: data.due_date ?? null };
    if (data.quantity_ordered !== undefined) body.quantity_ordered = data.quantity_ordered;
    if (data.count !== undefined && data.count !== 1) body.count = data.count;
    if (data.unit_numbers !== undefined && data.unit_numbers.length > 0) body.unit_numbers = data.unit_numbers;
    const response = await this.api.post<WorkOrderTemplateUseResult>(`/work-order-templates/${id}/use`, body);
    return response.data;
  }

  async updateWorkOrderPriority(id: number, priority: number, reason?: string) {
    const response = await this.api.put(`/work-orders/${id}/priority`, { priority, reason });
    return response.data;
  }

  async deleteWorkOrder(id: number) {
    const response = await this.api.delete(`/work-orders/${id}`);
    return response.data;
  }

  // Undo a soft delete. Server-gated (ADMIN/MANAGER, and 400 if the work order is not
  // actually deleted), so callers stay NON-optimistic: await it, then reflect what came
  // back. Reachable only from the deleted view above — you cannot restore what you
  // cannot list.
  //
  // Typed because the answer is an ENVELOPE, not a bare message: the restore re-opens
  // the material ties the delete cancelled, and it is allowed to leave one CANCELLED
  // (its part was reclassified into something the shop produces while the work order was
  // deleted). A non-empty `skipped_material_allocations` is a PARTIAL restore the
  // planner has to re-tie by hand, so the caller must read it rather than assume.
  async restoreWorkOrder(id: number): Promise<WorkOrderRestoreResponse> {
    const response = await this.api.post<WorkOrderRestoreResponse>(`/work-orders/${id}/restore`);
    return response.data;
  }

  async releaseWorkOrder(id: number) {
    const response = await this.api.post(`/work-orders/${id}/release`);
    this.invalidateDashboardCache();
    return response.data;
  }

  // Release several DRAFT work orders in one call (Admin/Manager/Supervisor, the
  // single-release roles; 1-50 ids, deduped server-side). Each id is released on its
  // own and the answer is HTTP 200 even when some or all were refused, so callers
  // must read `released_count` / `error_count` / per-item `results` — never treat a
  // resolved promise as "all released". Server-gated, so callers stay
  // NON-optimistic.
  async bulkReleaseWorkOrders(ids: number[]): Promise<WorkOrderBulkReleaseResponse> {
    const body: WorkOrderBulkReleaseRequest = { work_order_ids: ids };
    const response = await this.api.post<WorkOrderBulkReleaseResponse>('/work-orders/bulk-release', body);
    this.invalidateDashboardCache();
    return response.data;
  }

  // Change the part a work order builds (Admin/Manager; every API token 403). Server-GATED
  // — eligibility is re-checked under row locks — so callers stay NON-optimistic. A 409 for
  // an ineligible work order carries `detail = { message, blockers }`
  // (WorkOrderChangePartBlockedDetail); every other refusal is a plain string.
  async changeWorkOrderPart(id: number, body: WorkOrderChangePartRequest): Promise<WorkOrderChangePartResponse> {
    const response = await this.api.post<WorkOrderChangePartResponse>(`/work-orders/${id}/change-part`, body);
    this.invalidateDashboardCache();
    return response.data;
  }

  // Bulk part change. `dry_run: true` writes nothing and always answers 200 with
  // per-work-order eligibility (the single-WO dialog previews through it too). A real
  // run is ALL-OR-NOTHING: any blocked work order is a 409 whose
  // `detail = { message, results }` (WorkOrderBulkChangePartBlockedDetail).
  async bulkChangeWorkOrderPart(body: WorkOrderBulkChangePartRequest): Promise<WorkOrderBulkChangePartResponse> {
    const response = await this.api.post<WorkOrderBulkChangePartResponse>('/work-orders/bulk-change-part', body);
    if (!body.dry_run) this.invalidateDashboardCache();
    return response.data;
  }

  async startWorkOrder(id: number) {
    const response = await this.api.post(`/work-orders/${id}/start`);
    this.invalidateDashboardCache();
    return response.data;
  }

  // "Resume Work Order" — lifts a WORK-ORDER hold (Admin/Manager/Supervisor).
  // The server picks the restore target from the release record; the response's
  // `message` names it, and a `draft` result means the job needs a Release click.
  // Operation-level holds are untouched (that is resumeOperation / Clear Hold).
  async resumeWorkOrder(id: number): Promise<WorkOrderResumeResponse> {
    const response = await this.api.post<WorkOrderResumeResponse>(`/work-orders/${id}/resume`);
    this.invalidateDashboardCache();
    return response.data;
  }

  async completeWorkOrder(
    id: number,
    quantityComplete: number,
    quantityScrapped: number | null = 0,
    scrapReason?: string | null,
    scrapReasonCodeId?: number | null,
    overrideReason?: string | null
  ) {
    // A scrap reason (code OR non-blank text) is required by the backend
    // (HTTP 422) when scrap > 0 — an AS9100D defect-traceability rule. Only
    // send the fields when there is scrap so the signature stays
    // backward-compatible for the no-scrap path. Lean Phase 1: the structured
    // scrap_reason_code_id rides along when a company-managed code was chosen.
    const params: Record<string, number | string> = {
      quantity_complete: quantityComplete,
    };
    // Null preserves already-recorded scrap when the caller has no existing total.
    if (quantityScrapped !== null) params.quantity_scrapped = quantityScrapped;
    if (quantityScrapped !== null && quantityScrapped > 0 && scrapReason) {
      params.scrap_reason = scrapReason;
    }
    if (quantityScrapped !== null && quantityScrapped > 0 && scrapReasonCodeId != null) {
      params.scrap_reason_code_id = scrapReasonCodeId;
    }
    // Owner ruling 1: booking more than the floor recorded (the work order's
    // quantity_deliverable) is refused 409 without a stated reason. Sent only when
    // non-blank, so a plain completion is byte-identical on the wire.
    const override = overrideReason?.trim();
    if (override) params.quantity_override_reason = override;
    const response = await this.api.post(`/work-orders/${id}/complete`, null, { params });
    this.invalidateDashboardCache();
    return response.data;
  }

  async getMaterialRequirements(workOrderId: number) {
    const response = await this.api.get(`/work-orders/${workOrderId}/material-requirements`);
    return response.data;
  }

  /**
   * AI-extract CNC #, material, thickness, sheet size (and optional runs) from a
   * single laser-nest report PDF. Stateless — no DB write. The modal calls this
   * on PDF select to pre-fill the manual-nest form; fields stay editable.
   */
  async extractLaserNestFromPdf(
    file: File,
    options: { filenameIsCncHint?: boolean } = {}
  ): Promise<LaserNestPdfExtraction> {
    const formData = new FormData();
    formData.append('file', file);
    // Omitted = the server default (true): the file name may be read as the CNC number.
    if (options.filenameIsCncHint === false) formData.append('filename_is_cnc_hint', 'false');
    const response = await this.api.post<LaserNestPdfExtraction>('/laser-nests/extract', formData, {
      headers: { 'Content-Type': 'multipart/form-data' },
    });
    return response.data;
  }

  async previewLaserNestPackage(
    workOrderId: number,
    data: { file?: File | null; source_path?: string }
  ): Promise<LaserNestPackagePreview> {
    const formData = new FormData();
    if (data.file) formData.append('file', data.file);
    if (data.source_path) formData.append('source_path', data.source_path);
    const response = await this.api.post<LaserNestPackagePreview>(
      `/work-orders/${workOrderId}/laser-nest-packages/preview`,
      formData,
      { headers: { 'Content-Type': 'multipart/form-data' } }
    );
    return response.data;
  }

  async importLaserNestPackage(
    workOrderId: number,
    data: {
      file?: File | null;
      source_path?: string;
      work_center_id?: number | null;
      // Confirmed/edited rows from the wizard grid. When present they carry the
      // values to persist (matched to PDFs by `source_file`); the re-sent ZIP
      // only supplies PDF bytes for storage, so no second AI call runs. Omit to
      // keep the legacy CNC-program import (server parses the ZIP itself).
      rows?: LaserNestImportRow[];
      /** See `SheetMatchProvenance`. */
      sheet_match_provenance?: SheetMatchProvenance;
      /** When true, put the laser job on the floor immediately. Default false = DRAFT. */
      release?: boolean;
    }
  ): Promise<LaserNestPackageImportResult> {
    const formData = new FormData();
    if (data.file) formData.append('file', data.file);
    if (data.source_path) formData.append('source_path', data.source_path);
    if (data.work_center_id) formData.append('work_center_id', String(data.work_center_id));
    if (data.rows) formData.append('rows', JSON.stringify(data.rows));
    if (data.sheet_match_provenance) {
      formData.append('sheet_match_provenance', JSON.stringify(data.sheet_match_provenance));
    }
    formData.append('release', data.release ? 'true' : 'false');
    const response = await this.api.post<LaserNestPackageImportResult>(
      `/work-orders/${workOrderId}/laser-nest-packages/import`,
      formData,
      { headers: { 'Content-Type': 'multipart/form-data' } }
    );
    return response.data;
  }

  // --- Standalone nest packages (no parent work order) ----------------------
  // Same wizard flow as the parented endpoints above, but with no WO in the
  // URL: import creates a fresh RELEASED laser-cutting work order (no parent,
  // no part) sized to the total planned sheet runs and returns it as
  // `child_work_order`.

  async previewLaserNestPackageStandalone(data: {
    file?: File | null;
    source_path?: string;
  }): Promise<LaserNestPackagePreview> {
    const formData = new FormData();
    if (data.file) formData.append('file', data.file);
    if (data.source_path) formData.append('source_path', data.source_path);
    const response = await this.api.post<LaserNestPackagePreview>(
      '/work-orders/laser-nest-packages/standalone/preview',
      formData,
      { headers: { 'Content-Type': 'multipart/form-data' } }
    );
    return response.data;
  }

  async importLaserNestPackageStandalone(data: {
    file?: File | null;
    source_path?: string;
    /** ISO YYYY-MM-DD promise date for the created laser WO. Omit = no due date. */
    due_date?: string;
    work_center_id?: number | null;
    rows?: LaserNestImportRow[];
    /** See `SheetMatchProvenance`. */
    sheet_match_provenance?: SheetMatchProvenance;
    /** When true, put the laser job on the floor immediately. Default false = DRAFT. */
    release?: boolean;
    /** Optional parent assembly work order to link the new laser job to. */
    parent_work_order_id?: number;
  }): Promise<LaserNestPackageImportResult> {
    const formData = new FormData();
    if (data.file) formData.append('file', data.file);
    if (data.source_path) formData.append('source_path', data.source_path);
    if (data.due_date) formData.append('due_date', data.due_date);
    if (data.work_center_id) formData.append('work_center_id', String(data.work_center_id));
    if (data.rows) formData.append('rows', JSON.stringify(data.rows));
    if (data.sheet_match_provenance) {
      formData.append('sheet_match_provenance', JSON.stringify(data.sheet_match_provenance));
    }
    formData.append('release', data.release ? 'true' : 'false');
    if (data.parent_work_order_id) formData.append('parent_work_order_id', String(data.parent_work_order_id));
    const response = await this.api.post<LaserNestPackageImportResult>(
      '/work-orders/laser-nest-packages/standalone/import',
      formData,
      { headers: { 'Content-Type': 'multipart/form-data' } }
    );
    return response.data;
  }

  // --- Manual laser nests + per-nest reference PDF -------------------------
  // Manual create is scoped under the parent work order; the per-nest routes
  // are addressed by nest id under the /laser-nests mount.

  async createManualLaserNest(workOrderId: number, data: LaserNestManualInput): Promise<LaserNestManualResponse> {
    const response = await this.api.post<LaserNestManualResponse>(
      `/work-orders/${workOrderId}/laser-nests/manual`,
      data
    );
    return response.data;
  }

  async updateLaserNest(laserNestId: number, data: LaserNestUpdateInput): Promise<LaserNestManualResponse> {
    const response = await this.api.patch<LaserNestManualResponse>(`/laser-nests/${laserNestId}`, data);
    return response.data;
  }

  async attachLaserNestDocument(laserNestId: number, documentId: number): Promise<LaserNestManualResponse> {
    const response = await this.api.post<LaserNestManualResponse>(`/laser-nests/${laserNestId}/attach-document`, {
      document_id: documentId,
    });
    return response.data;
  }

  async detachLaserNestDocument(laserNestId: number): Promise<LaserNestManualResponse> {
    const response = await this.api.delete<LaserNestManualResponse>(`/laser-nests/${laserNestId}/document`);
    return response.data;
  }

  async deleteLaserNest(laserNestId: number): Promise<{ message: string; id: number }> {
    const response = await this.api.delete(`/laser-nests/${laserNestId}`);
    return response.data;
  }

  async restoreLaserNest(laserNestId: number): Promise<LaserNestManualResponse> {
    const response = await this.api.post<LaserNestManualResponse>(`/laser-nests/${laserNestId}/restore`);
    return response.data;
  }

  // --- Laser nest replacement + change record (migration 138) ---------------
  // Replacing a nest is a SERVER-GATED person's judgment (403 for any API token;
  // 409 for a complete nest, a finished work order, a partly-cut nest without the
  // acknowledgment, or a stale template plan). Callers stay non-optimistic and
  // render only what comes back. The `values` form field carries ONLY the fields
  // the planner changed: an absent key means unchanged on the server.

  /**
   * Replace a work-order laser nest with a new nest PDF (Admin/Manager/Supervisor).
   * Returns the updated nest, the recorded revision, and `matching_templates` -- the
   * templates holding the same nest, for the "also update them?" follow-up.
   */
  async replaceLaserNest(laserNestId: number, data: LaserNestReplacePayload): Promise<LaserNestReplaceResult> {
    const formData = new FormData();
    formData.append('file', data.file);
    formData.append('reason_code', data.reason_code);
    formData.append('change_notes', data.change_notes);
    formData.append('acknowledge_runs_started', data.acknowledge_runs_started ? 'true' : 'false');
    appendReplaceValues(formData, data.values);
    const response = await this.api.post<LaserNestReplaceResult>(`/laser-nests/${laserNestId}/replace`, formData, {
      headers: { 'Content-Type': 'multipart/form-data' },
    });
    this.invalidateCache('/laser-nests');
    if (response.data?.revision?.work_order_id != null) {
      this.invalidateCache(`/work-orders/${response.data.revision.work_order_id}`);
    }
    return response.data;
  }

  /** One nest's replacement history, newest first. Readable by any signed-in user. */
  async getLaserNestRevisions(laserNestId: number): Promise<LaserNestRevisionList> {
    const response = await this.api.get<LaserNestRevisionList>(`/laser-nests/${laserNestId}/revisions`);
    return response.data;
  }

  /** The company-wide nest change log (Admin/Manager/Supervisor/Quality), newest first. */
  async listLaserNestRevisions(params: LaserNestRevisionLogParams = {}): Promise<LaserNestRevisionList> {
    const response = await this.api.get<LaserNestRevisionList>('/laser-nests/revisions', { params });
    return response.data;
  }

  /** The laser nests a template's stored plan carries, each with its revision history. */
  async getWorkOrderTemplateNests(templateId: number): Promise<TemplateNestList> {
    const response = await this.api.get<TemplateNestList>(`/work-order-templates/${templateId}/nests`);
    return response.data;
  }

  /**
   * Replace one nest inside a template's stored plan -- with a new PDF (`file`) or by
   * applying a work-order nest replacement (`apply_revision_id`). Keys are sent only
   * when set, so an apply carries no reason/notes and the server takes the applied
   * revision's as defaults.
   */
  async replaceWorkOrderTemplateNest(
    templateId: number,
    nestKey: number,
    data: TemplateNestReplacePayload
  ): Promise<TemplateNestReplaceResult> {
    const formData = new FormData();
    if (data.file) formData.append('file', data.file);
    if (data.apply_revision_id != null) formData.append('apply_revision_id', String(data.apply_revision_id));
    if (data.reason_code) formData.append('reason_code', data.reason_code);
    if (data.change_notes != null && data.change_notes.trim() !== '') {
      formData.append('change_notes', data.change_notes);
    }
    if (data.expected_plan_captured_at) formData.append('expected_plan_captured_at', data.expected_plan_captured_at);
    appendReplaceValues(formData, data.values);
    const response = await this.api.post<TemplateNestReplaceResult>(
      `/work-order-templates/${templateId}/nests/${nestKey}/replace`,
      formData,
      { headers: { 'Content-Type': 'multipart/form-data' } }
    );
    this.invalidateCache('/work-order-templates');
    return response.data;
  }

  /**
   * Fetch the nest's attached PDF through the authenticated Axios client as a
   * blob and return a same-origin object URL suitable for an <iframe>/<object>
   * src. The endpoint requires the JWT, so a bare `src="/api/..."` would NOT
   * send the auth header — callers must use this and revoke the URL when done.
   */
  async fetchLaserNestDocument(laserNestId: number): Promise<string> {
    const response = await this.api.get(`/laser-nests/${laserNestId}/document`, { responseType: 'blob' });
    return window.URL.createObjectURL(new Blob([response.data], { type: 'application/pdf' }));
  }

  // --- Untied laser nests (office reads) --------------------------------------
  // Nest operations with no OPEN sheet tie. All four are PURE READS gated to
  // ADMIN / MANAGER / SUPERVISOR server-side (`work_orders:edit` client-side).
  // Office screens only: the dispatch board, kiosk and crew station must never
  // call these — an untied operation renders nothing on a floor screen, by
  // recorded contract. Date params are company-local YYYY-MM-DD days.

  /** The untied-nest worklist: open nests, plus nests completed in the window. */
  async getUntiedLaserNests(params: UntiedNestListParams = {}): Promise<UntiedNestListResponse> {
    const response = await this.api.get<UntiedNestListResponse>('/laser-nests/untied', { params });
    return response.data;
  }

  // --- Laser nest parts (PR 6) -------------------------------------------------
  // `laser_nest_parts` is THE nest <-> part link. Matching is a planner's judgment, so every write
  // here is server-gated (required audit; any API token is refused 403) and the UI stays
  // non-optimistic: it shows only what the server returns and re-reads after a success.

  /** Re-run the parts matcher for a picked unit / typed unit count. A pure read: nothing is written. */
  async matchLaserNestParts(payload: NestPartsMatchRequest): Promise<NestPartsMatchResponse> {
    const response = await this.api.post<NestPartsMatchResponse>('/laser-nests/parts/match', payload);
    return response.data;
  }

  /**
   * PR 6d: the explicit "Read with AI" on a nest-package row whose PDF has no text layer. Re-sends
   * the same uploaded package the preview read, narrowed to one nest by `source_file` / `source_pages`.
   * Writes nothing (usage telemetry only); egress-gated fail-closed — a refusal's `detail` (AI reading
   * off, text PDF, API token, badge-only kiosk) is for the caller to show verbatim. Never automatic.
   * Send the returned `ai_read_token` on the import row to store the rows as proposals.
   */
  async aiReadLaserNestParts(data: NestPartsAiReadUploadRequest): Promise<NestPartsAiReadResponse> {
    const formData = new FormData();
    formData.append('file', data.file);
    formData.append('source_file', data.source_file);
    if (data.source_pages != null) formData.append('source_pages', JSON.stringify(data.source_pages));
    if (data.unit_part_id != null) formData.append('unit_part_id', String(data.unit_part_id));
    if (data.units != null) formData.append('units', String(data.units));
    if (data.cnc_number) formData.append('cnc_number', data.cnc_number);
    const response = await this.api.post<NestPartsAiReadResponse>('/laser-nests/parts/ai-read', formData, {
      headers: { 'Content-Type': 'multipart/form-data' },
    });
    return response.data;
  }

  async getNestsWithNoAssembly(params: { work_order_id?: number; limit?: number; offset?: number } = {}) {
    const response = await this.api.get('/laser-nests/no-assembly', { params });
    return response.data;
  }

  async setLaserNestUnit(laserNestId: number, unitPartId: number | null) {
    const response = await this.api.post(`/laser-nests/${laserNestId}/unit`, { unit_part_id: unitPartId });
    return response.data;
  }

  async linkLaserWorkOrderParent(workOrderId: number, parentWorkOrderId: number | null) {
    const response = await this.api.post(`/work-orders/${workOrderId}/link-parent`, {
      parent_work_order_id: parentWorkOrderId,
    });
    return response.data;
  }

  /** Office worklist: stored nest parts with no confirmed part (Admin/Manager/Supervisor). Pure read. */
  async getUnmatchedNestParts(params: UnmatchedNestPartListParams = {}): Promise<UnmatchedNestPartListResponse> {
    const response = await this.api.get<UnmatchedNestPartListResponse>('/laser-nests/parts/unmatched', { params });
    return response.data;
  }

  /** One live nest's parts rows (office read). */
  async getLaserNestParts(laserNestId: number): Promise<LaserNestPartRow[]> {
    const response = await this.api.get<LaserNestPartRow[] | { items: LaserNestPartRow[] }>(
      `/laser-nests/${laserNestId}/parts`
    );
    const data = response.data;
    return Array.isArray(data) ? data : (data?.items ?? []);
  }

  /** Assign, confirm or clear one nest parts row (version-guarded; 409 when stale). */
  async updateLaserNestPart(nestPartId: number, payload: LaserNestPartUpdate): Promise<LaserNestPartRow> {
    const response = await this.api.put<LaserNestPartRow>(`/laser-nests/parts/${nestPartId}`, payload);
    this.invalidateCache('/laser-nests');
    this.invalidateCache('/parts');
    return response.data;
  }

  /**
   * The nests that cut a part: live links plus the ledger of confirmed links whose nest is gone.
   * `include_same_as` (PR 10a) adds every member of the part's same-as group, each row labeled with
   * `member_part_id` / `member_part_number`; it is left off the query when false.
   */
  async getPartNests(
    partId: number,
    params: { limit?: number; offset?: number; include_same_as?: boolean } = {}
  ): Promise<PartNestList> {
    // Readable by anyone who can open the part; a PDF the caller may not open is reported as none.
    const { include_same_as, ...rest } = params;
    const query = include_same_as ? { ...rest, include_same_as: true } : rest;
    const response = await this.api.get<PartNestList>(`/parts/${partId}/nests`, { params: query });
    return response.data;
  }

  // ── Part same-as groups (Unit Change Log PR 10a) ───────────────────────────────────────────
  // Reads: anyone who can open the part. Writes: Admin / Manager or the Engineering grant, never an
  // API token, a badge-only sign-in or a station; required reason; group `version` CAS (409 when
  // stale). Callers are non-optimistic: each write returns the SERVER's group.

  /** The part's same-as group, or `{group: null}`. Pure read; a soft-deleted part is still readable. */
  async getPartSameAs(partId: number): Promise<import('../types/partSameAs').PartSameAsRead> {
    return (await this.api.get(`/parts/${partId}/same-as`)).data;
  }

  /** Parts that MAY be linked, each with the hints that match. Hints only; ordered by part number. */
  async getPartSameAsCandidates(
    partId: number,
    params: { limit?: number } = {}
  ): Promise<import('../types/partSameAs').PartSameAsCandidateList> {
    return (await this.api.get(`/parts/${partId}/same-as/candidates`, { params })).data;
  }

  /** Link `other_part_id` with this part as the same physical item. Returns this part's group. */
  async linkPartSameAs(
    partId: number,
    payload: import('../types/partSameAs').PartSameAsLinkPayload
  ): Promise<import('../types/partSameAs').PartSameAsRead> {
    const response = await this.api.post(`/parts/${partId}/same-as`, payload);
    this.invalidateCache('/parts');
    return response.data;
  }

  /** Take this part out of its group (a group left with one member is dissolved). `group` is then null. */
  async unlinkPartSameAs(
    partId: number,
    payload: import('../types/partSameAs').PartSameAsUnlinkPayload
  ): Promise<import('../types/partSameAs').PartSameAsRead> {
    const response = await this.api.post(`/parts/${partId}/same-as/unlink`, payload);
    this.invalidateCache('/parts');
    return response.data;
  }

  /** Per company-local month: completed nests and how many carried a sheet tie. */
  async getLaserNestTieCoverage(months?: number): Promise<NestTieCoverageResponse> {
    const response = await this.api.get<NestTieCoverageResponse>('/laser-nests/untied/coverage', {
      params: months ? { months } : undefined,
    });
    return response.data;
  }

  /** Completed untied nests grouped by (approximate) sheet spec, with sheets burned. */
  async getUntiedSheetReport(
    params: { completed_from?: string; completed_to?: string } = {}
  ): Promise<UntiedSheetReportResponse> {
    const response = await this.api.get<UntiedSheetReportResponse>('/laser-nests/untied/sheet-report', { params });
    return response.data;
  }

  /** 'N of M nests have no sheet tied' for one job (its own nests plus its laser child jobs'). */
  async getWorkOrderNestTieSummary(workOrderId: number): Promise<WorkOrderNestTieSummary> {
    const response = await this.api.get<WorkOrderNestTieSummary>(`/laser-nests/work-orders/${workOrderId}/tie-summary`);
    return response.data;
  }

  /**
   * "Tie this sheet": post a worklist row's tie through the EXISTING
   * `POST /work-orders/{id}/material-allocations` — no new write route. The
   * body is `proposed_tie` minus `work_order_id` (the path parameter), with
   * `part_id` optionally replaced by the planner's own shortlist pick.
   * Server-gated: callers stay non-optimistic and refetch after a 201.
   */
  async tieNestSheet(tie: ProposedNestTie): Promise<MaterialAllocation> {
    const { work_order_id: workOrderId, ...body } = tie;
    const created = await this.createMaterialAllocation(workOrderId, body);
    this.invalidateCache('/laser-nests');
    return created;
  }

  // --- Laser nest parts backfill (PR 6c) --------------------------------------
  // Office only (ADMIN / MANAGER / SUPERVISOR = work_orders:edit). The preview
  // and the re-match are PURE READS over PDFs already stored in the ERP (no AI);
  // the commit is a server-GATED write (409 when the nest already has parts,
  // 403 for an API token), so callers stay non-optimistic and re-read after.

  /** Re-parse stored nest PDFs of live nests with no parts rows. Writes nothing. */
  async previewLaserNestPartsBackfill(
    payload: NestPartsBackfillPreviewRequest = {}
  ): Promise<NestPartsBackfillPreviewResponse> {
    const response = await this.api.post<NestPartsBackfillPreviewResponse>(
      '/laser-nests/parts/backfill/preview',
      payload
    );
    return response.data;
  }

  /**
   * PR 6d: AI-read one STORED text-less nest PDF (explicit action, egress-gated, writes nothing).
   * The rows come back as proposals; saving them is the commit with the returned `ai_read_token`.
   */
  async aiReadBackfillNestParts(
    laserNestId: number,
    payload: NestPartsBackfillAiReadRequest
  ): Promise<NestPartsBackfillAiReadResponse> {
    const response = await this.api.post<NestPartsBackfillAiReadResponse>(
      `/laser-nests/${laserNestId}/parts/ai-read`,
      payload
    );
    return response.data;
  }

  /** Re-run the matcher after a unit pick / unit count (PR 6a's pure-read match). */
  async matchBackfillNestParts(payload: BackfillNestPartsMatchRequest): Promise<BackfillNestPartsMatchResponse> {
    const response = await this.api.post<BackfillNestPartsMatchResponse>('/laser-nests/parts/match', payload);
    return response.data;
  }

  /** Save the planner's ACCEPTED rows only (all or nothing). 409 if a nest already has parts. */
  async commitLaserNestPartsBackfill(
    payload: NestPartsBackfillCommitRequest
  ): Promise<NestPartsBackfillCommitResponse> {
    const response = await this.api.post<NestPartsBackfillCommitResponse>(
      '/laser-nests/parts/backfill/commit',
      payload
    );
    this.invalidateCache('/laser-nests');
    return response.data;
  }

  /** Tag the assembly / unit only. Every table row is stored unmatched with that unit. */
  async commitLaserNestPartsBackfillUnit(
    payload: NestPartsBackfillCommitUnitRequest
  ): Promise<NestPartsBackfillCommitUnitResponse> {
    const response = await this.api.post<NestPartsBackfillCommitUnitResponse>(
      '/laser-nests/parts/backfill/commit-unit',
      payload
    );
    this.invalidateCache('/laser-nests');
    return response.data;
  }

  // --- Material ties (work-order material allocations) ----------------------
  // The OPTIONAL tie between a work order (or one of its operations) and stock
  // material: /work-orders/{id}/material-allocations[/{allocation_id}].
  //
  // Reads are open to any authenticated tenant user; every mutating verb is
  // ADMIN / MANAGER / SUPERVISOR server-side — gate the UI to match.
  //
  // These are SERVER-GATED actions (409 on untie-after-consumption, 409 on a
  // terminal work order, 422 on a held-lot pin, 422 on an ambiguous pin edit),
  // so callers must stay NON-OPTIMISTIC: keep a loading state and render only
  // what the server returns. Do not wrap them in useOptimisticMutation.

  /**
   * Every material tie on a work order, oldest first.
   *
   * `include_inactive` defaults to TRUE, matching the server: cancelled rows are
   * the tombstones the ledger's `allocation_id` resolves to, so hiding them
   * makes consumed material look untied. Pass `false` for the LIVE (open) ties
   * only — and note that a fully consumed tie is still `open` (`closed` is never
   * written), so derive "fully consumed" from `qty_consumed >= qty_planned`.
   */
  async getMaterialAllocations(workOrderId: number, includeInactive = true): Promise<MaterialAllocation[]> {
    const response = await this.api.get<MaterialAllocation[]>(`/work-orders/${workOrderId}/material-allocations`, {
      params: { include_inactive: includeInactive },
    });
    return response.data;
  }

  /**
   * Tie a material part to a work order (or to one of its operations).
   *
   * 409 when the tie could never consume (terminal work order, or a
   * work-order-scoped tie whose part already backflushed); 422 when
   * `qty_per_run` rides on a work-order-scoped tie or the pinned lot is held.
   * Surface the server's `detail` verbatim.
   */
  async createMaterialAllocation(
    workOrderId: number,
    payload: MaterialAllocationCreatePayload
  ): Promise<MaterialAllocation> {
    const response = await this.api.post<MaterialAllocation>(
      `/work-orders/${workOrderId}/material-allocations`,
      payload
    );
    this.invalidateMaterialTieCache(workOrderId);
    return response.data;
  }

  /** Edit an OPEN tie's quantities, lot pin, or notes (409 once cancelled). */
  async updateMaterialAllocation(
    workOrderId: number,
    allocationId: number,
    payload: MaterialAllocationUpdatePayload
  ): Promise<MaterialAllocation> {
    const response = await this.api.patch<MaterialAllocation>(
      `/work-orders/${workOrderId}/material-allocations/${allocationId}`,
      payload
    );
    this.invalidateMaterialTieCache(workOrderId);
    return response.data;
  }

  /**
   * Untie: sets `status = 'cancelled'`. The row is NEVER physically deleted, so
   * this resolves with the UPDATED allocation (status `cancelled`) — not a 204.
   * Refused 409 once any material has been consumed; the reversal is
   * `returnMaterialAllocation` below (a separate, reasoned verb — its
   * `return_and_untie` intent does the return and the untie in one
   * transaction).
   */
  async deleteMaterialAllocation(workOrderId: number, allocationId: number): Promise<MaterialAllocation> {
    const response = await this.api.delete<MaterialAllocation>(
      `/work-orders/${workOrderId}/material-allocations/${allocationId}`
    );
    this.invalidateMaterialTieCache(workOrderId);
    return response.data;
  }

  /**
   * Where this tie's material came from, grouped per lot — the pre-confirm read
   * for the RETURN panel. Pure read; it moves nothing.
   *
   * `net` (`issued - returned`) is the per-lot cap on any further return, and
   * the array is ordered newest source lot first, the same order the return
   * credits in. Show it BEFORE confirming so the actor sees which heat/cert lots
   * the material goes back to — a return can never be directed at a lot of the
   * caller's choosing.
   */
  async getMaterialAllocationConsumption(
    workOrderId: number,
    allocationId: number
  ): Promise<MaterialConsumptionLine[]> {
    const response = await this.api.get<MaterialConsumptionLine[]>(
      `/work-orders/${workOrderId}/material-allocations/${allocationId}/consumption`
    );
    return response.data;
  }

  /**
   * Return consumed material to its SOURCE lots — the reasoned reversal the
   * engine deliberately refuses to do automatically (invariant 6b). Appends a
   * signed compensating `RETURN` transaction per lot; never edits history.
   *
   * ADMIN / MANAGER / SUPERVISOR only, like every other tie mutator — moving
   * stock back with a reason is a stronger power than tying it, not a weaker
   * one, and this stays outside the kiosk path fence. Gate the UI to match.
   *
   * SERVER-GATED, therefore NON-OPTIMISTIC by contract: keep a loading state and
   * render only what the server returns. Do not wrap it in
   * `useOptimisticMutation`. The refusals it is built to produce are
   * **422** on a `correct_over_consumption` that would push `qty_consumed` below
   * the tie's live target (the detail names which intent to use instead), 422 on
   * a blank reason, and 4xx when a source lot can no longer take the credit.
   * Show `detail` verbatim.
   *
   * A full return does NOT unlock nest re-import — that guard reads the LEDGER,
   * and both the ISSUE and RETURN rows still reference the operation a rebuild
   * would delete. Do not promise otherwise in the confirm copy.
   */
  async returnMaterialAllocation(
    workOrderId: number,
    allocationId: number,
    payload: MaterialReturnRequest
  ): Promise<MaterialReturnResult> {
    const response = await this.api.post<MaterialReturnResult>(
      `/work-orders/${workOrderId}/material-allocations/${allocationId}/return`,
      payload
    );
    // The tie AND its work-order reads (incl. the consumption read above, which
    // shares the `/work-orders/{id}` prefix) plus the dispatch-board tie chips.
    this.invalidateMaterialTieCache(workOrderId);
    // Unlike every other tie verb, a return MOVES STOCK — on-hand, lot rows and
    // the transaction ledger are all stale the moment it lands.
    this.invalidateCache('/inventory');
    return response.data;
  }

  // --- BOM/routing backflush (PR 4.5) ---------------------------------------
  // The OTHER consumption path: driven off the finished part's BOM and routing
  // rather than an explicit tie, and gated on `Part.backflush_components`.
  //
  // Three of the four below are PURE READS — they write nothing at all, not even
  // an audit row, so they are safe to call on render and safe to re-call. The
  // odd one out is the flip itself (`setPartBackflush`), and it is SERVER-GATED
  // (409 while any blocking readiness diagnostic stands), so like the tie verbs
  // above it must stay NON-OPTIMISTIC: keep a loading state, render only what
  // the server returns, and surface `detail` verbatim. Do not wrap it in
  // useOptimisticMutation.

  /**
   * The BOM lines whose stated unit of measure contradicts their component
   * part's — the remediation worklist that gates arming a real part.
   *
   * Pure read, gated ADMIN / MANAGER / SUPERVISOR (the roles that can actually
   * edit a BOM line or flip the flag). Offset-paged: pass `skip`/`limit` and
   * page against `total`.
   *
   * Two things the caller MUST NOT smooth over:
   *
   * 1. **`truncated` means `total` is a FLOOR, not a count.** The scan hit its
   *    own candidate ceiling. Render it as a plain total and the screen lies
   *    about how much work is left; say so and narrow the filters instead.
   * 2. **`blocks_backflush` answers the LINE, not the tree.** A line inside a
   *    `make` sub-assembly reports true and still refuses nothing when the
   *    parent is armed. The authoritative per-part answer is `blockers` on
   *    `getPartBackflushReadiness`.
   *
   * `part_id` narrows to that assembly's OWN BOM and does not follow nested
   * sub-assemblies, so the UNFILTERED report is the authoritative worklist.
   */
  async getBOMUomMismatches(params?: BOMUomMismatchParams): Promise<BOMUomMismatchReport> {
    const response = await this.api.get<BOMUomMismatchReport>('/bom/uom-mismatches', { params });
    return response.data;
  }

  /**
   * Whether a part may opt into automatic backflush, and what refuses it if not.
   *
   * Pure read; open to any authenticated tenant user. `eligible` is a SNAPSHOT,
   * never authorisation — every input it reads (BOM lines, alternates, routing
   * component ids) is mutable by other people, so the identical check re-runs
   * server-side on the write. Call it to explain, then let the write decide.
   *
   * Only the BOM half is answerable at part scope; routing conditions need a
   * work order and come back from `getWorkOrderBackflushPreview`.
   */
  async getPartBackflushReadiness(partId: number): Promise<PartBackflushReadiness> {
    const response = await this.api.get<PartBackflushReadiness>(`/parts/${partId}/backflush-readiness`);
    return response.data;
  }

  /**
   * Turn `Part.backflush_components` on or off.
   *
   * There is deliberately NO dedicated endpoint: the owner chose the ordinary
   * part-edit field, so this is a narrow `PUT /parts/{id}` carrying only
   * `version` (required by `PartUpdate`) and the flag. It is kept OUT of the
   * `PartUpdate` client type on purpose — mirroring the server, where the field
   * is absent from `PartBase`/`PartCreate` so no create path or CSV importer can
   * set it — so that this method is the single client door onto the flag.
   *
   * SERVER-GATED. Enabling is refused **409** while the part's readiness check
   * reports blockers, with `detail` a PLAIN STRING: one sentence per blocker,
   * joined. Show it verbatim — a human is meant to read it and go fix a BOM
   * line. Disabling is always allowed.
   *
   * Two residuals the caller must not paper over: the flip is Supervisor-tier
   * (the same permission as editing a description), and Part optimistic locking
   * is COSMETIC — `Part` maps no version column, so a concurrent flip does not
   * 409 and last write wins. Re-read the part after this resolves rather than
   * trusting a locally-toggled value.
   */
  async setPartBackflush(partId: number, version: number, enabled: boolean): Promise<Part> {
    const response = await this.api.put<Part>(`/parts/${partId}`, {
      version,
      backflush_components: enabled,
    });
    this.invalidatePartCache(partId);
    return response.data;
  }

  /**
   * Dry run: what completing this work order would draw out of stock, per
   * component and per lot, before anything moves.
   *
   * Pure read — no ledger row, no audit row, no operational event, nothing to
   * commit. That is structural on the server (the resolution layer takes no
   * AuditService at all), not a convention, which is why it is safe to fetch on
   * demand from a detail page.
   *
   * It models the ISSUE LOOP, not just the demand resolver — both legs in the
   * real order, the legacy one-shot fence, the reconcile-to-target delta, and
   * the actual lot pick — so preview and outcome cannot disagree about which
   * heat gets consumed. Lines appear whether or not the part has opted in; each
   * carries `requires_opt_in`.
   */
  async getWorkOrderBackflushPreview(workOrderId: number): Promise<BackflushPreviewResponse> {
    const response = await this.api.get<BackflushPreviewResponse>(`/work-orders/${workOrderId}/backflush-preview`);
    return response.data;
  }

  async getWorkOrderBlockers(params?: {
    work_order_id?: number;
    status?: WorkOrderBlockerStatus;
    category?: string;
    limit?: number;
  }): Promise<WorkOrderBlocker[]> {
    const response = await this.api.get<WorkOrderBlocker[]>('/work-order-blockers/', { params });
    return response.data;
  }

  async createWorkOrderBlocker(workOrderId: number, data: WorkOrderBlockerInput): Promise<WorkOrderBlocker> {
    const response = await this.api.post<WorkOrderBlocker>(`/work-order-blockers/work-orders/${workOrderId}`, data);
    return response.data;
  }

  /**
   * Both write verbs return `operation_outcome` — what the write did to the
   * blocker's OPERATION — because either one can resume it (dismiss runs the same
   * side effect resolve does) and neither used to say so. Never report one of
   * these as a plain success without asking `resolveBlockerOutcome` first.
   */
  async updateWorkOrderBlocker(
    blockerId: number,
    data: Partial<Pick<WorkOrderBlocker, 'status' | 'severity' | 'assigned_to' | 'resolution_note'>>
  ): Promise<WorkOrderBlockerWriteResult> {
    const response = await this.api.put<WorkOrderBlockerWriteResult>(`/work-order-blockers/${blockerId}`, data);
    return response.data;
  }

  async resolveWorkOrderBlocker(blockerId: number, resolutionNote?: string): Promise<WorkOrderBlockerWriteResult> {
    const response = await this.api.post<WorkOrderBlockerWriteResult>(`/work-order-blockers/${blockerId}/resolve`, {
      resolution_note: resolutionNote,
    });
    return response.data;
  }

  async getAndonBoard(): Promise<
    Array<{
      id: number;
      work_order_id: number;
      operation_id?: number | null;
      work_order_number?: string | null;
      operation_name?: string | null;
      category: string;
      severity: string;
      status: string;
      title: string;
      escalation_tier: number;
      sla_minutes?: number | null;
      raised_via?: string | null;
      reported_at: string;
      acknowledged_at?: string | null;
      responded_at?: string | null;
      elapsed_seconds: number;
    }>
  > {
    const response = await this.api.get('/work-order-blockers/andon');
    return response.data;
  }

  async raiseAndonCall(data: {
    operation_id: number;
    button?: 'material' | 'tooling_machine' | 'quality_drawing' | 'supervisor';
    category?: string;
    note?: string;
    raised_via?: 'kiosk' | 'crew' | 'desktop' | 'office';
    source?: string;
  }) {
    const response = await this.api.post('/shop-floor/andon/raise', data);
    return response.data;
  }

  async respondAndonCall(blockerId: number): Promise<WorkOrderBlocker> {
    const response = await this.api.post<WorkOrderBlocker>(`/work-order-blockers/${blockerId}/respond`);
    return response.data;
  }

  // Comments with @mentions, and record watchers (v1: work orders only).
  // Plain GETs on purpose, not `fetchWithCache`: its stale-cache fallback would
  // answer a failed poll (e.g. a 404 once the work order is deleted) with the
  // last thread instead of letting the panel show the failure.

  /** The record's comments, oldest first (the newest 500). */
  async listComments(entityType: CommentEntityType, entityId: number): Promise<CommentResponse[]> {
    const response = await this.api.get<CommentResponse[]>('/comments', {
      params: { entity_type: entityType, entity_id: entityId },
    });
    return response.data;
  }

  /** Post a comment. 422 names any mentioned user id the server refused. */
  async createComment(data: CommentCreateInput): Promise<CommentResponse> {
    const response = await this.api.post<CommentResponse>('/comments', data);
    return response.data;
  }

  /** Edit your own comment: send the FULL new body and mention list. */
  async updateComment(commentId: number, data: CommentUpdateInput): Promise<CommentResponse> {
    const response = await this.api.patch<CommentResponse>(`/comments/${commentId}`, data);
    return response.data;
  }

  /** Delete a comment (soft delete server-side). 204, no body. */
  async deleteComment(commentId: number): Promise<void> {
    await this.api.delete(`/comments/${commentId}`);
  }

  /** Whether the caller watches the record, and how many active people do. */
  async getWatchState(entityType: CommentEntityType, entityId: number): Promise<WatchState> {
    const response = await this.api.get<WatchState>('/watchers', {
      params: { entity_type: entityType, entity_id: entityId },
    });
    return response.data;
  }

  /** Start watching a record (idempotent). */
  async watchRecord(entityType: CommentEntityType, entityId: number): Promise<WatchState> {
    const response = await this.api.post<WatchState>('/watchers', { entity_type: entityType, entity_id: entityId });
    return response.data;
  }

  /** Stop watching a record (idempotent). */
  async unwatchRecord(entityType: CommentEntityType, entityId: number): Promise<WatchState> {
    const response = await this.api.delete<WatchState>('/watchers', {
      params: { entity_type: entityType, entity_id: entityId },
    });
    return response.data;
  }

  /** Active people of the active company to @mention, by name (`q` 1-100 chars, `limit` 1-25). */
  async searchMentionableUsers(q: string, limit = 10): Promise<MentionableUser[]> {
    const response = await this.api.get<MentionableUser[]>('/users/mention-search', { params: { q, limit } });
    return response.data;
  }

  // Operations
  /**
   * Add one routing step. On a DRAFT this builds the plan; once the work order is released it
   * is a routing change and `change_reason` is required (422 without it). Server-gated: 409 on
   * a used sequence, a step in front of recorded work, a terminal / laser work order.
   */
  async addOperation(workOrderId: number, data: WorkOrderOperationAddPayload): Promise<WorkOrderOperation> {
    const response = await this.api.post<WorkOrderOperation>(`/work-orders/${workOrderId}/operations`, data);
    return response.data;
  }

  /**
   * Skip a step that has not started (PENDING / READY, no recorded work). It stays on the
   * traveler as `skipped` with who / when / why; the steps after it can proceed. Reason
   * required (1-500 chars); refused 409 on a stale `version`.
   */
  async skipOperation(operationId: number, data: OperationRoutingReasonPayload): Promise<RoutingChangeResponse> {
    const response = await this.api.post<RoutingChangeResponse>(`/work-orders/operations/${operationId}/skip`, data);
    this.invalidateDashboardCache();
    return response.data;
  }

  /** Restore a SKIPPED step to PENDING. Reason required; refused 409 in front of recorded work. */
  async unskipOperation(operationId: number, data: OperationRoutingReasonPayload): Promise<RoutingChangeResponse> {
    const response = await this.api.post<RoutingChangeResponse>(`/work-orders/operations/${operationId}/unskip`, data);
    this.invalidateDashboardCache();
    return response.data;
  }

  /**
   * Move several of one work order's steps to the same work center, all or nothing. A step that
   * is complete, skipped, running or has someone clocked in refuses the whole move (409).
   */
  async moveOperationsToWorkCenter(
    workOrderId: number,
    data: OperationsMoveWorkCenterPayload
  ): Promise<OperationsMoveWorkCenterResponse> {
    const response = await this.api.post<OperationsMoveWorkCenterResponse>(
      `/work-orders/${workOrderId}/operations/move-work-center`,
      data
    );
    this.invalidateDashboardCache();
    return response.data;
  }

  /**
   * Reorder not-started steps by giving them new sequences (10-990, multiples of 10, unique
   * across the steps that are not skipped). `operation_number` is never rewritten.
   */
  async resequenceOperations(
    workOrderId: number,
    data: OperationsResequencePayload
  ): Promise<OperationsResequenceResponse> {
    const response = await this.api.post<OperationsResequenceResponse>(
      `/work-orders/${workOrderId}/operations/resequence`,
      data
    );
    this.invalidateDashboardCache();
    return response.data;
  }

  /**
   * Generic operation edit. The payload type has no `inspection_complete`: the server
   * refuses it 422 — sign an inspection off with `signOffOperationInspection`.
   */
  async updateOperation(operationId: number, data: WorkOrderOperationUpdatePayload) {
    const response = await this.api.put(`/work-orders/operations/${operationId}`, data);
    return response.data;
  }

  async startWOOperation(operationId: number) {
    const response = await this.api.post(`/work-orders/operations/${operationId}/start`);
    this.invalidateDashboardCache();
    return response.data;
  }

  /**
   * Office operation complete (owner ruling 1). `quantityComplete` is the absolute GOOD
   * total; everything else rides `options` (see `OfficeOperationCompleteOptions`).
   *
   * `quantityScrapped` defaults to `null`, which OMITS the param: the server then leaves
   * the operation's recorded scrap untouched. (This used to always send `0`, which
   * overwrote — and so erased — scrap the floor had recorded.) The server treats it as a
   * total that never lowers. A scrap reason / code rides only with a positive total, and
   * the override reason and acknowledgement only when the caller actually supplies them,
   * so a plain call is the smallest possible request.
   */
  async completeWOOperation(
    operationId: number,
    quantityComplete: number,
    options: OfficeOperationCompleteOptions = {}
  ) {
    const { quantityScrapped = null, scrapReason, scrapReasonCodeId, overrideReason, acknowledgeOpenEntries } = options;
    const params: Record<string, number | string | boolean> = {
      quantity_complete: quantityComplete,
    };
    if (quantityScrapped !== null) params.quantity_scrapped = quantityScrapped;
    // scrap_reason / scrap_reason_code_id: the backend requires one of them (HTTP 422)
    // when the scrap total rises — an AS9100D defect-traceability rule.
    if (quantityScrapped !== null && quantityScrapped > 0) {
      const reason = scrapReason?.trim();
      if (reason) params.scrap_reason = reason;
      if (scrapReasonCodeId != null) params.scrap_reason_code_id = scrapReasonCodeId;
    }
    const override = overrideReason?.trim();
    if (override) params.quantity_override_reason = override;
    if (acknowledgeOpenEntries) params.acknowledge_open_entries = true;
    const response = await this.api.post<OfficeOperationCompleteResult>(
      `/work-orders/operations/${operationId}/complete`,
      null,
      { params }
    );
    this.invalidateDashboardCache();
    return response.data;
  }

  // Office-side over-count correction (supervisor reach) — the work-orders twin of
  // the shop-floor reduceOperationProduction. Same body shape; RBAC and every
  // safety rule are enforced server-side, so call sites stay NON-optimistic and
  // surface the server's verbatim `detail` on refusal.
  //
  // `reopen_operation` (office only — the operator twin refuses it 422): owner ruling 1
  // forbids a COMPLETE operation from being short, so a correction that would leave one
  // short is refused 409 unless the caller explicitly reopens it (back to in progress).
  // Send it only after the user has read that refusal and confirmed.
  async reduceWOOperationProduction(
    operationId: number,
    data: { quantity_delta: number; reason: string; notes?: string; source?: string; reopen_operation?: boolean }
  ) {
    const response = await this.api.post(`/work-orders/operations/${operationId}/reduce-production`, data);
    this.invalidateDashboardCache();
    return response.data;
  }

  // Shop Floor
  /**
   * GET /shop-floor/my-active-job. `surface` names the floor screen polling (desk / kiosk /
   * crew) so the server picks the right clock prompts (`not_clocked_in` is desk-only);
   * omitted, the server derives it from the credential.
   */
  async getMyActiveJob(surface?: ClockPromptSurface) {
    const response = await this.api.get('/shop-floor/my-active-job', surface ? { params: { surface } } : undefined);
    return response.data;
  }

  async clockIn(data: {
    work_order_id: number;
    operation_id: number;
    work_center_id: number;
    entry_type?: string;
    notes?: string;
    source?: string;
  }) {
    const response = await this.api.post('/shop-floor/clock-in', data);
    this.invalidateDashboardCache();
    return response.data;
  }

  async clockOut(
    timeEntryId: number,
    data: {
      quantity_produced: number;
      quantity_scrapped?: number;
      scrap_reason?: string;
      scrap_reason_code_id?: number;
      notes?: string;
      source?: string;
    }
  ) {
    const response = await this.api.post(`/shop-floor/clock-out/${timeEntryId}`, data);
    this.invalidateDashboardCache();
    return response.data;
  }

  // --- Labor Review (/shop-floor/time-entries) -------------------------------

  /**
   * GET /shop-floor/time-entries — time entries by production day with review flags,
   * server-paged. Admin / Manager / Supervisor / Quality. Pure read.
   */
  async listLaborReviewEntries(params: LaborReviewListParams = {}): Promise<LaborReviewListResponse> {
    const response = await this.api.get<LaborReviewListResponse>('/shop-floor/time-entries', { params });
    return response.data;
  }

  /**
   * POST /shop-floor/time-entries/{id}/approve — sign off a CLOSED time entry (not your own).
   * Admin / Manager / Supervisor / Quality; 409 while the entry is still clocked in. With
   * `version`, 409 when the entry changed since it was read.
   */
  async approveTimeEntry(timeEntryId: number, version?: number): Promise<TimeEntryApprovalResult> {
    const response = await this.api.post<TimeEntryApprovalResult>(
      `/shop-floor/time-entries/${timeEntryId}/approve`,
      version === undefined ? undefined : { version }
    );
    this.invalidateCache('/shop-floor/time-entries');
    this.invalidateCache('/labor-ai');
    return response.data;
  }

  /** POST /shop-floor/time-entries/{id}/unapprove — clear an approval (not your own); `version` as approve. */
  async unapproveTimeEntry(timeEntryId: number, version?: number): Promise<TimeEntryApprovalResult> {
    const response = await this.api.post<TimeEntryApprovalResult>(
      `/shop-floor/time-entries/${timeEntryId}/unapprove`,
      version === undefined ? undefined : { version }
    );
    this.invalidateCache('/shop-floor/time-entries');
    this.invalidateCache('/labor-ai');
    return response.data;
  }

  /**
   * POST /shop-floor/time-entries/{id}/set-clock-out — close or correct another person's
   * UNAPPROVED entry at a stated time with a reason (hours only). Admin / Manager /
   * Supervisor; version-checked (409 stale).
   */
  async setTimeEntryClockOut(timeEntryId: number, data: SetClockOutRequest): Promise<SetClockOutResponse> {
    const response = await this.api.post<SetClockOutResponse>(
      `/shop-floor/time-entries/${timeEntryId}/set-clock-out`,
      data
    );
    this.invalidateCache('/shop-floor/time-entries');
    this.invalidateCache('/labor-ai');
    this.invalidateDashboardCache();
    return response.data;
  }

  /**
   * POST /shop-floor/time-entries/bulk-approve — approve up to 200 CLOSED entries as the
   * signed-in person, each item in its own transaction with its own version check. Always
   * 200: read each result's `outcome` (own entries, stale versions and open clocks come
   * back `refused` with the server's `detail`). Admin / Manager / Supervisor / Quality.
   */
  async bulkApproveTimeEntries(items: BulkApproveItem[]): Promise<BulkApproveResponse> {
    const response = await this.api.post<BulkApproveResponse>('/shop-floor/time-entries/bulk-approve', { items });
    this.invalidateCache('/shop-floor/time-entries');
    this.invalidateCache('/labor-ai');
    return response.data;
  }

  /**
   * POST /shop-floor/clock-prompts/{time_entry_id}/answer — the operator's own answer to a
   * clock prompt ("still working" / "I already stopped"). Never sets a clock-out time.
   */
  async answerClockPrompt(timeEntryId: number, answer: ClockPromptAnswerValue): Promise<ClockPromptAnswerResponse> {
    const response = await this.api.post<ClockPromptAnswerResponse>(`/shop-floor/clock-prompts/${timeEntryId}/answer`, {
      answer,
    });
    this.invalidateCache('/shop-floor/my-active-job');
    this.invalidateCache('/shop-floor/time-entries');
    return response.data;
  }

  // --- Labor AI (/labor-ai) ---------------------------------------------------

  /** GET /labor-ai/settings — settings (version 0 = defaults), state and cron names. Labor-review roles. */
  async getLaborAiSettings(): Promise<LaborAiSettingsResponse> {
    const response = await this.api.get<LaborAiSettingsResponse>('/labor-ai/settings');
    return response.data;
  }

  /** PUT /labor-ai/settings — Admin, signed in. CAS on `version` (409 stale), 422 range, 503 audit. */
  async updateLaborAiSettings(data: LaborAiSettingsUpdate): Promise<LaborAiSettingsResponse> {
    const response = await this.api.put<LaborAiSettingsResponse>('/labor-ai/settings', data);
    this.invalidateCache('/labor-ai');
    this.invalidateCache('/shop-floor/time-entries');
    return response.data;
  }

  /** GET /labor-ai/preview — what Labor AI would do right now (pure read). Admin / Manager. */
  async getLaborAiPreview(): Promise<LaborAiPreview> {
    const response = await this.api.get<LaborAiPreview>('/labor-ai/preview');
    return response.data;
  }

  /** POST /labor-ai/run — Admin: learn, fill, sweep now (alerts skipped). 409 while a run holds the lease. */
  async runLaborAi(): Promise<LaborAiRunResponse> {
    const response = await this.api.post<LaborAiRunResponse>('/labor-ai/run');
    this.invalidateCache('/labor-ai');
    this.invalidateCache('/shop-floor/time-entries');
    this.invalidateCache('/work-orders');
    return response.data;
  }

  /** GET /labor-ai/summary — the Labor Review header counts. Labor-review roles. */
  async getLaborAiSummary(): Promise<LaborAiSummary> {
    const response = await this.api.get<LaborAiSummary>('/labor-ai/summary');
    return response.data;
  }

  /** GET /labor-ai/standards — learned times, server-paged (newest sample first). */
  async listLaborStandards(params: LaborStandardsListParams = {}): Promise<LaborStandardsListResponse> {
    const response = await this.api.get<LaborStandardsListResponse>('/labor-ai/standards', { params });
    return response.data;
  }

  async getWorkCenterQueue(workCenterId: number) {
    const response = await this.api.get(`/shop-floor/work-center-queue/${workCenterId}`);
    return response.data;
  }

  // --- Kiosk doc viewer (shop-floor-fenced document reads) ------------------

  /**
   * GET /shop-floor/operations/{id}/documents — drawing / nest / critical-dims
   * discovery for the kiosk doc viewer (read-only, no state change).
   */
  async getOperationDocuments(operationId: number): Promise<OperationDocumentsResponse> {
    const response = await this.api.get<OperationDocumentsResponse>(`/shop-floor/operations/${operationId}/documents`);
    return response.data;
  }

  /**
   * Fetch a shop-floor-served document PDF (GET /shop-floor/documents/{id}/inline)
   * through the authenticated Axios client as a blob and return a same-origin
   * object URL — mirrors fetchLaserNestDocument. The endpoint requires the JWT,
   * so a bare `src="/api/..."` would NOT send the auth header. Callers must
   * revoke the URL when done.
   */
  async fetchShopFloorDocumentBlob(documentId: number): Promise<string> {
    const response = await this.api.get(`/shop-floor/documents/${documentId}/inline`, { responseType: 'blob' });
    return window.URL.createObjectURL(new Blob([response.data], { type: 'application/pdf' }));
  }

  // --- Dispatch Board (manager-controlled run order) ------------------------
  // The board is one column per work center; rows arrive server-sorted (planned
  // work orders first in plan order, then by run_order within / below them, then
  // priority -> due date -> sequence). Every write here is ADVISORY (it orders,
  // never gates) and SERVER-GATED by compare-and-swap, so a 409 means "re-read
  // the board", not "retry the same body".

  async getDispatchBoard(): Promise<DispatchBoardResponse> {
    const response = await this.api.get<DispatchBoardResponse>('/shop-floor/dispatch-board');
    return response.data;
  }

  /**
   * Assign run-order ranks 1..N at one work center, in the order given.
   * Operations omitted stay unranked (`run_order: null`) and sort after.
   * Returns that work center's refreshed column.
   *
   * `expectedOperationIds` (Dispatch v2, optional) is the column's queued
   * operation ids exactly as last rendered, top to bottom: the server refuses
   * 409 when the live column differs. Omitted -> the body carries only
   * `operation_ids` (the pre-v2 last-writer-wins contract, byte-identical).
   */
  async setWorkCenterRunOrder(
    workCenterId: number,
    operationIds: number[],
    expectedOperationIds?: number[]
  ): Promise<RunOrderUpdateResponse> {
    const body: RunOrderUpdateRequest =
      expectedOperationIds === undefined
        ? { operation_ids: operationIds }
        : { operation_ids: operationIds, expected_operation_ids: expectedOperationIds };
    const response = await this.api.put<RunOrderUpdateResponse>(
      `/shop-floor/work-centers/${workCenterId}/run-order`,
      body
    );
    this.invalidateDispatchCaches();
    return response.data;
  }

  /**
   * GET /shop-floor/dispatch-board/work-orders — the work-order-first board:
   * every live work order as a lane, the plan first. Pure read (no reconcile).
   */
  async getDispatchWorkOrderBoard(): Promise<DispatchWorkOrderBoardResponse> {
    const response = await this.api.get<DispatchWorkOrderBoardResponse>('/shop-floor/dispatch-board/work-orders');
    return response.data;
  }

  /**
   * PUT /shop-floor/dispatch-board/work-order-order — replace the shop-wide plan.
   *
   * `workOrderIds` is the FULL desired plan (position 1 first; omitted work orders
   * leave the plan; `[]` clears it). `expectedWorkOrderIds` is the plan exactly as
   * last rendered (the lanes carrying a `dispatch_position`, in order) — the
   * compare-and-swap guard; a mismatch is 409. Returns the whole refreshed board.
   */
  async setDispatchWorkOrderOrder(
    workOrderIds: number[],
    expectedWorkOrderIds: number[]
  ): Promise<DispatchWorkOrderBoardResponse> {
    const body: WorkOrderOrderUpdateRequest = {
      work_order_ids: workOrderIds,
      expected_work_order_ids: expectedWorkOrderIds,
    };
    const response = await this.api.put<DispatchWorkOrderBoardResponse>(
      '/shop-floor/dispatch-board/work-order-order',
      body
    );
    this.invalidateDispatchCaches();
    return response.data;
  }

  /**
   * PUT /shop-floor/dispatch-board/work-orders/{id}/operation-order — order ONE
   * planned pool/laser work order's ready/in-progress operations at each machine.
   *
   * `operationIds` must name every READY / IN_PROGRESS operation of the work order
   * exactly once; `expectedOperationIds` is that same queued subset exactly as last
   * rendered, in lane order (the CAS guard). Returns the refreshed lane.
   */
  async setDispatchOperationOrder(
    workOrderId: number,
    operationIds: number[],
    expectedOperationIds: number[]
  ): Promise<DispatchLane> {
    const body: OperationOrderUpdateRequest = {
      operation_ids: operationIds,
      expected_operation_ids: expectedOperationIds,
    };
    const response = await this.api.put<DispatchLane>(
      `/shop-floor/dispatch-board/work-orders/${workOrderId}/operation-order`,
      body
    );
    this.invalidateDispatchCaches();
    return response.data;
  }

  /**
   * Drop cached bodies a dispatch-order write invalidates. The board reads
   * through the same shop-floor surface the kiosks do, so drop the cached
   * board (both views — prefix match) and dashboard bodies so the next fetch
   * revalidates instead of 304ing.
   */
  private invalidateDispatchCaches() {
    this.invalidateCache('/shop-floor/dispatch-board');
    this.invalidateDashboardCache();
  }

  async getSetupHealth(): Promise<import('../types/setup').SetupHealthResponse> {
    const response = await this.api.get<import('../types/setup').SetupHealthResponse>('/setup/health');
    return response.data;
  }

  async getPartReadiness(partId: number) {
    const response = await this.api.get(`/setup/readiness/part/${partId}`);
    return response.data;
  }

  async getNotificationLogs(params?: {
    limit?: number;
    status?: string;
    mine_only?: boolean;
    channel?: 'email' | 'sms';
    delivery_id?: number;
  }) {
    const response = await this.api.get('/notifications/logs', { params });
    return response.data;
  }

  // --- In-app notification inbox (self + tenant scoped) ---------------------
  // Backed by the rebuilt notifications endpoints; response shapes mirror
  // backend/app/schemas/notification.py exactly. `getNotificationLogs` above is
  // the separate email/SMS delivery-attempt log, retained for the admin view.

  /** Paged in-app inbox for the current user (server pagination + filters). */
  async getNotifications(params?: NotificationListParams): Promise<NotificationListResponse> {
    const { page, pageSize, unread, category, severity } = params || {};
    const query: Record<string, string | number | boolean> = {};
    if (page != null) query.page = page;
    if (pageSize != null) query.page_size = pageSize;
    if (unread != null) query.unread = unread;
    if (category) query.category = category;
    if (severity) query.severity = severity;
    const response = await this.api.get<NotificationListResponse>('/notifications', { params: query });
    return response.data;
  }

  /** Cheap unread badge count for the bell (returns the raw count). */
  async getUnreadCount(): Promise<number> {
    const response = await this.api.get<{ count: number }>('/notifications/unread-count');
    return response.data.count ?? 0;
  }

  /** Mark one notification read (NOT audited — UI state). Returns the updated row. */
  async markNotificationRead(id: number): Promise<NotificationItem> {
    const response = await this.api.post<NotificationItem>(`/notifications/${id}/read`);
    return response.data;
  }

  /** Mark all of the current user's unread notifications read. Returns the count updated. */
  async markAllNotificationsRead(): Promise<{ updated: number }> {
    const response = await this.api.post<{ updated: number }>('/notifications/read-all');
    return response.data;
  }

  /** The notification event catalog (drives the settings matrix + filter options). */
  async getNotificationCatalog(): Promise<NotificationCatalogEntry[]> {
    const response = await this.api.get<NotificationCatalogEntry[]>('/notifications/catalog');
    return response.data;
  }

  // --- Self-service notification settings (My Settings) ---------------------
  // Per-user, self-scoped. The SMS slice lands in PR 4; PR 3 extends the same
  // preferences endpoints with the full channel matrix + digest controls.

  /** The current user's notification preferences (per-event channel flags + digest). */
  async getMyNotificationPreferences(): Promise<NotificationPreferences> {
    const response = await this.api.get<NotificationPreferences>('/users/me/notification-preferences');
    return response.data;
  }

  /**
   * Merge-update the current user's notification preferences. Send only the keys
   * you intend to change — the server merges per event/channel, so a partial save
   * (e.g. the SMS column alone) never clobbers email/digest choices.
   */
  async updateMyNotificationPreferences(payload: NotificationPreferencesUpdate): Promise<NotificationPreferences> {
    const response = await this.api.put<NotificationPreferences>('/users/me/notification-preferences', payload);
    return response.data;
  }

  /**
   * Set (or clear, with `null`) the current user's SMS number. The server
   * validates/normalizes to E.164 via `phonenumbers` and audits the change;
   * a bad number comes back as a 400 whose `detail` is safe to display.
   */
  async updateMyPhone(phone: string | null): Promise<User> {
    const response = await this.api.put<User>('/users/me/phone', { phone });
    return response.data;
  }

  /**
   * Send a one-off test SMS to the current user's saved number. Fails closed with
   * a server-side 4xx when company SMS egress is off or no number is on file — no
   * provider credential is ever returned to the client.
   */
  async sendTestSms(): Promise<TestSmsResponse> {
    const response = await this.api.post<TestSmsResponse>('/users/me/test-sms');
    return response.data;
  }

  async naturalLanguageSearch(query: string, limit = 20): Promise<NaturalLanguageSearchResponse> {
    const response = await this.api.post<NaturalLanguageSearchResponse>('/search/nl', { query, limit });
    return response.data;
  }

  async getHankBriefing(signal?: AbortSignal): Promise<HankBriefing> {
    return (await this.api.get<HankBriefing>('/hank/briefing', { signal })).data;
  }

  async getHankCapabilities(signal?: AbortSignal): Promise<HankCapabilities> {
    return (await this.api.get<HankCapabilities>('/hank/capabilities', { signal })).data;
  }

  async getHankTask(id: number, signal?: AbortSignal): Promise<HankTask> {
    return (await this.api.get<HankTask>(`/hank/tasks/${id}`, { signal })).data;
  }

  async getHankTasks(
    params?: { before_id?: number; limit?: number; status?: HankTask['status'] },
    signal?: AbortSignal
  ): Promise<HankTaskList> {
    return (await this.api.get<HankTaskList>('/hank/tasks', { params, signal })).data;
  }

  async createHankTask(body: HankTaskCreate, signal?: AbortSignal): Promise<HankTask> {
    return (await this.api.post<HankTask>('/hank/tasks', body, { signal })).data;
  }

  async executeHankTask(id: number, body: HankTaskCommand, signal?: AbortSignal): Promise<HankTask> {
    return (await this.api.post<HankTask>(`/hank/tasks/${id}/execute`, body, { signal })).data;
  }

  async cancelHankTask(id: number, body: HankTaskCommand, signal?: AbortSignal): Promise<HankTask> {
    return (await this.api.post<HankTask>(`/hank/tasks/${id}/cancel`, body, { signal })).data;
  }

  async createHankWatch(body: HankWatchCreate, signal?: AbortSignal): Promise<HankTask> {
    return (await this.api.post<HankTask>('/hank/watches', body, { signal })).data;
  }

  async checkHankWatch(id: number, body: HankTaskCommand, signal?: AbortSignal): Promise<HankTask> {
    return (await this.api.post<HankTask>(`/hank/watches/${id}/check`, body, { signal })).data;
  }

  async snoozeHankWatch(id: number, body: HankTaskCommand, signal?: AbortSignal): Promise<HankTask> {
    return (await this.api.post<HankTask>(`/hank/watches/${id}/snooze`, body, { signal })).data;
  }

  async resumeHankWatch(id: number, body: HankTaskCommand, signal?: AbortSignal): Promise<HankTask> {
    return (await this.api.post<HankTask>(`/hank/watches/${id}/resume`, body, { signal })).data;
  }

  async cancelHankWatch(id: number, body: HankTaskCommand, signal?: AbortSignal): Promise<HankTask> {
    return (await this.api.post<HankTask>(`/hank/watches/${id}/cancel`, body, { signal })).data;
  }

  async getHankPreferences(signal?: AbortSignal): Promise<HankPreferencesResponse> {
    return (await this.api.get<HankPreferencesResponse>('/hank/preferences', { signal })).data;
  }

  async updateHankPreferences(body: HankPreferencesUpdate, signal?: AbortSignal): Promise<HankPreferencesResponse> {
    return (await this.api.put<HankPreferencesResponse>('/hank/preferences', body, { signal })).data;
  }

  async resetHankPreferences(body: HankPreferencesCommand, signal?: AbortSignal): Promise<HankPreferencesResponse> {
    return (await this.api.post<HankPreferencesResponse>('/hank/preferences/reset', body, { signal })).data;
  }

  async getHankReadiness(id: number, signal?: AbortSignal): Promise<HankEvidence> {
    return (await this.api.get<HankEvidence>(`/hank/work-orders/${id}/readiness`, { signal })).data;
  }
  async getHankKnowledge(id: number, signal?: AbortSignal): Promise<HankEvidence> {
    return (await this.api.get<HankEvidence>(`/hank/work-orders/${id}/knowledge`, { signal })).data;
  }
  async getHankPurchasingImpact(id: number, signal?: AbortSignal): Promise<HankEvidence> {
    return (await this.api.get<HankEvidence>(`/hank/purchase-orders/${id}/impact`, { signal })).data;
  }
  async getHankShippingPacket(id: number, signal?: AbortSignal): Promise<HankEvidence> {
    return (await this.api.get<HankEvidence>(`/hank/work-orders/${id}/shipping-packet`, { signal })).data;
  }
  async getHankTrace(kind: 'lot' | 'serial', value: string, signal?: AbortSignal): Promise<HankEvidence> {
    return (await this.api.get<HankEvidence>(`/hank/trace/${kind}/${encodeURIComponent(value)}`, { signal })).data;
  }
  async getHankWorkQueue(state?: HankWorkState, signal?: AbortSignal): Promise<HankWorkQueue> {
    return (await this.api.get<HankWorkQueue>('/hank/work-queue', { params: { state }, signal })).data;
  }
  async getHankHandoffs(
    params?: {
      direction?: 'all' | 'sent' | 'received';
      status?: HankHandoff['status'];
      limit?: number;
      before_id?: number;
    },
    signal?: AbortSignal
  ): Promise<HankHandoffList> {
    return (await this.api.get<HankHandoffList>('/hank/handoffs', { params, signal })).data;
  }
  async getHankHandoff(id: number, signal?: AbortSignal): Promise<HankHandoff> {
    return (await this.api.get<HankHandoff>(`/hank/handoffs/${id}`, { signal })).data;
  }
  async getHankHandoffPeople(
    q?: string,
    signal?: AbortSignal
  ): Promise<{ people: Array<{ id: number; name: string; role: string }> }> {
    return (await this.api.get('/hank/handoff-people', { params: { q }, signal })).data;
  }
  async createHankHandoff(body: HankHandoffCreate, signal?: AbortSignal): Promise<HankHandoff> {
    return (await this.api.post<HankHandoff>('/hank/handoffs', body, { signal })).data;
  }
  async commandHankHandoff(
    id: number,
    action: 'acknowledge' | 'complete' | 'cancel',
    body: HankTaskCommand,
    signal?: AbortSignal
  ): Promise<HankHandoff> {
    return (await this.api.post<HankHandoff>(`/hank/handoffs/${id}/${action}`, body, { signal })).data;
  }
  async attachHankHandoffPhoto(id: number, body: FormData, signal?: AbortSignal): Promise<HankHandoff> {
    return (
      await this.api.post<HankHandoff>(`/hank/handoffs/${id}/attachments`, body, {
        signal,
        headers: { 'Content-Type': 'multipart/form-data' },
      })
    ).data;
  }
  async getHankHandoffPhoto(id: number, attachmentId: string, signal?: AbortSignal): Promise<Blob> {
    return (
      await this.api.get<Blob>(`/hank/handoffs/${id}/attachments/${encodeURIComponent(attachmentId)}`, {
        signal,
        responseType: 'blob',
      })
    ).data;
  }
  async getHankRoutines(signal?: AbortSignal): Promise<{
    routines: HankRoutine[];
    templates: HankRoutineValues[];
    can_manage: boolean;
    can_approve: boolean;
    truncated?: boolean;
  }> {
    return (await this.api.get('/hank/routines', { signal })).data;
  }
  async getHankRoutine(id: number, signal?: AbortSignal): Promise<HankRoutine> {
    return (await this.api.get<HankRoutine>(`/hank/routines/${id}`, { signal })).data;
  }
  async createHankRoutine(
    body: HankRoutineValues & { expected_company_id: number; request_key: string },
    signal?: AbortSignal
  ): Promise<HankRoutine> {
    return (await this.api.post<HankRoutine>('/hank/routines', body, { signal })).data;
  }
  async updateHankRoutine(
    id: number,
    body: HankRoutineValues & HankTaskCommand,
    signal?: AbortSignal
  ): Promise<HankRoutine> {
    return (await this.api.put<HankRoutine>(`/hank/routines/${id}`, body, { signal })).data;
  }
  async commandHankRoutine(
    id: number,
    action: 'approve' | 'archive',
    body: HankTaskCommand,
    signal?: AbortSignal
  ): Promise<HankRoutine> {
    return (await this.api.post<HankRoutine>(`/hank/routines/${id}/${action}`, body, { signal })).data;
  }
  async getHankRoutineRuns(
    params?: { limit?: number; before_id?: number },
    signal?: AbortSignal
  ): Promise<{ runs: HankRoutineRun[]; has_more: boolean; next_before_id: number | null }> {
    return (await this.api.get('/hank/routine-runs', { params, signal })).data;
  }
  async getHankRoutineRun(id: number, signal?: AbortSignal): Promise<HankRoutineRun> {
    return (await this.api.get<HankRoutineRun>(`/hank/routine-runs/${id}`, { signal })).data;
  }
  async startHankRoutine(
    id: number,
    body: HankTaskCommand & { request_key: string; work_order_id?: number; purchase_order_id?: number },
    signal?: AbortSignal
  ): Promise<HankRoutineRun> {
    return (await this.api.post<HankRoutineRun>(`/hank/routines/${id}/start`, body, { signal })).data;
  }
  async advanceHankRoutine(id: number, body: HankRoutineAdvance, signal?: AbortSignal): Promise<HankRoutineRun> {
    return (await this.api.post<HankRoutineRun>(`/hank/routine-runs/${id}/advance`, body, { signal })).data;
  }
  async cancelHankRoutineRun(id: number, body: HankTaskCommand, signal?: AbortSignal): Promise<HankRoutineRun> {
    return (await this.api.post<HankRoutineRun>(`/hank/routine-runs/${id}/cancel`, body, { signal })).data;
  }
  async createHankIntake(body: FormData, signal?: AbortSignal): Promise<HankIntakeBatch> {
    return (
      await this.api.post<HankIntakeBatch>('/hank/intake', body, {
        signal,
        headers: { 'Content-Type': 'multipart/form-data' },
      })
    ).data;
  }
  async getHankIntakes(
    params?: { limit?: number; before_id?: number },
    signal?: AbortSignal
  ): Promise<HankIntakeBatchList> {
    return (await this.api.get<HankIntakeBatchList>('/hank/intake', { params, signal })).data;
  }
  async getHankIntake(id: number, signal?: AbortSignal): Promise<HankIntakeBatch> {
    return (await this.api.get<HankIntakeBatch>(`/hank/intake/${id}`, { signal })).data;
  }
  async getHankIntakeFile(id: number, signal?: AbortSignal): Promise<HankIntakeFile> {
    return (await this.api.get<HankIntakeFile>(`/hank/intake/files/${id}`, { signal })).data;
  }
  async getHankIntakePurchaseOrderDraft(id: number, signal?: AbortSignal): Promise<HankIntakePurchaseOrderDraft> {
    return (
      await this.api.get<HankIntakePurchaseOrderDraft>(`/hank/intake/files/${id}/purchase-order-draft`, { signal })
    ).data;
  }

  async getHankIntakeSourcePreview(id: number, signal?: AbortSignal): Promise<HankSourcePreview> {
    return (await this.api.get<HankSourcePreview>(`/hank/intake/files/${id}/source-preview`, { signal })).data;
  }

  async getHankIntakeReceivingDraft(
    id: number,
    purchaseOrderId?: number,
    signal?: AbortSignal
  ): Promise<HankIntakeReceivingDraft> {
    return (
      await this.api.get<HankIntakeReceivingDraft>(`/hank/intake/files/${id}/receiving-draft`, {
        params: { purchase_order_id: purchaseOrderId },
        signal,
      })
    ).data;
  }
  async getHankIntakeSource(id: number, signal?: AbortSignal): Promise<Blob> {
    return (await this.api.get<Blob>(`/hank/intake/files/${id}/source`, { signal, responseType: 'blob' })).data;
  }
  async planHankIntake(
    id: number,
    body: HankTaskCommand & { plan: HankIntakePlan },
    signal?: AbortSignal
  ): Promise<HankIntakeFile> {
    return (await this.api.post<HankIntakeFile>(`/hank/intake/files/${id}/plan`, body, { signal })).data;
  }
  async commandHankIntake(
    id: number,
    action: 'execute' | 'retry' | 'cancel',
    body: HankTaskCommand,
    signal?: AbortSignal
  ): Promise<HankIntakeFile> {
    return (await this.api.post<HankIntakeFile>(`/hank/intake/files/${id}/${action}`, body, { signal })).data;
  }

  /** Hank chat — non-streaming variant (single JSON response). */
  async copilotChat(request: CopilotChatRequest): Promise<CopilotChatResponse> {
    const response = await this.api.post<CopilotChatResponse>('/copilot/chat', request, {
      params: { stream: false },
    });
    return response.data;
  }

  /**
   * Hank chat — streaming variant (Server-Sent Events over fetch).
   *
   * Axios cannot stream response bodies in the browser, so this uses fetch
   * against the same base URL with the same Authorization header the axios
   * client carries. Because fetch bypasses the axios interceptors, this method
   * mirrors their auth behavior itself: a proactive refresh when the access
   * token is near expiry, and on a 401 response one refresh + one retry.
   * Frames are `data: <json>` SSE events; handlers fire per event and the
   * final payload is also returned. Throws on transport/HTTP errors and when
   * the stream ends with an in-band `error` frame.
   */
  async copilotChatStream(
    request: CopilotChatRequest,
    handlers: CopilotStreamHandlers = {},
    signal?: AbortSignal
  ): Promise<CopilotChatResponse> {
    const baseURL = this.api.defaults.baseURL || API_BASE_URL;

    // Mirror the axios request interceptor: refresh proactively when the token
    // expires within 60 seconds, so long streams don't start with a dying token.
    if (this.tokenExpiresAt && Date.now() >= this.tokenExpiresAt - 60000 && this.refreshToken) {
      try {
        await this.ensureFreshAccessToken();
      } catch {
        // Refresh failed — fall through; the request below will 401 and surface the error.
      }
    }

    const doFetch = () => {
      const headers: Record<string, string> = {
        'Content-Type': 'application/json',
        'X-Requested-With': 'XMLHttpRequest',
        Accept: 'text/event-stream',
      };
      if (this.token) {
        headers['Authorization'] = `Bearer ${this.token}`;
      }
      return fetch(`${baseURL}/copilot/chat?stream=true`, {
        method: 'POST',
        headers,
        body: JSON.stringify(request),
        signal,
      });
    };

    let response = await doFetch();
    if (response.status === 401 && this.refreshToken) {
      // Mirror the axios response interceptor: one refresh, one retry.
      await this.refreshAccessToken();
      response = await doFetch();
    }
    if (!response.ok || !response.body) {
      throw new Error(`Hank request failed (${response.status})`);
    }

    const reader = response.body.getReader();
    const decoder = new TextDecoder();
    let buffer = '';
    const state: { final: CopilotChatResponse | null; error: string | null } = { final: null, error: null };

    const handleFrame = (frame: string) => {
      const line = frame.trim();
      if (!line.startsWith('data:')) return;
      let event: CopilotStreamEvent;
      try {
        event = JSON.parse(line.slice(5).trim()) as CopilotStreamEvent;
      } catch {
        return; // skip malformed frame
      }
      if (event.type === 'tool_use') {
        handlers.onToolUse?.(event.tool, event.summary);
      } else if (event.type === 'delta') {
        handlers.onDelta?.(event.text);
      } else if (event.type === 'final') {
        state.final = {
          answer: event.answer,
          references: event.references,
          tool_trace: event.tool_trace,
          interaction_id: event.interaction_id,
          rounds: event.rounds,
          truncated: event.truncated,
        };
        handlers.onFinal?.(state.final);
      } else if (event.type === 'error') {
        state.error = event.message;
        handlers.onError?.(event.message);
      }
    };

    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      let separatorIndex = buffer.indexOf('\n\n');
      while (separatorIndex >= 0) {
        handleFrame(buffer.slice(0, separatorIndex));
        buffer = buffer.slice(separatorIndex + 2);
        separatorIndex = buffer.indexOf('\n\n');
      }
    }
    if (buffer.trim()) {
      handleFrame(buffer);
    }

    if (state.error) {
      throw new Error(state.error);
    }
    if (!state.final) {
      throw new Error('Hank stream ended without a final answer');
    }
    return state.final;
  }

  async recordAIEvent(data: AIInteractionEventInput) {
    const response = await this.api.post('/ai/events', data);
    return response.data;
  }

  async getAIRecommendations(params?: {
    status?: AIRecommendationStatus;
    source_module?: string;
    target_entity_type?: string;
    target_entity_id?: number;
    limit?: number;
  }): Promise<AIRecommendation[]> {
    const response = await this.api.get<AIRecommendation[]>('/ai/recommendations', { params });
    return response.data;
  }

  async createAIRecommendation(data: AIRecommendationInput): Promise<AIRecommendation> {
    const response = await this.api.post<AIRecommendation>('/ai/recommendations', data);
    return response.data;
  }

  /**
   * Record-only Accept ("Accept" on a suggest-only card, "Mark handled" on an action
   * card). Nothing in the ERP changes; the server refuses `apply` here (422), so it is
   * never sent. The single door that runs an action is applyAIRecommendation.
   */
  async acceptAIRecommendation(id: number, reason?: string): Promise<AIRecommendationApplyResult> {
    const response = await this.api.post<AIRecommendationApplyResult>(`/ai/recommendations/${id}/accept`, {
      reason,
    });
    return response.data;
  }

  /**
   * Accept & apply: the ONLY way an AI recommendation changes ERP records, and only on
   * a person's click. `expectedFingerprint` is the list row's `apply_action.fingerprint`;
   * the server answers 409 if the plan changed since the person loaded it, and 403/409
   * for every other refusal, leaving the card pending. Server-gated: never optimistic.
   */
  async applyAIRecommendation(
    id: number,
    expectedFingerprint: string,
    reason?: string
  ): Promise<AIRecommendationApplyResult> {
    const response = await this.api.post<AIRecommendationApplyResult>(`/ai/recommendations/${id}/apply`, {
      reason,
      expected_fingerprint: expectedFingerprint,
    });
    return response.data;
  }

  async dismissAIRecommendation(id: number, reason?: string): Promise<AIRecommendation> {
    const response = await this.api.post<AIRecommendation>(`/ai/recommendations/${id}/dismiss`, { reason });
    return response.data;
  }

  async snoozeAIRecommendation(id: number, days: number, reason?: string): Promise<AIRecommendation> {
    const response = await this.api.post<AIRecommendation>(`/ai/recommendations/${id}/snooze`, { days, reason });
    return response.data;
  }

  async sendAIRecommendationFeedback(id: number, data: AIRecommendationFeedbackInput) {
    const response = await this.api.post(`/ai/recommendations/${id}/feedback`, data);
    return response.data;
  }

  async recordAIOutcome(data: AIOutcomeInput) {
    const response = await this.api.post('/ai/outcomes', data);
    return response.data;
  }

  async getDashboard() {
    const response = await this.api.get('/shop-floor/dashboard');
    return response.data;
  }

  /**
   * Get dashboard data with ETag-based caching.
   * Returns cached data on 304 Not Modified, reducing bandwidth by ~75%.
   */
  async getDashboardWithCache(): Promise<{ data: any; fromCache: boolean; changed: boolean; stale?: boolean }> {
    return this.fetchWithCache('/shop-floor/dashboard');
  }

  async getActiveUsers() {
    const response = await this.api.get('/shop-floor/active-users');
    return response.data;
  }

  /**
   * Shop-floor wallboard snapshot for a signed-in user (`GET /shop-floor/wallboard`).
   * Read-only and side-effect free on the server; customer names are redacted unless
   * the caller's role may see them. The TV board itself uses `services/wallboardClient`
   * (display tokens must never enter this client's auth state) — this method is for
   * office surfaces such as the dashboard's opt-in widgets.
   */
  async getWallboard(): Promise<import('../types/wallboard').WallboardResponse> {
    return (await this.api.get('/shop-floor/wallboard')).data;
  }

  // Simplified Shop Floor Operations
  async getShopFloorOperations(params?: {
    work_center_id?: number;
    status?: string;
    search?: string;
    due_today?: boolean;
  }) {
    const response = await this.api.get('/shop-floor/operations', { params });
    return response.data;
  }

  async startOperation(operationId: number) {
    const response = await this.api.put(`/shop-floor/operations/${operationId}/start`);
    this.invalidateDashboardCache();
    return response.data;
  }

  // Owner ruling 1: a CLOSE verb. It books the good the floor already recorded and is
  // refused 409 (nothing written) while the count is short — floor clients send no
  // quantity_complete, only scrap declared at the close (with a reason) when covering one.
  async completeOperation(operationId: number, data: ShopFloorCompleteOperationRequest = {}) {
    const response = await this.api.post(`/shop-floor/operations/${operationId}/complete`, data);
    this.invalidateDashboardCache();
    return response.data;
  }

  async reportOperationProduction(
    operationId: number,
    data: {
      request_id?: string;
      quantity_complete_delta?: number;
      quantity_scrapped_delta?: number;
      notes?: string;
      scrap_reason?: string;
      scrap_reason_code_id?: number;
      source?: string;
    }
  ) {
    // A connection that stops responding must leave Saving. The caller keeps
    // this exact request_id/body and treats timeout as unconfirmed, so an
    // explicit receipt retry can safely discover whether the save committed.
    const response = await this.api.post(`/shop-floor/operations/${operationId}/production`, data, { timeout: 20000 });
    this.invalidateDashboardCache();
    return response.data;
  }

  // Operator self-service over-count correction: walk back good-count quantity the
  // caller OVER-reported on an operation they are actively working, BEFORE it is
  // complete. Inverse of reportOperationProduction — a miscount fix, NOT a scrap move.
  // The server enforces every safety rule (must be clocked in, delta ≤ own recorded
  // qty, op/WO not complete); the UI stays non-optimistic and surfaces `detail` verbatim.
  async reduceOperationProduction(
    operationId: number,
    data: { quantity_delta: number; reason: string; notes?: string; source?: string }
  ) {
    const response = await this.api.post(`/shop-floor/operations/${operationId}/reduce-production`, data, {
      timeout: 20000,
    });
    this.invalidateDashboardCache();
    return response.data;
  }

  async getOperationDetails(operationId: number) {
    const response = await this.api.get(`/shop-floor/operations/${operationId}`);
    return response.data;
  }

  /**
   * In-process inspection sign-off — the ONLY writer of `inspection_complete`.
   * ADMIN/MANAGER/SUPERVISOR/QUALITY, a person only (a standing API token is 403),
   * and its audit row is required evidence (503, nothing signed, when it cannot be
   * written). Server-gated, so callers stay NON-optimistic: show "Inspected" only
   * after this resolves, then re-read.
   */
  async signOffOperationInspection(
    operationId: number,
    data: OperationInspectionRequest = {}
  ): Promise<OperationInspectionResponse> {
    const response = await this.api.post<OperationInspectionResponse>(
      `/shop-floor/operations/${operationId}/inspection`,
      data
    );
    this.invalidateDashboardCache();
    return response.data;
  }

  async holdOperation(
    operationId: number,
    data?: { category?: string; severity?: string; note?: string; source?: string }
  ) {
    // Body is optional and backward-compatible: when present the backend also
    // records a WorkOrderBlocker (category/severity/note) alongside the hold.
    const response = await this.api.put(`/shop-floor/operations/${operationId}/hold`, data);
    this.invalidateDashboardCache();
    return response.data;
  }

  /**
   * Lifts an ON_HOLD operation. Refuses 400 "Operation is not on hold"
   * otherwise, so callers stay NON-optimistic.
   *
   * The response carries `open_blockers` — the blockers this resume did NOT
   * resolve. Resume and blocker resolution are decoupled on purpose; surface
   * that list rather than discarding it, or a still-open quality stop reads as
   * cleared. Mirrors holdOperation in invalidating the dashboard cache: the
   * operation's status just changed.
   */
  async resumeOperation(operationId: number): Promise<ResumeOperationResult> {
    const response = await this.api.put(`/shop-floor/operations/${operationId}/resume`);
    this.invalidateDashboardCache();
    return response.data as ResumeOperationResult;
  }

  // MRP (Material Requirements Planning)
  async getMRPRuns(params?: { skip?: number; limit?: number }) {
    const response = await this.api.get('/mrp/runs', { params });
    return response.data;
  }

  async runMRP(data: { planning_horizon_days?: number; include_safety_stock?: boolean; include_allocated?: boolean }) {
    const response = await this.api.post('/mrp/runs', data);
    return response.data;
  }

  async getMRPRun(id: number) {
    const response = await this.api.get(`/mrp/runs/${id}`);
    return response.data;
  }

  async getMRPActions(runId: number, params?: { action_type?: string; unprocessed_only?: boolean }) {
    const response = await this.api.get(`/mrp/runs/${runId}/actions`, { params });
    return response.data;
  }

  async getMRPShortages() {
    const response = await this.api.get('/mrp/shortages');
    return response.data;
  }

  async processMRPAction(actionId: number, notes?: string) {
    const response = await this.api.post(`/mrp/actions/${actionId}/process`, null, { params: { notes } });
    return response.data;
  }

  // Custom Fields
  async getCustomFieldDefinitions(entityType?: string) {
    const params: any = { active_only: true };
    if (entityType) params.entity_type = entityType;
    const response = await this.api.get('/custom-fields/definitions', { params });
    return response.data;
  }

  async createCustomFieldDefinition(data: any) {
    const response = await this.api.post('/custom-fields/definitions', data);
    return response.data;
  }

  async updateCustomFieldDefinition(id: number, data: any) {
    const response = await this.api.put(`/custom-fields/definitions/${id}`, data);
    return response.data;
  }

  async deleteCustomFieldDefinition(id: number) {
    const response = await this.api.delete(`/custom-fields/definitions/${id}`);
    return response.data;
  }

  async getEntityCustomFields(entityType: string, entityId: number) {
    const response = await this.api.get(`/custom-fields/values/${entityType}/${entityId}`);
    return response.data;
  }

  async setCustomFieldValue(entityType: string, entityId: number, fieldKey: string, value: any) {
    const response = await this.api.post(`/custom-fields/values/${entityType}/${entityId}`, {
      field_key: fieldKey,
      value,
    });
    return response.data;
  }

  async setBulkCustomFields(entityType: string, entityId: number, values: Record<string, any>) {
    const response = await this.api.post('/custom-fields/values/bulk', {
      entity_type: entityType,
      entity_id: entityId,
      values,
    });
    return response.data;
  }

  // Routing
  async getRoutings(params?: {
    part_id?: number;
    status?: string;
    active_only?: boolean;
    include_bom_components?: boolean;
    skip?: number;
    limit?: number;
  }) {
    if (params?.limit) {
      const response = await this.api.get('/routing/', { params });
      return response.data;
    }

    const pageSize = 500;
    const allRoutings: any[] = [];
    let skip = params?.skip ?? 0;

    while (true) {
      const response = await this.api.get('/routing/', {
        params: { ...params, skip, limit: pageSize },
      });
      allRoutings.push(...response.data);
      if (response.data.length < pageSize) break;
      skip += pageSize;
    }

    return allRoutings;
  }

  async getRouting(id: number) {
    const response = await this.api.get(`/routing/${id}`);
    return response.data;
  }

  async getRoutingByPart(partId: number) {
    const response = await this.api.get(`/routing/by-part/${partId}`);
    return response.data;
  }

  /**
   * The operations `POST /work-orders` would copy from the part's released routing.
   * Each row carries `routing_operation_id` (send it back on the supplied operation so
   * the step keeps its process sheet) and the attached sheet. Pure read.
   */
  async previewWorkOrderOperations(partId: number, quantity: number = 1): Promise<WorkOrderOperationsPreview> {
    const response = await this.api.get<WorkOrderOperationsPreview>(`/work-orders/preview-operations/${partId}`, {
      params: { quantity },
    });
    return response.data;
  }

  /**
   * Quality's worklist: live work orders whose part's released routing carries process
   * sheets but whose operations hold no snapshotted step. ADMIN/MANAGER/QUALITY. Pure read.
   */
  async getProcessSheetGaps(limit: number = 200): Promise<WorkOrderProcessSheetGapResponse> {
    const response = await this.api.get<WorkOrderProcessSheetGapResponse>('/work-orders/process-sheet-gaps', {
      params: { limit },
    });
    return response.data;
  }

  async createRouting(data: { part_id: number; revision?: string; description?: string }) {
    const response = await this.api.post('/routing/', data);
    return response.data;
  }

  async updateRouting(id: number, data: any) {
    const response = await this.api.put(`/routing/${id}`, data);
    return response.data;
  }

  async releaseRouting(id: number) {
    const response = await this.api.post(`/routing/${id}/release`);
    return response.data;
  }

  async deleteRouting(id: number) {
    const response = await this.api.delete(`/routing/${id}`);
    return response.data;
  }

  async addRoutingOperation(routingId: number, data: any) {
    const response = await this.api.post(`/routing/${routingId}/operations`, data);
    return response.data;
  }

  async updateRoutingOperation(routingId: number, operationId: number, data: any) {
    const response = await this.api.put(`/routing/${routingId}/operations/${operationId}`, data);
    return response.data;
  }

  async deleteRoutingOperation(routingId: number, operationId: number) {
    const response = await this.api.delete(`/routing/${routingId}/operations/${operationId}`);
    return response.data;
  }

  async generateRoutingFromDrawing(file: File, partId: number) {
    const formData = new FormData();
    formData.append('file', file);
    formData.append('part_id', partId.toString());
    const response = await this.api.post('/routing/generate-from-drawing', formData, {
      headers: { 'Content-Type': 'multipart/form-data' },
      timeout: 60000,
    });
    return response.data;
  }

  async createRoutingFromGeneration(data: {
    part_id: number;
    generation_session_id?: number;
    revision?: string;
    description?: string;
    operations: any[];
  }) {
    const response = await this.api.post('/routing/create-from-generation', data);
    return response.data;
  }

  // --- Process Sheets (engineering library) --------------------------------
  // Mirrors backend/app/api/endpoints/process_sheets.py. Draft-only writes 409
  // on released/obsolete sheets; release/obsolete/new-revision are the
  // lifecycle transitions. Attach-to-routing flows through the existing
  // routing operation create/update payloads (`process_sheet_id`).

  async getProcessSheets(params?: ProcessSheetListParams): Promise<ProcessSheetListItem[]> {
    const response = await this.api.get('/process-sheets/', { params });
    return response.data;
  }

  async getProcessSheet(id: number): Promise<ProcessSheet> {
    const response = await this.api.get(`/process-sheets/${id}`);
    return response.data;
  }

  async createProcessSheet(data: ProcessSheetCreateInput): Promise<ProcessSheet> {
    const response = await this.api.post('/process-sheets/', data);
    return response.data;
  }

  async updateProcessSheet(id: number, data: ProcessSheetUpdateInput): Promise<ProcessSheet> {
    const response = await this.api.patch(`/process-sheets/${id}`, data);
    return response.data;
  }

  async deleteProcessSheet(id: number): Promise<{ message: string }> {
    const response = await this.api.delete(`/process-sheets/${id}`);
    return response.data;
  }

  async releaseProcessSheet(id: number): Promise<ProcessSheet> {
    const response = await this.api.post(`/process-sheets/${id}/release`);
    return response.data;
  }

  async obsoleteProcessSheet(id: number): Promise<ProcessSheet> {
    const response = await this.api.post(`/process-sheets/${id}/obsolete`);
    return response.data;
  }

  async newProcessSheetRevision(id: number): Promise<ProcessSheet> {
    const response = await this.api.post(`/process-sheets/${id}/new-revision`);
    return response.data;
  }

  async addProcessSheetStep(sheetId: number, data: ProcessSheetStepInput): Promise<ProcessSheetStep> {
    const response = await this.api.post(`/process-sheets/${sheetId}/steps`, data);
    return response.data;
  }

  async updateProcessSheetStep(
    sheetId: number,
    stepId: number,
    data: Partial<ProcessSheetStepInput>
  ): Promise<ProcessSheetStep> {
    const response = await this.api.patch(`/process-sheets/${sheetId}/steps/${stepId}`, data);
    return response.data;
  }

  async deleteProcessSheetStep(sheetId: number, stepId: number): Promise<{ message: string }> {
    const response = await this.api.delete(`/process-sheets/${sheetId}/steps/${stepId}`);
    return response.data;
  }

  // --- Process Sheets capture (shop-floor step endpoints) -------------------
  // Mirrors the /shop-floor/operations/{id}/steps* endpoints. Records are
  // append-only evidence: send exactly ONE type-shaped value field (plus
  // serial_number on serialized WOs). `source` is an optional telemetry hint
  // (the OperatorKiosk sends "kiosk", exactly like clock-in); requires_gauge
  // measurement steps carry the scanned `equipment_code`. Corrections
  // supersede, never mutate.

  async getOperationSteps(operationId: number): Promise<OperationStepsView> {
    const response = await this.api.get(`/shop-floor/operations/${operationId}/steps`);
    return response.data;
  }

  async recordOperationStep(
    operationId: number,
    stepId: number,
    data: OperationStepRecordInput
  ): Promise<OperationStepRecord> {
    const response = await this.api.post(`/shop-floor/operations/${operationId}/steps/${stepId}/records`, data);
    return response.data;
  }

  async supersedeOperationStepRecord(
    operationId: number,
    stepId: number,
    recordId: number,
    data: OperationStepSupersedeInput
  ): Promise<OperationStepRecord> {
    const response = await this.api.post(
      `/shop-floor/operations/${operationId}/steps/${stepId}/records/${recordId}/supersede`,
      data
    );
    return response.data;
  }

  /**
   * PHOTO/FILE evidence upload — the in-fence step attachment endpoint, NEVER
   * /documents/upload (kiosk-scoped tokens 403 there). Two-step contract:
   * upload first, then create the record with the returned document_id as
   * attachment_document_id.
   */
  async uploadOperationStepAttachment(operationId: number, stepId: number, file: File): Promise<StepAttachmentResult> {
    const formData = new FormData();
    formData.append('file', file);
    const response = await this.api.post(`/shop-floor/operations/${operationId}/steps/${stepId}/attachment`, formData, {
      headers: { 'Content-Type': 'multipart/form-data' },
    });
    return response.data;
  }

  /**
   * One-tap OOT escape hatch (PR 4): atomically files an IN_PROCESS NCR +
   * QUALITY_HOLD blocker, flips the operation ON_HOLD, and closes open time
   * entries. The refused measurement goes on the NCR — it is NEVER stored as a
   * step record. Server-gated and non-optimistic by design.
   */
  async raiseStepQualityHold(operationId: number, stepId: number, data: QualityHoldInput): Promise<QualityHoldResult> {
    const response = await this.api.post(`/shop-floor/operations/${operationId}/steps/${stepId}/quality-hold`, data);
    return response.data;
  }

  // Quality Management
  async getNCRs(params?: { status?: string; part_id?: number }) {
    const rows: any[] = [];
    for (let skip = 0; ; skip += 500) {
      const response = await this.api.get('/quality/ncr', { params: { ...params, skip, limit: 500 } });
      rows.push(...response.data);
      if (response.data.length < 500) return rows;
    }
  }

  async getNCR(id: number) {
    return (await this.api.get(`/quality/ncr/${id}`)).data;
  }

  async createNCR(data: any) {
    const response = await this.api.post('/quality/ncr', data);
    return response.data;
  }

  async updateNCR(id: number, data: any) {
    const response = await this.api.put(`/quality/ncr/${id}`, data);
    return response.data;
  }

  // Void (soft-delete) an NCR. The reason is REQUIRED and rides in the DELETE
  // body (recorded on the tamper-evident audit trail). Server-gated: 400 (with
  // actionable detail) when the NCR is blocking work order(s) — show verbatim.
  async voidNCR(id: number, reason: string): Promise<{ message: string; can_restore: boolean }> {
    const response = await this.api.delete(`/quality/ncr/${id}`, { data: { reason } });
    return response.data;
  }

  async restoreNCR(id: number) {
    const response = await this.api.post(`/quality/ncr/${id}/restore`);
    return response.data;
  }

  /**
   * Record an NCR's re-verification of reworked / repaired product (Admin / Manager /
   * Quality). The server stamps who and when and returns the updated NCR; re-recording
   * overwrites the last one. Server-gated (closed NCR or a disposition other than rework /
   * repair 409, API token 403), so callers stay non-optimistic.
   */
  async recordNcrReverification(
    ncrId: number,
    data: import('../types/quality').NCRReverificationRequest
  ): Promise<import('../types/quality').NCRRecord> {
    const response = await this.api.post(`/quality/ncr/${ncrId}/reverification`, data);
    return response.data;
  }

  async getCARs(params?: { status?: string }) {
    const rows: any[] = [];
    for (let skip = 0; ; skip += 500) {
      const response = await this.api.get('/quality/car', { params: { ...params, skip, limit: 500 } });
      rows.push(...response.data);
      if (response.data.length < 500) return rows;
    }
  }

  async getCAR(id: number) {
    return (await this.api.get(`/quality/car/${id}`)).data;
  }

  async createCAR(data: any) {
    const response = await this.api.post('/quality/car', data);
    return response.data;
  }

  async updateCAR(id: number, data: any) {
    const response = await this.api.put(`/quality/car/${id}`, data);
    return response.data;
  }

  /**
   * Record the CAR form's Quality Manager approval (Admin / Manager / Quality).
   * The server stamps the approver and time; nothing is sent. Server-gated (VOID or
   * already-approved 409, API token 403), so callers stay non-optimistic.
   */
  async approveCARQuality(id: number): Promise<import('../types/quality').CARRecord> {
    const response = await this.api.post(`/quality/car/${id}/quality-approval`);
    return response.data;
  }

  /**
   * Record a CAR's effectiveness verification (Admin / Manager / Quality). The evidence is
   * saved as `effectiveness_check`; the server stamps who and when, and `not_effective`
   * returns the CAR to Corrective Action. Server-gated (not in Verification 409, API token
   * 403), so callers stay non-optimistic and show the returned record.
   */
  async recordCarEffectiveness(
    carId: number,
    data: import('../types/quality').CAREffectivenessRequest
  ): Promise<import('../types/quality').CARRecord> {
    const response = await this.api.post(`/quality/car/${carId}/effectiveness`, data);
    return response.data;
  }

  /**
   * The printable CAR (form layout) as an object URL — mirrors
   * fetchLaserNestDocument: the route needs the JWT, so a bare `src` would not
   * authenticate. The caller revokes the URL.
   */
  async fetchCARPdf(id: number): Promise<string> {
    const response = await this.api.get(`/quality/car/${id}/pdf`, { responseType: 'blob' });
    return window.URL.createObjectURL(new Blob([response.data], { type: 'application/pdf' }));
  }

  async getFAIs(params?: { status?: string; part_id?: number }) {
    const rows: any[] = [];
    for (let skip = 0; ; skip += 500) {
      const response = await this.api.get('/quality/fai', { params: { ...params, skip, limit: 500 } });
      rows.push(...response.data);
      if (response.data.length < 500) return rows;
    }
  }

  async getFAI(id: number) {
    const response = await this.api.get(`/quality/fai/${id}`);
    return response.data;
  }

  /**
   * AS9102 accelerator (PR 4): pre-fill FAI characteristics from the linked
   * WO's conforming measurement step records. Desktop only (kiosk tokens are
   * fenced out of /quality). Non-optimistic — the caller refreshes the FAI
   * from the response summary.
   */
  async prefillFAIFromSteps(faiId: number): Promise<FAIPrefillResult> {
    const response = await this.api.post(`/quality/fai/${faiId}/prefill-from-steps`);
    return response.data;
  }

  async createFAI(data: any) {
    const response = await this.api.post('/quality/fai', data);
    return response.data;
  }

  async updateFAI(id: number, data: import('../types/quality').FAIUpdatePayload) {
    const response = await this.api.put(`/quality/fai/${id}`, data);
    return response.data;
  }

  /**
   * Record the customer's approval of a dispositioned FAI (Admin / Manager / Quality).
   * Omit the date for today (Central). Server-gated: an undispositioned or FAILED FAI
   * and a second recording are 409, so callers stay non-optimistic.
   */
  async recordFAICustomerApproval(
    id: number,
    data: { customer_approval_date?: string } = {}
  ): Promise<import('../types/quality').FAIRecord> {
    const response = await this.api.post(`/quality/fai/${id}/customer-approval`, data);
    return response.data;
  }

  async addFAICharacteristic(
    faiId: number,
    data: import('../types/quality').FAICharacteristicCreate
  ): Promise<import('../types/quality').FAICharacteristic> {
    const response = await this.api.post(`/quality/fai/${faiId}/characteristics`, data);
    return response.data;
  }

  async updateFAICharacteristic(
    faiId: number,
    charId: number,
    data: import('../types/quality').FAICharacteristicUpdate
  ): Promise<import('../types/quality').FAICharacteristic> {
    const response = await this.api.put(`/quality/fai/${faiId}/characteristics/${charId}`, data);
    return response.data;
  }

  async deleteFAICharacteristic(faiId: number, charId: number): Promise<{ message: string }> {
    const response = await this.api.delete(`/quality/fai/${faiId}/characteristics/${charId}`);
    return response.data;
  }

  /**
   * One page of the FAI log of record, newest first. Offset-paged with no total:
   * ask for one row more than a page to learn whether another page exists.
   */
  async getFAILog(
    params: import('../types/quality').FAILogParams = {}
  ): Promise<import('../types/quality').FAILogRow[]> {
    const response = await this.api.get('/quality/fai/log', { params });
    return response.data;
  }

  /** The FAI log as a file (ADMIN / MANAGER; the export is audited server-side). */
  async exportFAILog(
    params: import('../types/quality').FAILogFilters & { format?: 'csv' | 'xlsx' } = {}
  ): Promise<{ blob: Blob; filename: string }> {
    const format = params.format ?? 'xlsx';
    const response = await this.api.get('/exports/fai/export', {
      params: { ...params, format },
      responseType: 'blob',
    });
    const disposition: string | undefined = response.headers?.['content-disposition'];
    const match = disposition?.match(/filename="?([^";]+)"?/i);
    return { blob: response.data, filename: match?.[1] || `fai_log.${format}` };
  }

  async getQualitySummary() {
    const response = await this.api.get('/quality/summary');
    return response.data;
  }

  async getStockPieceSources(
    params: { page?: number; per_page?: number; q?: string; inventory_item_id?: number },
    signal?: AbortSignal
  ): Promise<import('../types/stockPiece').StockPiecePage<import('../types/stockPiece').StockPieceSource>> {
    return (await this.api.get('/inventory/stock-piece-sources', { params, signal })).data;
  }

  async getStockPieces(
    page = 1,
    signal?: AbortSignal
  ): Promise<import('../types/stockPiece').StockPiecePage<import('../types/stockPiece').StockPieceSummary>> {
    return (await this.api.get('/inventory/stock-pieces', { params: { page, per_page: 20 }, signal })).data;
  }

  async getStockPieceHistory(
    pieceId: number,
    page = 1,
    signal?: AbortSignal
  ): Promise<import('../types/stockPiece').StockPiecePage<import('../types/stockPiece').StockPieceSummary>> {
    return (
      await this.api.get(`/inventory/stock-pieces/${pieceId}/observations`, { params: { page, per_page: 20 }, signal })
    ).data;
  }

  async getStockPieceObservation(
    pieceId: number,
    observation: number,
    signal?: AbortSignal
  ): Promise<import('../types/stockPiece').StockPieceDetail> {
    return (await this.api.get(`/inventory/stock-pieces/${pieceId}/observations/${observation}`, { signal })).data;
  }

  async createStockPiece(
    request: import('../types/stockPiece').CreateStockPiece,
    signal?: AbortSignal
  ): Promise<import('../types/stockPiece').StockPieceDetail> {
    return (await this.api.post('/inventory/stock-pieces', request, { signal })).data;
  }

  async appendStockPieceObservation(
    pieceId: number,
    request: import('../types/stockPiece').AppendStockPieceObservation,
    signal?: AbortSignal
  ): Promise<import('../types/stockPiece').StockPieceDetail> {
    return (await this.api.post(`/inventory/stock-pieces/${pieceId}/observations`, request, { signal })).data;
  }

  // Inventory
  //
  // Each row carries `ownership` / `owner_customer_id` / `owner_vendor_id` and the
  // tenant-resolved `owner_name` (AS9100D 8.5.3). `ownership` / `owner_customer_id`
  // narrow the list server-side; the Inventory page filters its already-loaded rows
  // client-side instead, so its initial request stays the unfiltered one.
  async getInventory(params?: {
    part_id?: number;
    warehouse?: string;
    location_code?: string;
    has_quantity?: boolean;
    ownership?: OwnershipType;
    owner_customer_id?: number;
    limit?: number;
    offset?: number;
  }) {
    const response = await this.api.get('/inventory/', { params });
    return response.data;
  }

  async getInventorySummary() {
    const response = await this.api.get('/inventory/summary');
    return response.data;
  }

  async getInventoryLocations(params?: any) {
    const response = await this.api.get('/inventory/locations', { params });
    return response.data;
  }

  async getLowStockAlerts(): Promise<LowStockAlert[]> {
    const response = await this.api.get<LowStockAlert[]>('/inventory/low-stock');
    return response.data;
  }

  /**
   * The inventory ledger — every stock movement for the active company, newest first.
   *
   * Offset-paged with NO total count (same contract as `getAuditLogs`): request
   * `pageSize + 1` rows and infer `hasNext` from the overflow row.
   *
   * `start_date`/`end_date` are compared against UTC-stored timestamps, so callers
   * must convert a shop-local (Central) day boundary with `centralWallClockToUtcISO`
   * rather than sending a bare date — a bare date is read as UTC midnight and drops
   * second-shift movements into the wrong day.
   */
  async getInventoryTransactions(params?: InventoryTransactionParams): Promise<InventoryTransaction[]> {
    const response = await this.api.get('/inventory/transactions', { params });
    return response.data;
  }

  async createInventoryLocation(data: any) {
    const response = await this.api.post('/inventory/locations', data);
    return response.data;
  }

  async receiveInventory(data: ReceiveInventoryRequest) {
    const response = await this.api.post('/inventory/receive', data);
    return response.data;
  }

  async issueInventory(data: any) {
    const response = await this.api.post('/inventory/issue', data);
    return response.data;
  }

  async transferInventory(data: any) {
    const response = await this.api.post('/inventory/transfer', data);
    return response.data;
  }

  async adjustInventory(data: any) {
    const response = await this.api.post('/inventory/adjust', data);
    return response.data;
  }

  /**
   * Change who owns a stock row (company / one customer / one supplier) — its own
   * reasoned verb, Admin / Manager / Supervisor. `reason` is required.
   *
   * Server-GATED, so callers stay NON-optimistic and show `detail` verbatim: 404 for
   * an owner outside the company (or a deleted customer / vendor), 422 for a kind/owner
   * mismatch, 409 for an inactive or zero-quantity row or a no-op ("already ..."), and
   * 503 when the required audit row cannot be written. No ledger row is posted —
   * ownership is not a quantity movement — but the on-hand reads are stale.
   *
   * A success carries two disclosures the caller must surface: `open_pinned_ties` (jobs
   * pinned to this row, which still consume it) and `unpinned_demand` (company stock
   * re-owned away: what open unpinned demand is now short by). See
   * `ownershipChangeNotice` in utils/ownership.ts.
   */
  async changeInventoryOwnership(
    itemId: number,
    data: InventoryOwnershipChange
  ): Promise<InventoryOwnershipChangeResult> {
    const response = await this.api.post<InventoryOwnershipChangeResult>(`/inventory/items/${itemId}/ownership`, data);
    this.invalidateCache('/inventory');
    return response.data;
  }

  // --- Combining two SKUs into one -----------------------------------------
  // Folds the on-hand stock of a SOURCE part onto a TARGET part when a numbering
  // recut left two SKUs describing the same physical material. Never a receipt
  // (which would overstate the shop by the moved quantity) and never an issue
  // against a fabricated work order: each moved lot line posts a linked pair of
  // ADJUST rows that sum to zero.

  /**
   * What combining these two parts would do, before anything moves.
   *
   * PURE READ — no ledger row, no audit row, no operational event. That is
   * structural on the server (the preview builder takes no AuditService and no
   * actor id at all), not a convention, so it is safe to call on selection and
   * safe to re-call.
   *
   * `quantity` is optional: omit it to ask "what is the whole pile?" and read
   * `default_quantity` / `max_combinable_quantity` back. Pass one to have the
   * server evaluate the quantity-dependent refusals against that exact number.
   *
   * `eligible` is a SNAPSHOT, never authorization. Stock moves and parts get
   * renumbered by other people between this read and the write, so the server
   * re-runs every probe when the combine is actually posted.
   */
  async previewInventoryCombine(payload: {
    source_part_id: number;
    target_part_id: number;
    quantity?: number | null;
  }): Promise<InventoryCombinePreview> {
    const response = await this.api.post<InventoryCombinePreview>('/inventory/combine/preview', payload);
    return response.data;
  }

  /**
   * Post the combine.
   *
   * SERVER-GATED, therefore NON-OPTIMISTIC by contract: keep a loading state,
   * render only what the server returns, and never paint the fold locally first.
   * The refusals are the whole point of the verb — same part, deleted part, unit
   * mismatch, nothing available, more than is available, an open work-order tie
   * that would be stranded, an unacknowledged flagged part, a part-number
   * compare-and-swap miss, and a `deactivate_source` that would not land the
   * source at zero. Show `detail` verbatim.
   *
   * `expected_source_part_number` / `expected_target_part_number` are NOT
   * decoration: `Part` maps no optimistic-lock version column, so those strings
   * are the only concurrency control. Send the values the PREVIEW returned.
   */
  async combineInventory(payload: InventoryCombineRequest): Promise<InventoryCombineResult> {
    const response = await this.api.post<InventoryCombineResult>('/inventory/combine', payload);
    // A combine moves stock on BOTH parts and writes the ledger, so every
    // on-hand read is stale the moment it lands. `deactivate_source` can also
    // flip the source part row itself, which the part/material reads serve.
    this.invalidateCache('/inventory');
    this.invalidatePartActivationCache(payload.source_part_id);
    this.invalidatePartActivationCache(payload.target_part_id);
    return response.data;
  }

  async getCycleCounts(params?: any) {
    const response = await this.api.get('/inventory/cycle-counts', { params });
    return response.data;
  }

  async createCycleCount(data: import('../types/cycleCount').CycleCountCreate) {
    const response = await this.api.post('/inventory/cycle-counts', data);
    this.invalidateCache('/inventory/cycle-counts');
    return response.data;
  }

  async getCycleCountWorkspace(params: { status?: string; assigned_to?: number; offset?: number; limit?: number }) {
    const response = await this.api.get<{
      items: import('../types/cycleCount').CycleCountSummary[];
      total: number;
      has_more: boolean;
    }>('/inventory/cycle-counts/workspace', { params });
    return response.data;
  }

  async getCycleCount(id: number) {
    const response = await this.api.get<import('../types/cycleCount').CycleCountDetail>(
      `/inventory/cycle-counts/${id}`
    );
    return response.data;
  }

  async getCycleCountCounters() {
    const response = await this.api.get<Array<{ id: number; name: string }>>('/inventory/cycle-counts/counters');
    return response.data;
  }

  async assignCycleCount(id: number, assigned_to: number | null) {
    const response = await this.api.put<import('../types/cycleCount').CycleCountDetail>(
      `/inventory/cycle-counts/${id}/assignment`,
      { assigned_to }
    );
    this.invalidateCache('/inventory/cycle-counts');
    return response.data;
  }

  async startCycleCount(id: number) {
    const response = await this.api.post(`/inventory/cycle-counts/${id}/start`);
    this.invalidateCache('/inventory/cycle-counts');
    return response.data;
  }

  async recordCycleCount(
    id: number,
    itemId: number,
    data: { counted_quantity: number; notes: string; expected_counted_at: string | null }
  ) {
    const response = await this.api.post(`/inventory/cycle-counts/${id}/items/${itemId}/count`, data);
    this.invalidateCache('/inventory/cycle-counts');
    return response.data;
  }

  async reviewCycleCount(id: number) {
    const response = await this.api.post<import('../types/cycleCount').CycleCountReview>(
      `/inventory/cycle-counts/${id}/review`
    );
    return response.data;
  }

  async postReviewedCycleCount(id: number, review_token: string) {
    const response = await this.api.post<{ message: string; items_adjusted: number; total_variance_value: number }>(
      `/inventory/cycle-counts/${id}/post-reviewed`,
      { review_token }
    );
    this.invalidateCache('/inventory');
    return response.data;
  }

  // Purchasing
  async getMaterialPriceHistory(params: MaterialPriceHistoryParams = {}) {
    const response = await this.api.get<MaterialPriceHistoryResponse>('/purchasing/price-history', { params });
    return response.data;
  }

  async getMaterialPriceHistoryDetail(partId: number, params: MaterialPriceHistoryDetailParams = {}) {
    const response = await this.api.get<MaterialPriceHistoryDetail>(`/purchasing/price-history/${partId}`, { params });
    return response.data;
  }

  // `deleted_only: true` inverts the endpoint's soft-delete filter and returns ONLY the
  // company's soft-deleted vendors (each carrying is_deleted / deleted_at / deleted_by_name),
  // which is the ONLY way to see one — every other read hard-filters them out, so nothing
  // can be restored without it. Leave the key off for the normal list: axios omits
  // `undefined` params, so a no-argument call sends the exact query string it always has.
  //
  // Do NOT pair it with `active_only`. That param DEFAULTS TO TRUE server-side and the
  // delete forces `is_active = false`, so the two ANDed would return an empty archive
  // forever. The endpoint carves `active_only` out of the deleted view for exactly that
  // reason — sending it anyway is not honored, and reading this call as though it were is
  // how someone concludes there are no deleted vendors when there are.
  async getVendors(params?: { active_only?: boolean; approved_only?: boolean; deleted_only?: boolean }) {
    const response = await this.api.get('/purchasing/vendors', { params });
    return response.data;
  }

  async createVendor(data: any) {
    const response = await this.api.post('/purchasing/vendors', data);
    return response.data;
  }

  async importVendorsCsv(file: File, dryRun = false): Promise<EntityImportResponse> {
    const formData = new FormData();
    formData.append('file', file);
    const response = await this.api.post('/purchasing/vendors/import-csv', formData, {
      headers: { 'Content-Type': 'multipart/form-data' },
      params: { dry_run: dryRun },
      timeout: importTimeout(dryRun),
    });
    return response.data;
  }

  async updateVendor(id: number, data: any) {
    const response = await this.api.put(`/purchasing/vendors/${id}`, data);
    return response.data;
  }

  // ---- Approved Supplier List (AS9100D 8.4, QL 7.4) on the vendor record ----
  // The ASL fields ride on every VendorResponse; these are the verbs that WRITE them (only
  // the approval verb and the import ever do) plus the two pure reads the screens need.

  // Overdue supplier re-evaluations: Approved / Conditional / Customer-Directed vendors whose
  // reevaluation_due is before Central today (+ within_days). Live, active vendors unless
  // include_inactive. A pure read.
  async getVendorsReevaluationDue(params?: {
    within_days?: number;
    include_inactive?: boolean;
  }): Promise<VendorReevaluationDue[]> {
    const response = await this.api.get<VendorReevaluationDue[]>('/purchasing/vendors/reevaluation-due', { params });
    return response.data;
  }

  // A person's supplier-approval decision (ADMIN/MANAGER/QUALITY; an API token is refused).
  // Server-GATED — 409 when the vendor changed since `expected_updated_at`, 503 when the
  // required audit row cannot be written — so callers stay non-optimistic.
  async updateVendorApproval(id: number, data: VendorApprovalUpdate): Promise<AslVendor> {
    const response = await this.api.put<AslVendor>(`/purchasing/vendors/${id}/approval`, data);
    return response.data;
  }

  // ASL check for a prospective PO (pure read): advisory warnings, plus `refused` + the exact
  // 409 text when the vendor is Disqualified.
  async checkSupplierApproval(data: { vendor_id: number; part_ids: number[] }): Promise<SupplierApprovalCheck> {
    const response = await this.api.post<SupplierApprovalCheck>('/purchasing/supplier-approval-check', data);
    return response.data;
  }

  // Update-only ASL import. Preview writes nothing and returns `source_hash`; commit must
  // echo it back (409 when the file differs, or with `detail.errors` when any row errors —
  // all-or-nothing).
  async previewVendorAslImport(file: File): Promise<AslImportResponse> {
    const formData = new FormData();
    formData.append('file', file);
    const response = await this.api.post<AslImportResponse>('/purchasing/vendors/asl-import/preview', formData, {
      headers: { 'Content-Type': 'multipart/form-data' },
      timeout: importTimeout(true),
    });
    return response.data;
  }

  async commitVendorAslImport(
    file: File,
    expectedSourceHash: string,
    expectedPlanHash: string
  ): Promise<AslImportResponse> {
    const formData = new FormData();
    formData.append('file', file);
    formData.append('expected_source_hash', expectedSourceHash);
    formData.append('expected_plan_hash', expectedPlanHash);
    const response = await this.api.post<AslImportResponse>('/purchasing/vendors/asl-import/commit', formData, {
      headers: { 'Content-Type': 'multipart/form-data' },
      timeout: importTimeout(false),
    });
    return response.data;
  }

  // Soft-delete a vendor. Server-gated: 400 (with actionable detail) when the
  // vendor still has active purchase orders — surface the detail verbatim.
  async deleteVendor(id: number): Promise<{ message: string; can_restore: boolean }> {
    const response = await this.api.delete(`/purchasing/vendors/${id}`);
    return response.data;
  }

  // Undo a soft delete. Server-gated (ADMIN/MANAGER, and 400 if the vendor is not actually
  // deleted), so callers stay non-optimistic: await it, then reflect what came back.
  // Reachable only from the deleted-vendor view above — you cannot restore what you cannot
  // list. NOTE: this restores the vendor's PRE-DELETE `is_active` state, not an
  // unconditional active — a supplier the shop had switched off comes back switched off.
  async restoreVendor(id: number) {
    const response = await this.api.post(`/purchasing/vendors/${id}/restore`);
    return response.data;
  }

  // `deleted_only: true` inverts the endpoint's soft-delete filter and returns ONLY the
  // company's soft-deleted POs (each carrying is_deleted / deleted_at / deleted_by_name),
  // which is the ONLY way to see one — every other read hard-filters them out, so nothing
  // can be restored without it. Leave the key off for the normal list: axios omits
  // `undefined` params, so a no-argument call sends the exact query string it always has.
  async getPurchaseOrders(
    params?: { status?: string; vendor_id?: number; deleted_only?: boolean },
    signal?: AbortSignal
  ) {
    const response = await this.api.get('/purchasing/purchase-orders', { params, ...(signal ? { signal } : {}) });
    return response.data;
  }

  async getPurchaseOrder(id: number, signal?: AbortSignal) {
    const response = await this.api.get(`/purchasing/purchase-orders/${id}`, { ...(signal ? { signal } : {}) });
    return response.data;
  }

  async createPurchaseOrder(data: any) {
    const response = await this.api.post('/purchasing/purchase-orders', data);
    return response.data;
  }

  async updateSupplierConfirmation(
    id: number,
    data: import('../types/receivingDelivery').SupplierConfirmationSubmission
  ) {
    const response = await this.api.put(`/purchasing/purchase-orders/${id}/supplier-confirmation`, data);
    this.invalidateCache('/purchasing');
    this.invalidateCache('/receiving');
    this.invalidateCache('/operations-inbox');
    return response.data;
  }

  async updatePurchaseOrder(id: number, data: any) {
    const response = await this.api.put(`/purchasing/purchase-orders/${id}`, data);
    return response.data;
  }

  async sendPurchaseOrder(id: number) {
    const response = await this.api.post(`/purchasing/purchase-orders/${id}/send`);
    return response.data;
  }

  async addPOLine(poId: number, data: any) {
    const response = await this.api.post(`/purchasing/purchase-orders/${poId}/lines`, data);
    return response.data;
  }

  async getPurchaseOrderPrintData(poId: number) {
    const response = await this.api.get(`/print/purchase-orders/${poId}/print-data`);
    return response.data;
  }

  // ---- Purchase-order quality flow-down (AS9100D 8.4.3) ----
  // The company's flow-down profile (heading, document reference, standard paragraph) and its
  // quality-clause catalog. A purchase order prints the profile plus its selected clauses; a
  // DRAFT prints them live and the block is frozen onto the PO when it is issued.

  // Any purchasing reader. Before the first save this is an unsaved default
  // (`enabled: false`, `version: 0`).
  async getPOFlowdownProfile(): Promise<POFlowdownProfile> {
    const response = await this.api.get<POFlowdownProfile>('/purchasing/flowdown-profile');
    return response.data;
  }

  // ADMIN/MANAGER/QUALITY. Server-GATED: 409 on a stale `version`, 503 when the required audit
  // row cannot be written (nothing saved) — callers stay non-optimistic.
  async updatePOFlowdownProfile(data: POFlowdownProfileUpdate): Promise<POFlowdownProfile> {
    const response = await this.api.put<POFlowdownProfile>('/purchasing/flowdown-profile', data);
    return response.data;
  }

  // Active clauses by default; `include_inactive: true` adds the retired ones (catalog admin).
  async getPOQualityClauses(params?: { include_inactive?: boolean }): Promise<POQualityClause[]> {
    const response = await this.api.get<POQualityClause[]>('/purchasing/quality-clauses', { params });
    return response.data;
  }

  // ADMIN/MANAGER/QUALITY, required audit. A duplicate code is a 409.
  async createPOQualityClause(data: POQualityClauseCreate): Promise<POQualityClause> {
    const response = await this.api.post<POQualityClause>('/purchasing/quality-clauses', data);
    return response.data;
  }

  // ADMIN/MANAGER/QUALITY, required audit. The code is immutable; retire with
  // `is_active: false` (there is no delete).
  async updatePOQualityClause(id: number, data: POQualityClauseUpdate): Promise<POQualityClause> {
    const response = await this.api.put<POQualityClause>(`/purchasing/quality-clauses/${id}`, data);
    return response.data;
  }

  // Soft-delete a purchase order. Server-gated: 400 (with actionable detail) when
  // the PO has received material (void the receipt(s) first) — show it verbatim.
  async deletePurchaseOrder(id: number): Promise<{ message: string; can_restore: boolean }> {
    const response = await this.api.delete(`/purchasing/purchase-orders/${id}`);
    return response.data;
  }

  // Undo a soft delete. Server-gated (ADMIN/MANAGER, and 400 if the PO is not actually
  // deleted), so callers stay non-optimistic: await it, then reflect what came back.
  // Reachable only from the deleted-PO view above — you cannot restore what you cannot list.
  async restorePurchaseOrder(id: number) {
    const response = await this.api.post(`/purchasing/purchase-orders/${id}/restore`);
    return response.data;
  }

  // Scheduling
  async getScheduledJobs(params?: { start_date?: string; end_date?: string; work_center_id?: number }) {
    const response = await this.api.get('/scheduling/jobs', { params });
    return response.data;
  }

  async getSchedulableWorkOrders(params?: { start_date?: string; end_date?: string; work_center_id?: number }) {
    const response = await this.api.get('/scheduling/work-orders', { params });
    return response.data;
  }

  async scheduleWorkOrder(
    workOrderId: number,
    data: { scheduled_start: string; work_center_id?: number; forward_schedule?: boolean }
  ) {
    const response = await this.api.put(`/scheduling/work-orders/${workOrderId}/schedule`, data);
    return response.data;
  }

  async scheduleWorkOrderEarliest(
    workOrderId: number,
    data?: { work_center_id?: number; start_date?: string; horizon_days?: number; forward_schedule?: boolean }
  ) {
    const response = await this.api.post(`/scheduling/work-orders/${workOrderId}/schedule-earliest`, data || {});
    return response.data;
  }

  async scheduleOperation(operationId: number, data: { scheduled_start: string; scheduled_end?: string | null }) {
    const response = await this.api.put(`/scheduling/operations/${operationId}/schedule`, data);
    return response.data;
  }

  async updateOperationWorkCenter(operationId: number, workCenterId: number) {
    const response = await this.api.put(`/scheduling/operations/${operationId}/work-center`, {
      work_center_id: workCenterId,
    });
    return response.data;
  }

  async getCapacitySummary(startDate: string, endDate: string) {
    const response = await this.api.get('/scheduling/capacity', {
      params: { start_date: startDate, end_date: endDate },
    });
    return response.data;
  }

  async getCapacityHeatmap(startDate: string, endDate: string, workCenterId?: number) {
    const response = await this.api.get('/scheduling/capacity-heatmap', {
      params: { start_date: startDate, end_date: endDate, work_center_id: workCenterId },
    });
    return response.data;
  }

  async autoScheduleOperations(workCenterId?: number) {
    const response = await this.api.post('/scheduling/auto-schedule', null, {
      params: { work_center_id: workCenterId },
    });
    return response.data;
  }

  async unscheduleWorkOrder(workOrderId: number) {
    const response = await this.api.put(`/scheduling/work-orders/${workOrderId}/unschedule`);
    return response.data;
  }

  async getCapacityForDate(
    workCenterId: number,
    targetDate: string,
    options?: { work_order_id?: number; forward_schedule?: boolean }
  ) {
    const response = await this.api.post('/scheduling/capacity-for-date', {
      work_center_id: workCenterId,
      target_date: targetDate,
      work_order_id: options?.work_order_id,
      forward_schedule: options?.forward_schedule || false,
    });
    return response.data;
  }

  async bulkScheduleEarliest(workOrderIds: number[], options?: { horizon_days?: number; forward_schedule?: boolean }) {
    const response = await this.api.post('/scheduling/bulk-schedule-earliest', {
      work_order_ids: workOrderIds,
      horizon_days: options?.horizon_days || 90,
      forward_schedule: options?.forward_schedule || false,
    });
    return response.data;
  }

  async runScheduling(data?: { work_center_ids?: number[]; horizon_days?: number; optimize_setup?: boolean }) {
    const response = await this.api.post('/scheduling/run', data || {});
    return response.data;
  }

  // Documents
  async getDocuments(
    params?: {
      part_id?: number;
      work_order_id?: number;
      vendor_id?: number;
      document_type?: string;
      access_level?: DocumentAccessLevel;
      search?: string;
      skip?: number;
      limit?: number;
      /** One row per document: drop every row another VISIBLE row names as its predecessor. */
      latest_only?: boolean;
    },
    signal?: AbortSignal
  ) {
    if (params?.limit) {
      const response = await this.api.get('/documents/', { params, ...(signal ? { signal } : {}) });
      return response.data;
    }

    const pageSize = 500;
    const allDocuments: any[] = [];
    let skip = params?.skip ?? 0;

    while (true) {
      const response = await this.api.get('/documents/', {
        params: { ...params, skip, limit: pageSize },
        ...(signal ? { signal } : {}),
      });
      allDocuments.push(...response.data);
      if (response.data.length < pageSize) break;
      skip += pageSize;
    }

    return allDocuments;
  }

  async getDocument(id: number) {
    return (await this.api.get(`/documents/${id}`)).data;
  }

  async getDocumentRevisions(id: number) {
    return (await this.api.get(`/documents/${id}/revisions`)).data;
  }

  async getDocumentTypes() {
    const response = await this.api.get('/documents/types/list');
    return response.data;
  }

  /**
   * Upload a document (or, with `previous_revision_id`, its next revision). The form may carry
   * `access_level`; the server raises it (never lowers it) when the linked part's customer is
   * export-controlled or the predecessor sits higher, and says so on the response (read it as a
   * `DocumentUploadResult`; the return stays untyped for the many callers that predate it).
   */
  async uploadDocument(formData: FormData, signal?: AbortSignal) {
    const response = await this.api.post('/documents/upload', formData, {
      headers: { 'Content-Type': 'multipart/form-data' },
      signal,
    });
    return response.data;
  }

  async attachDocumentToWorkOrder(documentId: number, workOrderId: number) {
    const response = await this.api.post(`/documents/${documentId}/attach-work-order`, {
      work_order_id: workOrderId,
    });
    return response.data;
  }

  async downloadDocument(documentId: number) {
    const response = await this.api.get(`/documents/${documentId}/download`, { responseType: 'blob' });
    return response.data;
  }

  async deleteDocument(documentId: number) {
    const response = await this.api.delete(`/documents/${documentId}`);
    return response.data;
  }

  /**
   * Change a document's access level (AS9100D 7.5.3.1). Admin / Quality, with a required reason
   * on the audit row; refused 403 to an API token, 409 when the level is unchanged, and 404 when
   * the caller cannot view the document (so lowering an export-controlled one takes an
   * export-authorized person). The response carries `authorized_user_count`.
   */
  async changeDocumentAccessLevel(
    documentId: number,
    data: DocumentAccessChangeRequest
  ): Promise<DocumentAccessChangeResult> {
    const response = await this.api.post<DocumentAccessChangeResult>(`/documents/${documentId}/access-level`, data);
    return response.data;
  }

  /**
   * Documents linked (through their part) to an export-controlled customer that are not yet
   * marked export-controlled, plus a count of part-less documents the review cannot judge.
   * Admin / Quality.
   */
  async getDocumentAccessReview(): Promise<DocumentAccessReview> {
    const response = await this.api.get('/documents/access-review');
    return normalizeDocumentAccessReview(response.data);
  }

  // Reports
  async getProductionSummary(days = 30) {
    const response = await this.api.get('/reports/production-summary', { params: { days } });
    return response.data;
  }

  async getQualityMetrics(days = 30) {
    const response = await this.api.get('/reports/quality-metrics', { params: { days } });
    return response.data;
  }

  async getInventoryValue() {
    const response = await this.api.get('/reports/inventory-value');
    return response.data;
  }

  async getVendorPerformance(days = 90) {
    const response = await this.api.get('/reports/vendor-performance', { params: { days } });
    return response.data;
  }

  async getWorkCenterUtilization(days = 30) {
    const response = await this.api.get('/reports/work-center-utilization', { params: { days } });
    return response.data;
  }

  async getDailyOutput(days = 14) {
    const response = await this.api.get('/reports/daily-output', { params: { days } });
    return response.data;
  }

  // Shipping
  async getShipments(params?: { status?: string }): Promise<ShipmentSummary[]> {
    const rows: ShipmentSummary[] = [];
    for (let skip = 0; ; skip += 500) {
      const response = await this.api.get<ShipmentSummary[]>('/shipping/', { params: { ...params, skip, limit: 500 } });
      rows.push(...response.data);
      if (response.data.length < 500) return rows;
    }
  }

  async getShipment(shipmentId: number): Promise<ShipmentDetail> {
    const response = await this.api.get<ShipmentDetail>(`/shipping/${shipmentId}`);
    return response.data;
  }

  async getReadyToShip(): Promise<ReadyToShipRow[]> {
    const response = await this.api.get<ReadyToShipRow[]>('/shipping/ready-to-ship');
    return response.data;
  }

  async createShipment(data: any) {
    const response = await this.api.post('/shipping/', data);
    return response.data;
  }

  async updateShipment(shipmentId: number, data: { quantity_shipped?: number; status?: string }) {
    return (await this.api.put(`/shipping/${shipmentId}`, data)).data;
  }

  /**
   * Mark a shipment shipped. Send no acknowledgment first: while the job has open
   * quality items the server answers 409 with a structured ``detail``
   * (``releaseExceptionsConflict``); Admin, Manager or Quality then resends with
   * ``acknowledge_exceptions`` and a reason.
   */
  async markShipped(
    shipmentId: number,
    trackingNumber?: string,
    acknowledgment?: ReleaseExceptionAcknowledgment
  ): Promise<MarkShippedResult> {
    const response = await this.api.post<MarkShippedResult>(`/shipping/${shipmentId}/ship`, acknowledgment ?? null, {
      params: { tracking_number: trackingNumber },
    });
    return response.data;
  }

  /**
   * Issue (or return the existing) numbered Certificate of Conformance for a shipped
   * shipment. Admin, Manager or Quality. Same open-quality-items 409 and
   * acknowledgment as ``markShipped``; a plain-string 409 before the shipment ships.
   */
  async issueCoc(
    shipmentId: number,
    acknowledgment?: ReleaseExceptionAcknowledgment
  ): Promise<CertificateOfConformance> {
    const response = await this.api.post<CertificateOfConformance>(
      `/shipping/${shipmentId}/coc`,
      acknowledgment ?? null
    );
    return response.data;
  }

  /** The issued certificate's metadata (404 when none has been issued). */
  async getCoc(shipmentId: number): Promise<CertificateOfConformance> {
    const response = await this.api.get<CertificateOfConformance>(`/shipping/${shipmentId}/coc`);
    return response.data;
  }

  /**
   * The issued certificate PDF as an object URL (the route needs the JWT, so a bare
   * ``src`` would not authenticate). The caller revokes the URL.
   */
  async fetchCocPdf(shipmentId: number): Promise<string> {
    const response = await this.api.get(`/shipping/${shipmentId}/coc/pdf`, { responseType: 'blob' });
    return window.URL.createObjectURL(new Blob([response.data], { type: 'application/pdf' }));
  }

  // Multi-carrier shipping (rate-shop / labels / freight / pickups / tracking).
  // These are egress-gated server-side: until allow_carrier_egress is enabled in
  // the shipping profile, the provider-calling routes return HTTP 409 (the UI
  // surfaces that as a prompt to enable carrier egress in Admin > Carriers).
  async validateAddress(
    payload: AddressValidationRequest,
    carrierAccountId?: number
  ): Promise<AddressValidationResult> {
    const response = await this.api.post('/shipping/validate-address', payload, {
      params: carrierAccountId != null ? { carrier_account_id: carrierAccountId } : undefined,
    });
    return response.data;
  }

  async rateShop(shipmentId: number, payload: RateShopRequest): Promise<RateQuote[]> {
    const response = await this.api.post(`/shipping/${shipmentId}/rate-shop`, payload);
    return response.data;
  }

  async getRates(shipmentId: number): Promise<RateQuote[]> {
    const response = await this.api.get(`/shipping/${shipmentId}/rates`);
    return response.data;
  }

  async buyLabel(shipmentId: number, payload: BuyLabelRequest): Promise<BuyLabelResult> {
    const response = await this.api.post(`/shipping/${shipmentId}/buy-label`, payload);
    return response.data;
  }

  async buyBol(shipmentId: number, payload: BuyBolRequest): Promise<BuyBolResult> {
    const response = await this.api.post(`/shipping/${shipmentId}/buy-bol`, payload);
    return response.data;
  }

  async schedulePickup(shipmentId: number, payload: SchedulePickupRequest): Promise<SchedulePickupResult> {
    const response = await this.api.post(`/shipping/${shipmentId}/schedule-pickup`, payload);
    return response.data;
  }

  async voidLabel(shipmentId: number): Promise<VoidRefundResult> {
    const response = await this.api.post(`/shipping/${shipmentId}/void-label`);
    return response.data;
  }

  async refundLabel(shipmentId: number): Promise<VoidRefundResult> {
    const response = await this.api.post(`/shipping/${shipmentId}/refund`);
    return response.data;
  }

  async getTracking(shipmentId: number): Promise<ShipmentTracking> {
    const response = await this.api.get(`/shipping/${shipmentId}/tracking`);
    return response.data;
  }

  // Admin: carrier-account credentials + company shipping profile.
  // Admin-only server-side; secrets are write-only (the read shape exposes only
  // api_key_last4 + has_webhook_secret -- never a full key).
  async getCarrierAccounts(includeInactive = true): Promise<CarrierAccount[]> {
    const response = await this.api.get('/admin/settings/carrier-accounts', {
      params: { include_inactive: includeInactive },
    });
    return response.data;
  }

  async createCarrierAccount(data: CarrierAccountCreate): Promise<CarrierAccount> {
    const response = await this.api.post('/admin/settings/carrier-accounts', data);
    return response.data;
  }

  async updateCarrierAccount(id: number, data: CarrierAccountUpdate): Promise<CarrierAccount> {
    const response = await this.api.put(`/admin/settings/carrier-accounts/${id}`, data);
    return response.data;
  }

  async deleteCarrierAccount(id: number) {
    const response = await this.api.delete(`/admin/settings/carrier-accounts/${id}`);
    return response.data;
  }

  async testCarrierConnection(id: number): Promise<CarrierConnectionTestResult> {
    const response = await this.api.post(`/admin/settings/carrier-accounts/${id}/test-connection`);
    return response.data;
  }

  async getShippingProfile(): Promise<CompanyShippingProfile> {
    const response = await this.api.get('/admin/settings/shipping-profile');
    return response.data;
  }

  async updateShippingProfile(data: CompanyShippingProfileUpdate): Promise<CompanyShippingProfile> {
    const response = await this.api.put('/admin/settings/shipping-profile', data);
    return response.data;
  }

  // AI usage / cost telemetry. ADMIN + MANAGER server-side; read-only
  // aggregates (per-task / per-model) over the AI usage ledger for the
  // active company. Rendered on Admin Settings > AI Usage & Cost.
  async getAIUsageSummary(days = 30): Promise<AIUsageSummaryResponse> {
    const response = await this.api.get('/ai-usage/summary', { params: { days } });
    return response.data;
  }

  // Wallboard display tokens (A0.5). ADMIN + MANAGER server-side. The
  // create response carries the JWT exactly ONCE — it is never retrievable
  // again, so the UI must surface it immediately. NOTE: the wallboard page
  // itself does NOT use this client (see services/wallboardClient.ts) — a
  // display token must never enter the global axios auth state.
  async createDisplayToken(data: DisplayTokenCreateInput): Promise<DisplayTokenIssued> {
    const response = await this.api.post('/auth/display-token', data);
    return response.data;
  }

  async listDisplayTokens(): Promise<DisplayToken[]> {
    const response = await this.api.get('/auth/display-token');
    return response.data.display_tokens;
  }

  async revokeDisplayToken(id: number): Promise<DisplayToken> {
    const response = await this.api.delete(`/auth/display-token/${id}`);
    return response.data;
  }

  // Re-issue a fresh one-time TV pairing code for an existing display
  // (ADMIN + MANAGER, audited server-side). The code is 15-minute /
  // single-use and shown exactly once — like the JWT on create. The TV-side
  // claim of the code is PUBLIC and goes through services/wallboardClient,
  // never this client.
  async issueDisplaySetupCode(id: number): Promise<SetupCodeResponse> {
    const response = await this.api.post(`/auth/display-token/${id}/setup-code`);
    return response.data;
  }

  // Long-lived per-user API tokens (bots / MCP clients). ADMIN only server-side,
  // and refused (403) to an API-token credential, so only a signed-in Admin
  // reaches these. The create response carries the JWT exactly ONCE: callers
  // keep it in component state for the reveal and never log or store it.
  async listApiTokens(params: ApiTokenListParams = {}): Promise<ApiToken[]> {
    const response = await this.api.get<ApiTokenListResponse>('/api-tokens/', {
      params: { user_id: params.userId, include_revoked: params.includeRevoked ?? false },
    });
    return response.data.api_tokens;
  }

  async createApiToken(data: ApiTokenCreateInput): Promise<ApiTokenIssued> {
    const response = await this.api.post<ApiTokenIssued>('/api-tokens/', data);
    return response.data;
  }

  async revokeApiToken(tokenId: number, reason: string): Promise<ApiToken> {
    const response = await this.api.post<ApiToken>(`/api-tokens/${tokenId}/revoke`, { reason });
    return response.data;
  }

  // Visitor log (admin). Staff-authenticated via the normal client — the tablet
  // sign-in/out path uses the isolated services/signinClient.ts (PIN-station token)
  // instead, so a station credential never enters the global axios auth state.
  async getVisitorLogs(params?: {
    status?: string;
    q?: string;
    date_from?: string;
    date_to?: string;
    on_site_only?: boolean;
    skip?: number;
    limit?: number;
  }): Promise<VisitorLogListResponse> {
    const response = await this.api.get('/visitor-logs/', { params });
    return response.data;
  }

  async exportVisitorLogsCsv(params?: {
    status?: string;
    date_from?: string;
    date_to?: string;
  }): Promise<{ blob: Blob; filename: string }> {
    const response = await this.api.get('/visitor-logs/export.csv', { params, responseType: 'blob' });
    const disposition: string | undefined = response.headers?.['content-disposition'];
    const match = disposition?.match(/filename="?([^";]+)"?/i);
    return { blob: response.data, filename: match?.[1] || 'visitor_log.csv' };
  }

  async signOutVisitor(visitorLogId: number): Promise<VisitorLogResponse> {
    const response = await this.api.post('/visitor-logs/sign-out', { visitor_log_id: visitorLogId });
    return response.data;
  }

  // Staff back-entry of an offline visit (ADMIN/MANAGER). Server rejects future /
  // out-of-order times with 422 — the interceptor normalizes that detail so the
  // caller can surface it verbatim.
  async addManualVisit(payload: VisitorManualEntryRequest): Promise<VisitorLogResponse> {
    const response = await this.api.post('/visitor-logs/manual', payload);
    return response.data;
  }

  async deleteVisitorLog(visitorLogId: number): Promise<void> {
    await this.api.delete(`/visitor-logs/${visitorLogId}`);
  }

  async getSigninStations(): Promise<SigninStationListResponse> {
    const response = await this.api.get('/visitor-logs/stations');
    return response.data;
  }

  async createSigninStation(data: SigninStationCreate): Promise<SigninStationResponse> {
    const response = await this.api.post('/visitor-logs/stations', data);
    return response.data;
  }

  async revokeSigninStation(stationId: number): Promise<SigninStationResponse> {
    const response = await this.api.post(`/visitor-logs/stations/${stationId}/revoke`);
    return response.data;
  }

  async resetSigninStationPin(stationId: number, pin: string): Promise<SigninStationResponse> {
    const response = await this.api.post(`/visitor-logs/stations/${stationId}/reset-pin`, { pin });
    return response.data;
  }

  // Crew-station kiosk stations (admin lifecycle — ADMIN/MANAGER server-side).
  // Station-login and the roster queue read live in kioskStationClient.ts, NOT
  // here: those run on the unattended terminal with the scoped station token.
  async getKioskStations(): Promise<KioskStationListResponse> {
    const response = await this.api.get('/shop-floor/kiosk-stations');
    return response.data;
  }

  async createKioskStation(data: KioskStationCreate): Promise<KioskStationResponse> {
    const response = await this.api.post('/shop-floor/kiosk-stations', data);
    return response.data;
  }

  async revokeKioskStation(stationId: number): Promise<KioskStationResponse> {
    const response = await this.api.post(`/shop-floor/kiosk-stations/${stationId}/revoke`);
    return response.data;
  }

  async resetKioskStationPin(stationId: number, pin: string): Promise<KioskStationResponse> {
    const response = await this.api.post(`/shop-floor/kiosk-stations/${stationId}/reset-pin`, { pin });
    return response.data;
  }

  // Quotes
  async getQuotes(params?: { status?: string; customer?: string; search?: string }) {
    // Fetch the complete selected scope before client-side sorting/export/paging.
    const rows: any[] = [];
    const limit = 500;
    for (let offset = 0; ; offset += limit) {
      const response = await this.api.get('/quotes/', { params: { ...params, limit, offset } });
      rows.push(...response.data);
      if (response.data.length < limit) return rows;
    }
  }

  async getQuote(id: number) {
    const response = await this.api.get(`/quotes/${id}`);
    return response.data;
  }

  async updateQuote(quoteId: number, data: any) {
    const response = await this.api.put(`/quotes/${quoteId}`, data);
    return response.data;
  }

  async getQuoteConversionPlan(quoteId: number) {
    const response = await this.api.get(`/quotes/${quoteId}/conversion-plan`);
    return response.data;
  }

  async sendQuote(quoteId: number) {
    const response = await this.api.post(`/quotes/${quoteId}/send`);
    return response.data;
  }

  async convertQuote(quoteId: number, data?: { line_ids: number[]; acknowledge_unlinked: boolean }) {
    const response = await this.api.post(`/quotes/${quoteId}/convert`, data);
    return response.data;
  }

  async generateCustomerQuotePdf(quoteId: number): Promise<Blob> {
    const response = await this.api.post(`/quotes/${quoteId}/generate-pdf`, null, {
      responseType: 'blob',
    });
    return response.data;
  }

  // Users
  async getAssignmentPeople() {
    return (await this.api.get('/certifications/people')).data;
  }

  async getUsers(includeInactive = false) {
    const response = await this.api.get('/users/', { params: { include_inactive: includeInactive } });
    return response.data;
  }

  /** The Department pick list and the users whose stored value is not on it (Admin only). */
  async getUserDepartments(): Promise<UserDepartments> {
    const response = await this.api.get<UserDepartments>('/users/departments');
    return response.data;
  }

  async getPendingUserApprovals() {
    const response = await this.api.get('/users/pending-approvals');
    return response.data;
  }

  async getPendingUserApprovalSummary(): Promise<{ count: number }> {
    const response = await this.api.get('/users/pending-approvals/summary');
    return response.data;
  }

  async createUser(data: any) {
    const response = await this.api.post('/users/', data);
    return response.data;
  }

  async reissueUserInvite(userId: number) {
    const response = await this.api.post(`/users/${userId}/invite`);
    return response.data;
  }

  async previewUserInvite(token: string) {
    const response = await this.api.get(`/auth/invites/${encodeURIComponent(token)}`);
    return response.data;
  }

  async acceptUserInvite(token: string, password: string) {
    const response = await this.api.post(`/auth/invites/${encodeURIComponent(token)}/accept`, { password });
    return response.data;
  }

  async importUsersCsv(file: File, defaultPassword?: string, dryRun = false): Promise<UserImportResponse> {
    const formData = new FormData();
    formData.append('file', file);
    if (defaultPassword && defaultPassword.trim()) {
      formData.append('default_password', defaultPassword.trim());
    }

    const response = await this.api.post('/users/import-csv', formData, {
      headers: { 'Content-Type': 'multipart/form-data' },
      params: { dry_run: dryRun },
      timeout: importTimeout(dryRun),
    });
    return response.data;
  }

  async updateUser(userId: number, data: any) {
    const response = await this.api.put(`/users/${userId}`, data);
    return response.data;
  }

  async approveUser(userId: number, data: { role: string; department?: string }) {
    const response = await this.api.post(`/users/${userId}/approve`, data);
    return response.data;
  }

  /** Change the signed-in person's own password. Never optimistic: the server may refuse (400/403/422/503). */
  async changeOwnPassword(data: ChangeOwnPasswordRequest): Promise<ChangeOwnPasswordResponse> {
    const response = await this.api.post<ChangeOwnPasswordResponse>('/users/change-password', data);
    return response.data;
  }

  async resetUserPassword(userId: number, newPassword: string) {
    const response = await this.api.post(`/users/${userId}/reset-password`, { new_password: newPassword });
    return response.data;
  }

  async deactivateUser(userId: number) {
    const response = await this.api.delete(`/users/${userId}`);
    return response.data;
  }

  async activateUser(userId: number) {
    const response = await this.api.post(`/users/${userId}/activate`);
    return response.data;
  }

  async unlockUser(userId: number) {
    const response = await this.api.post(`/users/${userId}/unlock`);
    return response.data;
  }

  /**
   * Set or reset a user's floor PIN (Employee ID sign-in second factor). Admin, or a Manager
   * for Operator / Supervisor / Shipping / Viewer accounts;
   * the server refuses 422 with a plain message naming the broken rule (never the
   * PIN), and clears the PIN's failed-attempt count and lock. Returns the user.
   */
  async setUserFloorPin(userId: number, pin: string): Promise<User> {
    const response = await this.api.put<User>(`/users/${userId}/floor-pin`, { pin });
    return response.data;
  }

  /** Remove a user's floor PIN (and its lock). Same roles as `setUserFloorPin`. */
  async clearUserFloorPin(userId: number): Promise<void> {
    await this.api.delete(`/users/${userId}/floor-pin`);
  }

  /** Lift a floor-PIN lock (5 wrong PINs) without changing the PIN. Same roles as `setUserFloorPin`. */
  async unlockUserFloorPin(userId: number): Promise<void> {
    await this.api.post(`/users/${userId}/floor-pin/unlock`);
  }

  /**
   * Grant or revoke a user's export authorization, the only way to open an export-controlled
   * document. Admin only, with a required reason on the audit row; refused 403 to an API token.
   * Granting stamps `export_authorized_at` / `_by`; revoking clears them. Returns the user.
   */
  async setUserExportAuthorization(userId: number, data: UserExportAuthorizationRequest): Promise<User> {
    const response = await this.api.put<User>(`/users/${userId}/export-authorization`, data);
    return response.data;
  }

  /**
   * Grant or revoke a user's Engineering authorization: part revisions, every ECO write and
   * document upload / new revision on top of the role. Admin only, with a required reason on the
   * audit row; refused 403 to an API token, 409 when the flag already has the requested value.
   * Granting stamps `engineering_authorized_at` / `_by`; revoking clears them. Returns the user.
   */
  async updateEngineeringAuthorization(userId: number, data: UserEngineeringAuthorizationRequest): Promise<User> {
    const response = await this.api.put<User>(`/users/${userId}/engineering-authorization`, data);
    return response.data;
  }

  // Customers
  async getCustomers(activeOnly = true, search?: string) {
    const response = await this.api.get('/customers/', { params: { active_only: activeOnly, search } });
    return response.data;
  }

  async getCustomerNames(): Promise<CustomerNameOption[]> {
    const response = await this.api.get<CustomerNameOption[]>('/customers/names');
    return response.data;
  }

  async createCustomer(data: CustomerCreate) {
    const response = await this.api.post('/customers/', data);
    return response.data;
  }

  async importCustomersCsv(file: File, dryRun = false): Promise<EntityImportResponse> {
    const formData = new FormData();
    formData.append('file', file);
    const response = await this.api.post('/customers/import-csv', formData, {
      headers: { 'Content-Type': 'multipart/form-data' },
      params: { dry_run: dryRun },
      timeout: importTimeout(dryRun),
    });
    return response.data;
  }

  async updateCustomer(customerId: number, data: any) {
    const response = await this.api.put(`/customers/${customerId}`, data);
    return response.data;
  }

  async getCustomerStats(customerId: number): Promise<CustomerStatsResponse> {
    const response = await this.api.get<CustomerStatsResponse>(`/customers/${customerId}/stats`);
    return response.data;
  }

  // Customer export control (ITAR / export controlled / CUI contracts). ADMIN
  // only, never through an API token. Writes require a `reason` that lands on a
  // REQUIRED audit row (503 and nothing saved when it cannot be written); there
  // is no delete — un-marking is an update that clears the flags. Every verb
  // answers the customer's whole export-control view.
  async getCustomerExportControl(customerId: number): Promise<CustomerExportControl> {
    const response = await this.api.get<CustomerExportControl>(`/customers/${customerId}/export-control`);
    return response.data;
  }

  async createCustomerContract(customerId: number, data: CustomerContractCreateInput): Promise<CustomerExportControl> {
    const response = await this.api.post<CustomerExportControl>(`/customers/${customerId}/contracts`, data);
    return response.data;
  }

  async updateCustomerContract(
    customerId: number,
    contractId: number,
    data: CustomerContractUpdateInput
  ): Promise<CustomerExportControl> {
    const response = await this.api.put<CustomerExportControl>(
      `/customers/${customerId}/contracts/${contractId}`,
      data
    );
    return response.data;
  }

  // Calibration
  async getEquipment(status?: string) {
    const response = await this.api.get('/calibration/equipment', { params: { status } });
    return response.data;
  }

  async createEquipment(data: any) {
    const response = await this.api.post('/calibration/equipment', data);
    return response.data;
  }

  async updateEquipment(equipmentId: number, data: any) {
    const response = await this.api.put(`/calibration/equipment/${equipmentId}`, data);
    return response.data;
  }

  async recordCalibration(equipmentId: number, data: any) {
    const response = await this.api.post(`/calibration/equipment/${equipmentId}/calibrate`, data);
    return response.data;
  }

  async getEquipmentDueSoon(days = 30) {
    const response = await this.api.get('/calibration/equipment/due-soon', { params: { days } });
    return response.data;
  }

  // Scanner / Supplier Mappings
  async scannerLookup(code: string) {
    const response = await this.api.post('/scanner/lookup', null, { params: { code }, timeout: 20000 });
    return response.data;
  }

  // A0.4 QR traveler/badge scan plumbing. Resolves OP:{id} / WO:{number} /
  // badge codes into a typed union; unknown codes come back as a structured
  // miss (kind: 'unknown') with HTTP 200, so callers switch on `kind`.
  async resolveScanAction(code: string, workCenterId?: number, signal?: AbortSignal): Promise<ScanResolveResult> {
    const payload: ScanResolveRequest = { code };
    if (workCenterId !== undefined) {
      payload.work_center_id = workCenterId;
    }
    const response = await this.api.post<ScanResolveResult>('/scanner/resolve-action', payload, {
      signal,
      timeout: 20000,
    });
    return response.data;
  }

  async getSupplierMappings(search?: string, partId?: number, vendorId?: number) {
    const response = await this.api.get('/scanner/mappings', {
      params: { search, part_id: partId, vendor_id: vendorId },
    });
    return response.data;
  }

  async createSupplierMapping(data: any) {
    const response = await this.api.post('/scanner/mappings', data);
    return response.data;
  }

  async deleteSupplierMapping(mappingId: number) {
    const response = await this.api.delete(`/scanner/mappings/${mappingId}`);
    return response.data;
  }

  // Traceability
  async traceLot(lotNumber: string): Promise<LotTraceResponse> {
    const response = await this.api.get<LotTraceResponse>(`/traceability/lot/${encodeURIComponent(lotNumber)}`);
    return response.data;
  }

  async traceSerial(serialNumber: string): Promise<SerialTraceResponse> {
    const response = await this.api.get<SerialTraceResponse>(
      `/traceability/serial/${encodeURIComponent(serialNumber)}`
    );
    return response.data;
  }

  async searchLots(query: string): Promise<TraceSearchResult[]> {
    const response = await this.api.get<TraceSearchResult[]>('/traceability/search', { params: { q: query } });
    return response.data;
  }

  // Costing & Time Reports
  async getWorkOrderCosting(workOrderId?: number, days = 90) {
    const response = await this.api.get('/reports/work-order-costing', {
      params: { work_order_id: workOrderId, days },
    });
    return response.data;
  }

  async getEmployeeTimeReport(startDate?: string, endDate?: string, userId?: number) {
    const response = await this.api.get('/reports/employee-time', {
      params: { start_date: startDate, end_date: endDate, user_id: userId },
    });
    return response.data;
  }

  // Audit Logs
  async getAuditLogs(params?: {
    action?: string;
    resource_type?: string;
    user_id?: number;
    search?: string;
    limit?: number;
    offset?: number;
  }) {
    const response = await this.api.get('/audit/', { params });
    return response.data;
  }

  async getAuditSummary(days = 30) {
    const response = await this.api.get('/audit/summary', { params: { days } });
    return response.data;
  }

  async getAuditActions() {
    const response = await this.api.get('/audit/actions');
    return response.data;
  }

  async getAuditResourceTypes() {
    const response = await this.api.get('/audit/resource-types');
    return response.data;
  }

  // Admin Settings - Work Center Rates
  async getAdminWorkCenterRates(includeInactive = false) {
    const response = await this.api.get('/admin/settings/work-center-rates', {
      params: { include_inactive: includeInactive },
    });
    return response.data;
  }

  async updateAdminWorkCenterRate(id: number, data: { hourly_rate: number }) {
    const response = await this.api.put(`/admin/settings/work-center-rates/${id}`, data);
    return response.data;
  }

  async getLaserThicknessRoutes() {
    const response = await this.api.get('/admin/settings/laser-thickness-routes');
    return response.data;
  }

  async createLaserThicknessRoute(data: { min_thickness_in: number; max_thickness_in: number; work_center_id: number; notes?: string }) {
    const response = await this.api.post('/admin/settings/laser-thickness-routes', data);
    return response.data;
  }

  async updateLaserThicknessRoute(id: number, data: { min_thickness_in?: number; max_thickness_in?: number; work_center_id?: number; notes?: string; is_active?: boolean }) {
    const response = await this.api.put(`/admin/settings/laser-thickness-routes/${id}`, data);
    return response.data;
  }

  async deleteLaserThicknessRoute(id: number) {
    await this.api.delete(`/admin/settings/laser-thickness-routes/${id}`);
  }

  // Admin Settings - Audit Log
  async getSettingsAuditLog(entityType?: string, days = 30, limit = 100) {
    const response = await this.api.get('/admin/settings/audit-log', {
      params: { entity_type: entityType, days, limit },
    });
    return response.data;
  }

  // Admin Settings - Role Permissions
  async getRolePermissions() {
    const response = await this.api.get('/admin/settings/role-permissions');
    return response.data;
  }

  async updateRolePermissions(role: string, permissions: string[]) {
    const response = await this.api.put(`/admin/settings/role-permissions/${role}`, permissions);
    return response.data;
  }

  async resetRolePermissions(role: string) {
    const response = await this.api.post(`/admin/settings/role-permissions/${role}/reset`);
    return response.data;
  }

  // Receiving & Inspection
  async getOpenPOsForReceiving(vendorId?: number) {
    const response = await this.api.get('/receiving/open-pos', { params: { vendor_id: vendorId } });
    return response.data;
  }

  async getPOForReceiving(poId: number, signal?: AbortSignal) {
    const response = await this.api.get(`/receiving/po/${poId}`, { ...(signal ? { signal } : {}) });
    return response.data;
  }

  async receiveDelivery(
    data: import('../types/receivingDelivery').DeliverySubmission
  ): Promise<import('../types/receivingDelivery').DeliveryOutcome> {
    const response = await this.api.post('/receiving/deliveries', data);
    this.invalidateCache('/receiving');
    this.invalidateCache('/inventory');
    this.invalidateCache('/purchasing');
    return response.data;
  }

  async uploadReceivingCertificate(
    lineId: number,
    file: File,
    receiptId?: number
  ): Promise<import('../types/receivingDelivery').ReceivingCertificate> {
    const form = new FormData();
    form.append('po_line_id', String(lineId));
    form.append('file', file);
    if (receiptId) form.append('receipt_id', String(receiptId));
    return (
      await this.api.post('/receiving/certificates', form, { headers: { 'Content-Type': 'multipart/form-data' } })
    ).data;
  }

  async receiveNewMaterial(data: {
    certificate_document_id?: number;
    po_line_id: number;
    quantity_received: number;
    // Optional — when omitted the backend auto-assigns the receipt number as the lot.
    lot_number?: string;
    serial_numbers?: string;
    heat_number?: string;
    cert_number?: string;
    coc_attached?: boolean;
    location_id?: number;
    requires_inspection?: boolean;
    packing_slip_number?: string;
    carrier?: string;
    tracking_number?: string;
    notes?: string;
    over_receive_approved?: boolean;
    // AS9100D 8.5.3 — who owns the received material. Omitted = company. The id
    // that does not match `ownership` must be null (server CHECK).
    ownership?: OwnershipType;
    owner_customer_id?: number | null;
    owner_vendor_id?: number | null;
  }) {
    const response = await this.api.post('/receiving/receive', data);
    return response.data;
  }

  async getInspectionQueue(daysBack?: number) {
    // When no daysBack is given, days_back is omitted entirely and the backend
    // returns ALL receipts still pending inspection (no date cutoff).
    const response = await this.api.get('/receiving/inspection-queue', {
      params: daysBack !== undefined ? { days_back: daysBack } : {},
    });
    return response.data;
  }

  async getReceiptDetail(receiptId: number) {
    const response = await this.api.get(`/receiving/receipt/${receiptId}`);
    return response.data;
  }

  // Correct a mis-keyed receipt. `quantity_received` is the NEW total (>0), not a
  // delta; the endpoint reconciles the PO line / PO status / (dock-to-stock)
  // inventory. `reason` is required. Server-gated: 400/409 (already inspected,
  // lot change after stock placed, stock consumed, etc.) — show detail verbatim.
  async correctReceipt(
    receiptId: number,
    data: {
      quantity_received: number;
      lot_number?: string;
      heat_number?: string;
      cert_number?: string;
      serial_numbers?: string;
      notes?: string;
      reason: string;
    }
  ) {
    const response = await this.api.patch(`/receiving/receipt/${receiptId}`, data);
    return response.data;
  }

  // Void (soft-delete) a receipt, unwinding everything it propagated. Terminal —
  // a voided receipt is not restorable; re-receive to redo. `reason` is required.
  // Same class of 400/409 refusals as correctReceipt — surface detail verbatim.
  async voidReceipt(receiptId: number, reason: string): Promise<{ message: string }> {
    const response = await this.api.post(`/receiving/receipt/${receiptId}/void`, { reason });
    return response.data;
  }

  // Clear an inspection hold that was ticked by mistake — the NON-destructive way
  // out of the inspection queue, and the counterpart to voidReceipt (which was the
  // only previous exit and un-receives the material entirely, forcing a re-key).
  // The receipt and its lot / heat / cert are kept exactly as keyed; the material
  // posts into inventory and the row leaves the queue. `reason` is required and
  // lands on the tamper-evident audit trail.
  //
  // Role-gated ADMIN / MANAGER / SUPERVISOR / QUALITY — the SAME list as
  // inspectReceiptNew, by owner decision. Withholding this verb from SUPERVISOR
  // did not stop a mis-ticked receipt being released; it only pushed it through
  // Inspect, which records a named inspector and a timestamp for an inspection
  // that never happened. The audited waiver is the strictly more truthful record,
  // so the tier that can pass a lot can also declare it never needed inspecting.
  //
  // Server-GATED, so callers stay non-optimistic: 409 "Receipt is not pending
  // inspection" (any other status — this is also the replay guard, so stock can
  // never be posted twice) and 400 for an orphaned PO line. Surface `detail`
  // verbatim; both messages are actionable.
  async clearReceiptInspection(receiptId: number, data: { reason: string }): Promise<ClearedReceipt> {
    const response = await this.api.post(`/receiving/receipt/${receiptId}/clear-inspection`, data);
    return response.data;
  }

  async inspectReceiptNew(
    receiptId: number,
    data: {
      quantity_accepted: number;
      quantity_rejected: number;
      inspection_method: string;
      defect_type?: string;
      inspection_notes?: string;
    }
  ) {
    const response = await this.api.post(`/receiving/inspect/${receiptId}`, data);
    return response.data;
  }

  async getReceivingHistory(days = 30, status?: string) {
    const response = await this.api.get('/receiving/history', { params: { days, status } });
    return response.data;
  }

  async getReceivingStats(days = 30) {
    const response = await this.api.get('/receiving/stats', { params: { days } });
    return response.data;
  }

  async getReceivingLocations() {
    const response = await this.api.get('/receiving/locations');
    return response.data;
  }

  // ---------------------------------------------------------------------------
  // Thermal receiving-label printing (ProxyBox / WHTP203e bridge).
  //
  // Egress-gated server-side (409 when allow_print_egress is OFF). The print
  // profile routes are admin-only; the read profile 404s until first configured.
  // The ProxyBox API key is WRITE-ONLY — the read shape exposes only
  // api_key_last4 + has_api_key, never a full key.
  // ---------------------------------------------------------------------------

  async printReceiptLabel(receiptId: number, opts?: { copies?: number }): Promise<PrintLabelResponse> {
    const body = opts?.copies != null ? { copies: opts.copies } : {};
    const response = await this.api.post(`/receiving/receipt/${receiptId}/print-label`, body);
    return response.data;
  }

  async getPrintProfile(): Promise<PrintProfile> {
    const response = await this.api.get('/receiving/print-profile');
    return response.data;
  }

  async updatePrintProfile(data: PrintProfileUpdate): Promise<PrintProfile> {
    const response = await this.api.put('/receiving/print-profile', data);
    return response.data;
  }

  // PO Upload & Extraction
  async uploadPOPdf(file: File) {
    const formData = new FormData();
    formData.append('file', file);
    const response = await this.api.post('/po-upload/upload-po', formData, {
      headers: { 'Content-Type': 'multipart/form-data' },
      timeout: 60000, // 60 second timeout for extraction
    });
    return response.data;
  }

  async uploadQuotePdf(file: File) {
    const formData = new FormData();
    formData.append('file', file);
    const response = await this.api.post('/po-upload/upload-quote', formData, {
      headers: { 'Content-Type': 'multipart/form-data' },
      timeout: 60000,
    });
    return response.data;
  }

  async uploadInvoicePdf(file: File) {
    const formData = new FormData();
    formData.append('file', file);
    const response = await this.api.post('/po-upload/upload-invoice', formData, {
      headers: { 'Content-Type': 'multipart/form-data' },
      timeout: 60000,
    });
    return response.data;
  }

  async createPOFromUpload(data: {
    po_number: string;
    vendor_id: number;
    create_vendor?: boolean;
    new_vendor_name?: string;
    new_vendor_code?: string;
    new_vendor_address?: string;
    order_date?: string;
    required_date?: string;
    expected_date?: string;
    payment_terms?: string;
    shipping_method?: string;
    ship_to?: string;
    notes?: string;
    line_items: Array<{
      part_id: number;
      part_number: string;
      description?: string;
      quantity_ordered: number;
      unit_price: number;
      line_total?: number;
      notes?: string;
    }>;
    create_parts?: Array<{
      part_number: string;
      description?: string;
    }>;
    pdf_path: string;
  }) {
    const response = await this.api.post('/po-upload/create-from-upload', data);
    return response.data;
  }

  async searchPartsForPO(query: string, limit = 10) {
    const response = await this.api.get('/po-upload/search-parts', { params: { q: query, limit } });
    return response.data;
  }

  async searchVendorsForPO(query: string, limit = 10) {
    const response = await this.api.get('/po-upload/search-vendors', { params: { q: query, limit } });
    return response.data;
  }

  getPOPdfUrl(path: string) {
    return `${this.api.defaults.baseURL}/po-upload/pdf/${path}`;
  }

  async downloadPOPdf(path: string): Promise<Blob> {
    const response = await this.api.get(`/po-upload/pdf/${path}`, { responseType: 'blob' });
    return response.data;
  }

  // Analytics & BI
  async getKPIDashboard(params?: { period?: string; start_date?: string; end_date?: string; work_center_id?: number }) {
    const response = await this.api.get('/analytics/kpis', { params });
    return response.data;
  }

  async getOEEDetails(params?: {
    period?: string;
    start_date?: string;
    end_date?: string;
    work_center_id?: number;
    granularity?: string;
  }) {
    const response = await this.api.get('/analytics/oee', { params });
    return response.data;
  }

  async getProductionTrends(params?: {
    period?: string;
    start_date?: string;
    end_date?: string;
    group_by?: string;
    granularity?: string;
  }) {
    const response = await this.api.get('/analytics/production-trends', { params });
    return response.data;
  }

  async getCostAnalysis(params?: { period?: string; start_date?: string; end_date?: string; work_order_id?: number }) {
    const response = await this.api.get('/analytics/cost-analysis', { params });
    return response.data;
  }

  async getAnalyticsQualityMetrics(params?: {
    period?: string;
    start_date?: string;
    end_date?: string;
    metric_type?: string;
  }) {
    const response = await this.api.get('/analytics/quality-metrics', { params });
    return response.data;
  }

  async getInventoryTurnover(params?: { period?: string; start_date?: string; end_date?: string; category?: string }) {
    const response = await this.api.get('/analytics/inventory-turnover', { params });
    return response.data;
  }

  async getWorkOrderTimeline(
    workOrderId: number,
    params: {
      category?: import('../types/jobPlanning').TimelineCategory;
      actor_id?: number;
      start_at?: string;
      end_at?: string;
      cursor?: string;
      limit?: number;
    } = {}
  ): Promise<import('../types/jobPlanning').JobTimelineResponse> {
    return (await this.api.get(`/work-orders/${workOrderId}/timeline`, { params })).data;
  }

  /** Part History tab: audited changes to the part, its BOM, routings and visible documents. */
  async getPartHistory(
    partId: number,
    params: import('../types/jobPlanning').TimelineQuery<import('../types/jobPlanning').PartHistoryCategory> = {}
  ): Promise<import('../types/jobPlanning').PartHistoryResponse> {
    return (await this.api.get(`/parts/${partId}/history`, { params })).data;
  }

  async predictDelivery(workOrderId: number): Promise<import('../types/jobPlanning').DeliveryPrediction> {
    const response = await this.api.get(`/analytics/predict/delivery/${workOrderId}`);
    return response.data;
  }

  async getCapacityForecast(weeksAhead = 4) {
    const response = await this.api.get('/analytics/predict/capacity', { params: { weeks_ahead: weeksAhead } });
    return response.data;
  }

  async getInventoryDemandPrediction() {
    const response = await this.api.get('/analytics/predict/inventory-demand');
    return response.data;
  }

  // Custom report builder (types/reportBuilder.ts). Every route is ADMIN / MANAGER except
  // listing templates (any role); the screen is gated on analytics:export, the same set.
  // A 422 / 409 `detail` is a readable string (the interceptor flattens 422 arrays).

  /** The report catalog: every data source and its typed, filterable fields. */
  async getDataSources(): Promise<ReportDataSourceCatalog> {
    const response = await this.api.get<ReportDataSourceCatalog>('/analytics/data-sources');
    return response.data;
  }

  /** Own and shared templates; each carries `definition_errors` when it no longer runs. */
  async listReportTemplates(): Promise<ReportTemplate[]> {
    const response = await this.api.get<ReportTemplate[]>('/analytics/custom-report/templates');
    return response.data;
  }

  /** One template (403 unless it is the caller's own, shared, or the caller is an admin). */
  async getReportTemplate(templateId: number): Promise<ReportTemplate> {
    const response = await this.api.get<ReportTemplate>(`/analytics/custom-report/templates/${templateId}`);
    return response.data;
  }

  async createReportTemplate(template: ReportTemplateCreate): Promise<ReportTemplate> {
    const response = await this.api.post<ReportTemplate>('/analytics/custom-report/templates', template);
    return response.data;
  }

  /** Change a template's name / description / sharing / definition (the author or an Admin). */
  async updateReportTemplate(templateId: number, changes: ReportTemplateUpdate): Promise<ReportTemplate> {
    const response = await this.api.patch<ReportTemplate>(`/analytics/custom-report/templates/${templateId}`, changes);
    return response.data;
  }

  /** Delete a template (the author or an Admin). */
  async deleteReportTemplate(templateId: number): Promise<{ message: string }> {
    const response = await this.api.delete<{ message: string }>(`/analytics/custom-report/templates/${templateId}`);
    return response.data;
  }

  /** Run an ad-hoc report. Bad input is a 422 whose `detail` names the problem. */
  async runCustomReport(request: CustomReportRequest): Promise<CustomReportResult> {
    const response = await this.api.post<CustomReportResult>('/analytics/custom-report', request);
    return response.data;
  }

  /** Run a saved template; 409 when its stored definition no longer runs. */
  async runReportTemplate(templateId: number, limit?: number): Promise<CustomReportResult> {
    const response = await this.api.post<CustomReportResult>(
      `/analytics/custom-report/templates/${templateId}/run`,
      undefined,
      limit === undefined ? undefined : { params: { limit } }
    );
    return response.data;
  }

  /**
   * A template's rows as CSV. 400 past 10,000 rows or with no rows, 409 when the stored
   * definition no longer runs. The filename comes from Content-Disposition, preferring
   * the RFC 5987 `filename*` (a non-ASCII template name) over the ASCII `filename`.
   * A blob request's error body arrives as a Blob, so it is parsed back into JSON here:
   * callers read `error.response.data.detail` exactly as for any other call.
   */
  async exportReportTemplateCsv(templateId: number): Promise<{ blob: Blob; filename: string }> {
    try {
      const response = await this.api.get<Blob>('/analytics/custom-report/export', {
        params: { template_id: templateId, format: 'csv' },
        responseType: 'blob',
      });
      const disposition: string | undefined = response.headers?.['content-disposition'];
      return { blob: response.data, filename: downloadFilename(disposition, 'custom_report.csv') };
    } catch (error) {
      await parseBlobErrorBody(error);
      throw error;
    }
  }

  // Lean Phase 1 (issue #88) — flow / yield / adoption analytics + ship OTD.
  // Backend RBAC: flow, wip-aging, and adoption are ADMIN/MANAGER/SUPERVISOR;
  // fpy and scrap-pareto additionally allow QUALITY; ship-otd is any user.
  // Callers gate their UI accordingly (see Analytics flow view).
  async getFlowMetrics(period = '30d'): Promise<FlowMetricsResponse> {
    const response = await this.api.get<FlowMetricsResponse>('/analytics/flow', { params: { period } });
    return response.data;
  }

  async getWipAging(): Promise<WipAgingResponse> {
    const response = await this.api.get<WipAgingResponse>('/analytics/wip-aging');
    return response.data;
  }

  async getFpyAnalytics(params?: { period?: string; work_center_id?: number; part_id?: number }): Promise<FpyResponse> {
    const response = await this.api.get<FpyResponse>('/analytics/fpy', { params });
    return response.data;
  }

  async getScrapPareto(params?: {
    period?: string;
    work_center_id?: number;
    part_id?: number;
  }): Promise<ScrapParetoResponse> {
    const response = await this.api.get<ScrapParetoResponse>('/analytics/scrap-pareto', { params });
    return response.data;
  }

  async getAdoptionMetrics(period = '30d'): Promise<AdoptionMetricsResponse> {
    const response = await this.api.get<AdoptionMetricsResponse>('/analytics/adoption', { params: { period } });
    return response.data;
  }

  async getShipOtdReport(params?: {
    period?: string;
    start_date?: string;
    end_date?: string;
  }): Promise<ShipOtdReportResponse> {
    const response = await this.api.get<ShipOtdReportResponse>('/reports/ship-otd', { params });
    return response.data;
  }

  // Scrap reason codes (Lean Phase 1) — company-managed scrap vocabulary.
  // Reads are any authenticated user (the pickers); writes are
  // ADMIN/MANAGER/QUALITY (mirrors backend SCRAP_REASON_WRITE_ROLES).
  async getScrapReasonCodes(params?: { category?: string; include_inactive?: boolean }): Promise<ScrapReasonCode[]> {
    const response = await this.api.get<ScrapReasonCode[]>('/quality/scrap-reason-codes', { params });
    return response.data;
  }

  async createScrapReasonCode(data: {
    code: string;
    name: string;
    category?: string;
    description?: string | null;
    is_active?: boolean;
    display_order?: number;
  }): Promise<ScrapReasonCode> {
    const response = await this.api.post<ScrapReasonCode>('/quality/scrap-reason-codes', data);
    return response.data;
  }

  async updateScrapReasonCode(
    id: number,
    data: {
      code?: string;
      name?: string;
      category?: string;
      description?: string | null;
      is_active?: boolean;
      display_order?: number;
    }
  ): Promise<ScrapReasonCode> {
    const response = await this.api.put<ScrapReasonCode>(`/quality/scrap-reason-codes/${id}`, data);
    return response.data;
  }

  async listImportBatches(entity?: string, offset = 0): Promise<import('../types/importBatch').ImportBatchHistory> {
    return (await this.api.get('/import/batches', { params: { entity, offset } })).data;
  }

  async getImportBatch(id: number, rowOffset = 0): Promise<import('../types/importBatch').ImportBatch> {
    return (await this.api.get(`/import/batches/${id}`, { params: { row_offset: rowOffset } })).data;
  }

  async downloadFailedImportRows(id: number): Promise<Blob> {
    return (await this.api.get(`/import/batches/${id}/failed-rows.csv`, { responseType: 'blob' })).data;
  }

  private async mutateImportBatch(path: string, data: FormData): Promise<import('../types/importBatch').ImportBatch> {
    // A file reviewed in company A must never be replayed in company B by the
    // shared 401 interceptor while a tenant switch is in progress.
    const token = this.token;
    if (!token) throw new Error('Sign in before changing an import batch.');
    const response = await fetch(`${API_BASE_URL.replace(/\/$/, '')}/import/batches${path}`, {
      method: 'POST',
      credentials: 'omit',
      body: data,
      headers: { Authorization: `Bearer ${token}`, 'X-Requested-With': 'XMLHttpRequest' },
    });
    if (!response.ok) {
      const error = await response
        .json()
        .catch(() => ({ detail: 'Import request failed. Refresh its receipt before continuing.' }));
      throw Object.assign(new Error(typeof error.detail === 'string' ? error.detail : 'Import request failed'), {
        response: { status: response.status, data: error },
      });
    }
    return response.json();
  }

  async prepareImportBatch(entity: string, file: File, requestKey: string, defaultPassword = '') {
    const data = new FormData();
    data.append('entity', entity);
    data.append('file', file);
    data.append('request_key', requestKey);
    if (defaultPassword) data.append('default_password', defaultPassword);
    return this.mutateImportBatch('/prepare', data);
  }

  async commitImportBatch(id: number, version: number, credentialsFile?: File | null, defaultPassword = '') {
    const data = new FormData();
    data.append('expected_version', String(version));
    if (credentialsFile) data.append('credentials_file', credentialsFile);
    if (defaultPassword) data.append('default_password', defaultPassword);
    return this.mutateImportBatch(`/${id}/commit`, data);
  }

  async correctImportBatch(id: number, version: number, file: File, defaultPassword = '') {
    const data = new FormData();
    data.append('expected_version', String(version));
    data.append('file', file);
    if (defaultPassword) data.append('default_password', defaultPassword);
    return this.mutateImportBatch(`/${id}/corrections`, data);
  }

  // Search
  async search(
    query: string,
    type?: string,
    page?: { offset?: number; limit?: number }
  ): Promise<import('../types/search').EntitySearchResponse> {
    const response = await this.api.get('/search/', { params: { q: query, types: type, ...page } });
    return response.data;
  }

  async getRecentItems() {
    const response = await this.api.get('/search/recent');
    return response.data;
  }

  // OEE Tracking
  async getOEERecords(params?: {
    work_center_id?: number;
    date_from?: string;
    date_to?: string;
    shift?: string;
    shift_id?: number;
    skip?: number;
    limit?: number;
  }) {
    const response = await this.api.get('/oee/records', { params });
    return response.data;
  }

  async getOEERecord(id: number) {
    const response = await this.api.get(`/oee/records/${id}`);
    return response.data;
  }

  async createOEERecord(data: any) {
    const response = await this.api.post('/oee/records', data);
    return response.data;
  }

  async updateOEERecord(id: number, data: any) {
    const response = await this.api.put(`/oee/records/${id}`, data);
    return response.data;
  }

  async deleteOEERecord(id: number) {
    const response = await this.api.delete(`/oee/records/${id}`);
    return response.data;
  }

  async autoCalculateOEE(workCenterId: number, params?: { record_date?: string; shift_id?: number; shift?: string }) {
    const response = await this.api.post(`/oee/calculate/${workCenterId}`, null, { params });
    return response.data;
  }

  async getOEEDashboard(params?: { period?: string }) {
    const response = await this.api.get('/oee/dashboard', { params });
    return response.data;
  }

  async getOEETrends(params?: { work_center_id?: number; period?: string }) {
    const response = await this.api.get('/oee/trends', { params });
    return response.data;
  }

  async getOEESixBigLosses(workCenterId: number, params?: { period?: string }) {
    const response = await this.api.get(`/oee/six-big-losses/${workCenterId}`, { params });
    return response.data;
  }

  async getOEETargets() {
    const response = await this.api.get('/oee/targets');
    return response.data;
  }

  async createOEETarget(data: any) {
    const response = await this.api.post('/oee/targets', data);
    return response.data;
  }

  async updateOEETarget(id: number, data: any) {
    const response = await this.api.put(`/oee/targets/${id}`, data);
    return response.data;
  }

  async deleteOEETarget(id: number) {
    const response = await this.api.delete(`/oee/targets/${id}`);
    return response.data;
  }

  // Downtime Tracking
  async getDowntimeEvents(params?: {
    work_center_id?: number;
    category?: string;
    planned_type?: string;
    date_from?: string;
    date_to?: string;
    active_only?: boolean;
  }) {
    const response = await this.api.get('/downtime/', { params });
    return response.data;
  }

  async getDowntimeEvent(id: number) {
    const response = await this.api.get(`/downtime/${id}`);
    return response.data;
  }

  async getActiveDowntime() {
    const response = await this.api.get('/downtime/active');
    return response.data;
  }

  async createDowntimeEvent(data: any) {
    const response = await this.api.post('/downtime/', data);
    return response.data;
  }

  async updateDowntimeEvent(id: number, data: any) {
    const response = await this.api.put(`/downtime/${id}`, data);
    return response.data;
  }

  async resolveDowntimeEvent(id: number, data: any) {
    const response = await this.api.post(`/downtime/${id}/resolve`, data);
    return response.data;
  }

  async getDowntimeSummary(params?: { date_from?: string; date_to?: string; work_center_id?: number }) {
    const response = await this.api.get('/downtime/summary', { params });
    return response.data;
  }

  async getDowntimeByWorkCenter(params?: { date_from?: string; date_to?: string }) {
    const response = await this.api.get('/downtime/by-work-center', { params });
    return response.data;
  }

  async getDowntimeReasonCodes(params?: { category?: string; active_only?: boolean }) {
    const response = await this.api.get('/downtime/reason-codes', { params });
    return response.data;
  }

  async createDowntimeReasonCode(data: any) {
    const response = await this.api.post('/downtime/reason-codes', data);
    return response.data;
  }

  async updateDowntimeReasonCode(id: number, data: any) {
    const response = await this.api.put(`/downtime/reason-codes/${id}`, data);
    return response.data;
  }

  // Job Costing
  async getJobCosts(params?: Record<string, any>) {
    const response = await this.api.get('/job-costs/', { params });
    return response.data;
  }

  async getJobCost(id: number) {
    const response = await this.api.get(`/job-costs/${id}`);
    return response.data;
  }

  async createJobCost(data: any) {
    const response = await this.api.post('/job-costs/', data);
    return response.data;
  }

  async updateJobCost(id: number, data: any) {
    const response = await this.api.put(`/job-costs/${id}`, data);
    return response.data;
  }

  async getJobCostSummary() {
    const response = await this.api.get('/job-costs/summary');
    return response.data;
  }

  async getJobCostEntries(jobCostId: number) {
    const response = await this.api.get(`/job-costs/${jobCostId}/entries`);
    return response.data;
  }

  async addJobCostEntry(jobCostId: number, data: any) {
    const response = await this.api.post(`/job-costs/${jobCostId}/entries`, data);
    return response.data;
  }

  async deleteJobCostEntry(jobCostId: number, entryId: number) {
    const response = await this.api.delete(`/job-costs/${jobCostId}/entries/${entryId}`);
    return response.data;
  }

  async recalculateJobCost(jobCostId: number) {
    const response = await this.api.post(`/job-costs/${jobCostId}/calculate`);
    return response.data;
  }

  async getJobCostVarianceReport(jobCostId: number) {
    const response = await this.api.get(`/job-costs/${jobCostId}/variance-report`);
    return response.data;
  }

  // Tool & Fixture Management
  async getToolDashboard() {
    const response = await this.api.get('/tool-management/tools/dashboard');
    return response.data;
  }

  async getTools(params?: {
    status?: string;
    tool_type?: string;
    search?: string;
    include_inactive?: boolean;
    ownership?: OwnershipType;
  }) {
    const response = await this.api.get('/tool-management/tools/', { params });
    return response.data;
  }

  async getTool(id: number) {
    const response = await this.api.get(`/tool-management/tools/${id}`);
    return response.data;
  }

  async createTool(data: any) {
    const response = await this.api.post('/tool-management/tools/', data);
    return response.data;
  }

  async updateTool(id: number, data: any) {
    const response = await this.api.put(`/tool-management/tools/${id}`, data);
    return response.data;
  }

  async retireTool(id: number) {
    const response = await this.api.delete(`/tool-management/tools/${id}`);
    return response.data;
  }

  async checkoutTool(id: number, data: any) {
    const response = await this.api.post(`/tool-management/tools/${id}/checkout`, data);
    return response.data;
  }

  async checkinTool(id: number, data: any) {
    const response = await this.api.post(`/tool-management/tools/${id}/checkin`, data);
    return response.data;
  }

  async logToolUsage(id: number, data: any) {
    const response = await this.api.post(`/tool-management/tools/${id}/log-usage`, data);
    return response.data;
  }

  async getToolHistory(id: number) {
    const response = await this.api.get(`/tool-management/tools/${id}/history`);
    return response.data;
  }

  async getToolsCheckedOut() {
    const response = await this.api.get('/tool-management/tools/checked-out');
    return response.data;
  }

  async getToolsReplacementDue() {
    const response = await this.api.get('/tool-management/tools/replacement-due');
    return response.data;
  }

  async getToolsInspectionDue() {
    const response = await this.api.get('/tool-management/tools/inspection-due');
    return response.data;
  }

  // Preventive Maintenance
  async getMaintenanceSchedules(params?: { work_center_id?: number; asset_id?: number; is_active?: boolean }) {
    const response = await this.api.get('/maintenance/schedules', { params });
    return response.data;
  }

  async getMaintenanceSchedule(id: number) {
    const response = await this.api.get(`/maintenance/schedules/${id}`);
    return response.data;
  }

  async createMaintenanceSchedule(data: any) {
    const response = await this.api.post('/maintenance/schedules', data);
    return response.data;
  }

  /** Only the fields sent change; the target never does. Admin / Manager / Supervisor. */
  async updateMaintenanceSchedule(id: number, data: MaintenanceScheduleUpdate): Promise<MaintenanceSchedule> {
    const response = await this.api.put<MaintenanceSchedule>(`/maintenance/schedules/${id}`, data);
    return response.data;
  }

  async deleteMaintenanceSchedule(id: number) {
    const response = await this.api.delete(`/maintenance/schedules/${id}`);
    return response.data;
  }

  async getMaintenanceWorkOrders(params?: {
    status?: string;
    work_center_id?: number;
    asset_id?: number;
    maintenance_type?: string;
    start_date?: string;
    end_date?: string;
  }) {
    const response = await this.api.get('/maintenance/work-orders', { params });
    return response.data;
  }

  async getMaintenanceWorkOrder(id: number): Promise<MaintenanceWorkOrder> {
    const response = await this.api.get<MaintenanceWorkOrder>(`/maintenance/work-orders/${id}`);
    return response.data;
  }

  /** The log entries filed against one maintenance work order, newest first. */
  async getMaintenanceWorkOrderLogs(id: number, limit?: number): Promise<MaintenanceWorkOrderLogs> {
    const response = await this.api.get<MaintenanceWorkOrderLogs>(`/maintenance/work-orders/${id}/logs`, {
      params: { limit },
    });
    return response.data;
  }

  async createMaintenanceWorkOrder(data: any) {
    const response = await this.api.post('/maintenance/work-orders', data);
    return response.data;
  }

  async updateMaintenanceWorkOrder(id: number, data: any) {
    const response = await this.api.put(`/maintenance/work-orders/${id}`, data);
    return response.data;
  }

  async startMaintenanceWorkOrder(id: number) {
    const response = await this.api.post(`/maintenance/work-orders/${id}/start`);
    return response.data;
  }

  /** Completing a work order with a `schedule_id` advances that PM schedule (`schedule_next_due_date`). */
  async completeMaintenanceWorkOrder(id: number, data: any): Promise<MaintenanceWorkOrderCompleted> {
    const response = await this.api.post<MaintenanceWorkOrderCompleted>(
      `/maintenance/work-orders/${id}/complete`,
      data
    );
    return response.data;
  }

  async getOverdueMaintenanceWorkOrders() {
    const response = await this.api.get('/maintenance/work-orders/overdue');
    return response.data;
  }

  async getMaintenanceCalendar(start_date: string, end_date: string) {
    const response = await this.api.get('/maintenance/calendar', { params: { start_date, end_date } });
    return response.data;
  }

  async getMaintenanceDashboard() {
    const response = await this.api.get('/maintenance/dashboard');
    return response.data;
  }

  /** A work center's maintenance log entries, newest first. */
  async getMaintenanceHistory(work_center_id: number, limit?: number): Promise<MaintenanceWorkCenterHistory> {
    const response = await this.api.get<MaintenanceWorkCenterHistory>(`/maintenance/history/${work_center_id}`, {
      params: { limit },
    });
    return response.data;
  }

  /** File a log entry against a maintenance work order (no target: the server takes the work order's). */
  async createMaintenanceLog(data: MaintenanceLogCreate): Promise<MaintenanceLogEntry> {
    const response = await this.api.post<MaintenanceLogEntry>('/maintenance/log', data);
    return response.data;
  }

  // Equipment assets: non-production machines (forklifts, compressors, a manual mill) that
  // are maintained but never scheduled, dispatched or counted in OEE. Reads open; writes are
  // the planning roles. Retiring is is_active=false (DELETE), never a physical delete.
  async getMaintenanceAssets(params?: { include_inactive?: boolean; search?: string }): Promise<MaintenanceAsset[]> {
    const response = await this.api.get<MaintenanceAsset[]>('/maintenance/assets', { params });
    return response.data;
  }

  async createMaintenanceAsset(data: MaintenanceAssetInput): Promise<MaintenanceAsset> {
    const response = await this.api.post<MaintenanceAsset>('/maintenance/assets', data);
    return response.data;
  }

  // `version` is the CAS: 409 when someone else saved first.
  async updateMaintenanceAsset(id: number, data: MaintenanceAssetUpdate): Promise<MaintenanceAsset> {
    const response = await this.api.put<MaintenanceAsset>(`/maintenance/assets/${id}`, data);
    return response.data;
  }

  async retireMaintenanceAsset(id: number): Promise<MaintenanceAsset> {
    const response = await this.api.delete<MaintenanceAsset>(`/maintenance/assets/${id}`);
    return response.data;
  }

  /** An equipment asset's maintenance log entries, newest first. */
  async getMaintenanceAssetHistory(id: number, limit?: number): Promise<MaintenanceAssetHistory> {
    const response = await this.api.get<MaintenanceAssetHistory>(`/maintenance/assets/${id}/history`, {
      params: { limit },
    });
    return response.data;
  }

  // PM schedule import (template `maintenance-schedules`, one row per task). Preview writes
  // nothing; commit echoes the preview's source_hash and is all-or-nothing (409 with
  // `detail.errors` on any row error).
  async previewPmScheduleImport(file: File): Promise<PmImportResponse> {
    const formData = new FormData();
    formData.append('file', file);
    const response = await this.api.post<PmImportResponse>('/maintenance/schedules/import/preview', formData, {
      headers: { 'Content-Type': 'multipart/form-data' },
      timeout: importTimeout(true),
    });
    return response.data;
  }

  async commitPmScheduleImport(file: File, expectedSourceHash: string): Promise<PmImportResponse> {
    const formData = new FormData();
    formData.append('file', file);
    formData.append('expected_source_hash', expectedSourceHash);
    const response = await this.api.post<PmImportResponse>('/maintenance/schedules/import/commit', formData, {
      headers: { 'Content-Type': 'multipart/form-data' },
      timeout: importTimeout(false),
    });
    return response.data;
  }

  // Operator Certifications
  async getCertificationsDashboard() {
    const response = await this.api.get('/certifications/certifications/dashboard');
    return response.data;
  }

  async getCertifications(params?: {
    user_id?: number;
    status?: string;
    expiring_within_days?: number;
    skip?: number;
    limit?: number;
  }) {
    const response = await this.api.get('/certifications/certifications/', { params });
    return response.data;
  }

  async getCertification(id: number) {
    const response = await this.api.get(`/certifications/certifications/${id}`);
    return response.data;
  }

  async createCertification(data: any) {
    const response = await this.api.post('/certifications/certifications/', data);
    return response.data;
  }

  async updateCertification(id: number, data: any) {
    const response = await this.api.put(`/certifications/certifications/${id}`, data);
    return response.data;
  }

  async deleteCertification(id: number) {
    const response = await this.api.delete(`/certifications/certifications/${id}`);
    return response.data;
  }

  async getExpiringCertifications(params?: { days?: number }) {
    const response = await this.api.get('/certifications/certifications/expiring', { params });
    return response.data;
  }

  async getUserCertifications(userId: number) {
    const response = await this.api.get(`/certifications/certifications/user/${userId}`);
    return response.data;
  }

  async getTrainingRecords(params?: { user_id?: number; status?: string }) {
    const response = await this.api.get('/certifications/training/', { params });
    return response.data;
  }

  async createTrainingRecord(data: any) {
    const response = await this.api.post('/certifications/training/', data);
    return response.data;
  }

  async updateTrainingRecord(id: number, data: any) {
    const response = await this.api.put(`/certifications/training/${id}`, data);
    return response.data;
  }

  async getSkillMatrix(params?: { user_id?: number; work_center_id?: number }) {
    const response = await this.api.get('/certifications/skill-matrix/', { params });
    return response.data;
  }

  async createSkillMatrixEntry(data: any) {
    const response = await this.api.post('/certifications/skill-matrix/', data);
    return response.data;
  }

  async updateSkillMatrixEntry(id: number, data: any) {
    const response = await this.api.put(`/certifications/skill-matrix/${id}`, data);
    return response.data;
  }

  // Engineering Change Orders
  async getECODashboard() {
    const response = await this.api.get('/eco/eco/dashboard');
    return response.data;
  }

  async getECOs(params?: {
    status?: string;
    priority?: string;
    eco_type?: string;
    requestor_id?: number;
    /** Only ECOs whose `affected_parts` names this part (404 when the part is not this company's). */
    part_id?: number;
    skip?: number;
    limit?: number;
  }) {
    const response = await this.api.get('/eco/eco/', { params });
    return response.data;
  }

  async getECO(id: number) {
    const response = await this.api.get(`/eco/eco/${id}`);
    return response.data;
  }

  async createECO(data: any) {
    const response = await this.api.post('/eco/eco/', data);
    return response.data;
  }

  async updateECO(id: number, data: any) {
    const response = await this.api.put(`/eco/eco/${id}`, data);
    return response.data;
  }

  async submitECO(id: number) {
    const response = await this.api.post(`/eco/eco/${id}/submit`);
    return response.data;
  }

  async approveECO(id: number, data?: any) {
    const response = await this.api.post(`/eco/eco/${id}/approve`, data);
    return response.data;
  }

  async rejectECO(id: number, data?: any) {
    const response = await this.api.post(`/eco/eco/${id}/reject`, data);
    return response.data;
  }

  async implementECO(id: number) {
    const response = await this.api.post(`/eco/eco/${id}/implement`);
    return response.data;
  }

  async completeECO(id: number) {
    const response = await this.api.post(`/eco/eco/${id}/complete`);
    return response.data;
  }

  async getECOApprovals(ecoId: number) {
    const response = await this.api.get(`/eco/eco/${ecoId}/approvals`);
    return response.data;
  }

  async addECOApproval(ecoId: number, data: any) {
    const response = await this.api.post(`/eco/eco/${ecoId}/approvals`, data);
    return response.data;
  }

  async addECOTask(ecoId: number, data: any) {
    const response = await this.api.post(`/eco/eco/${ecoId}/tasks`, data);
    return response.data;
  }

  async updateECOTask(ecoId: number, taskId: number, data: any) {
    const response = await this.api.put(`/eco/eco/${ecoId}/tasks/${taskId}`, data);
    return response.data;
  }

  async getECOAffectedItems(ecoId: number) {
    const response = await this.api.get(`/eco/eco/affected-items/${ecoId}`);
    return response.data;
  }

  // SPC (Statistical Process Control)
  //
  // Every method below returns `response.data` — the UNWRAPPED payload. Consume the
  // return value directly; a second `.data` yields `undefined` (and for the bare-array
  // routes an `xs.data?.results || xs.data || []` fallback silently collapses to `[]`,
  // which is exactly how the SPC page shipped an always-empty characteristic list).
  // The declared return types below make that mistake a compile error.
  async getSPCDashboard(): Promise<SPCDashboard> {
    const response = await this.api.get<SPCDashboard>('/spc/dashboard');
    return response.data;
  }

  // Backend filter param is `is_active` (see backend/app/api/endpoints/spc.py list_characteristics).
  // Returns a BARE ARRAY ordered by name — no envelope, no `results` key, no total.
  //
  // ⚠️ The route defaults to `limit=100` (max 500). Because there is no envelope, nothing
  // in the response says the set was truncated: past the 100th characteristic by name the
  // rest silently vanish AND the caller renders that 100 as if it were the total. When no
  // explicit `limit` is passed this pages through to completion — same shape as `getParts`
  // above, for the same reason.
  async getSPCCharacteristics(params?: {
    skip?: number;
    limit?: number;
    part_id?: number;
    is_active?: boolean;
  }): Promise<SPCCharacteristic[]> {
    if (params?.limit) {
      const response = await this.api.get<SPCCharacteristic[]>('/spc/characteristics', { params });
      return response.data;
    }

    const pageSize = 500;
    const all: SPCCharacteristic[] = [];
    let skip = params?.skip ?? 0;

    while (true) {
      const response = await this.api.get<SPCCharacteristic[]>('/spc/characteristics', {
        params: { ...params, skip, limit: pageSize },
      });
      all.push(...response.data);
      if (response.data.length < pageSize) break;
      skip += pageSize;
    }

    return all;
  }

  async getSPCCharacteristic(id: number): Promise<SPCCharacteristic> {
    const response = await this.api.get<SPCCharacteristic>(`/spc/characteristics/${id}`);
    return response.data;
  }

  async createSPCCharacteristic(data: SPCCharacteristicCreate): Promise<SPCCharacteristic> {
    const response = await this.api.post<SPCCharacteristic>('/spc/characteristics', data);
    return response.data;
  }

  async updateSPCCharacteristic(id: number, data: SPCCharacteristicUpdate): Promise<SPCCharacteristic> {
    const response = await this.api.put<SPCCharacteristic>(`/spc/characteristics/${id}`, data);
    return response.data;
  }

  /**
   * Body is the `{measurements: [...]}` WRAPPER — a flat measurement 422s with
   * `{"loc":["measurements"],"msg":"Field required"}`. The server validates every
   * distinct characteristic/work-order id before the first insert, so a whole subgroup
   * can be posted atomically. `measured_by` is not accepted (the server stamps it).
   */
  async addSPCMeasurements(data: SPCMeasurementBatchCreate): Promise<SPCMeasurement[]> {
    const response = await this.api.post<SPCMeasurement[]>('/spc/measurements', data);
    return response.data;
  }

  /**
   * ⚠️ Ordered `subgroup_number ASC, sample_number ASC` and THEN limited, so `limit`
   * takes the OLDEST rows, not the newest. There is no `offset` and no `order` param,
   * and `limit` is capped at 5000 — so "fetch a big window and slice the tail" is not a
   * fix, it just moves the cliff. The only way to reach the newest rows on a
   * characteristic with a long history is `start_date`: bound the window by time first,
   * then slice. `start_date`/`end_date` are parsed with `datetime.fromisoformat` and
   * compared against a NAIVE UTC column, so pass a naive UTC ISO string (no trailing `Z`).
   */
  async getSPCMeasurements(
    characteristicId: number,
    params?: { start_date?: string; end_date?: string; limit?: number }
  ): Promise<SPCMeasurement[]> {
    const response = await this.api.get<SPCMeasurement[]>(`/spc/measurements/${characteristicId}`, { params });
    return response.data;
  }

  // The only server param is `last_n_subgroups` (default 50); `chart_type`/`limit` were
  // never read server-side. Returns an OBJECT: {characteristic, chart_points, control_limits}.
  async getSPCChartData(characteristicId: number, params?: { last_n_subgroups?: number }): Promise<SPCChartData> {
    const response = await this.api.get<SPCChartData>(`/spc/chart-data/${characteristicId}`, { params });
    return response.data;
  }

  /**
   * ADMIN/MANAGER/QUALITY only. Supersedes the prior `is_current` limits AND rewrites
   * `is_out_of_control` / `violation_rules` in place on historical measurements in the
   * window — a server-GATED, evidence-mutating action, so keep its UI non-optimistic.
   */
  async calculateSPCControlLimits(
    characteristicId: number,
    params?: { last_n_subgroups?: number }
  ): Promise<SPCControlLimit> {
    const response = await this.api.post<SPCControlLimit>(
      `/spc/control-limits/${characteristicId}/calculate`,
      undefined,
      { params }
    );
    return response.data;
  }

  // 200 with a JSON `null` body when no limits have been calculated yet — not an error.
  async getSPCControlLimits(characteristicId: number): Promise<SPCControlLimit | null> {
    const response = await this.api.get<SPCControlLimit | null>(`/spc/control-limits/${characteristicId}`);
    return response.data;
  }

  // 400 "USL and LSL must be defined to run capability study" unless BOTH spec limits are set.
  async runSPCCapabilityStudy(
    characteristicId: number,
    params?: { last_n_subgroups?: number }
  ): Promise<SPCCapability> {
    const response = await this.api.post<SPCCapability>(`/spc/capability-study/${characteristicId}`, undefined, {
      params,
    });
    return response.data;
  }

  // 200 with a JSON `null` body when no study has been run. Returns the LATEST study.
  async getSPCCapability(characteristicId: number): Promise<SPCCapability | null> {
    const response = await this.api.get<SPCCapability | null>(`/spc/capability/${characteristicId}`);
    return response.data;
  }

  async getSPCOutOfControl(): Promise<SPCOutOfControlAlert[]> {
    const response = await this.api.get<SPCOutOfControlAlert[]>('/spc/out-of-control');
    return response.data;
  }

  // Returns an OBJECT. Recomputed live over ALL subgroups against the current limits,
  // so it can legitimately disagree with the stored per-measurement OOC flags.
  async getSPCViolations(characteristicId: number): Promise<SPCViolationsResponse> {
    const response = await this.api.get<SPCViolationsResponse>(`/spc/violations/${characteristicId}`);
    return response.data;
  }

  // Customer Complaints & RMA
  async getComplaintsDashboard() {
    const response = await this.api.get('/complaints/complaints/dashboard');
    return response.data;
  }

  async getComplaints(params?: {
    status?: string;
    severity?: string;
    customer_id?: number;
    skip?: number;
    limit?: number;
  }) {
    const response = await this.api.get('/complaints/complaints/', { params });
    return response.data;
  }

  async getComplaint(id: number) {
    const response = await this.api.get(`/complaints/complaints/${id}`);
    return response.data;
  }

  async createComplaint(data: any) {
    const response = await this.api.post('/complaints/complaints/', data);
    return response.data;
  }

  async updateComplaint(id: number, data: any) {
    const response = await this.api.put(`/complaints/complaints/${id}`, data);
    return response.data;
  }

  async investigateComplaint(id: number, data: any) {
    const response = await this.api.post(`/complaints/complaints/${id}/investigate`, data);
    return response.data;
  }

  async resolveComplaint(id: number, data: any) {
    const response = await this.api.post(`/complaints/complaints/${id}/resolve`, data);
    return response.data;
  }

  async closeComplaint(id: number, data?: any) {
    const response = await this.api.post(`/complaints/complaints/${id}/close`, data);
    return response.data;
  }

  async createNCRFromComplaint(complaintId: number) {
    const response = await this.api.post(`/complaints/complaints/${complaintId}/create-ncr`);
    return response.data;
  }

  async createCARFromComplaint(complaintId: number) {
    const response = await this.api.post(`/complaints/complaints/${complaintId}/create-car`);
    return response.data;
  }

  async get8DReport(complaintId: number) {
    const response = await this.api.get(`/complaints/complaints/8d-report/${complaintId}`);
    return response.data;
  }

  async getRMAs(params?: { status?: string; customer_id?: number }) {
    const response = await this.api.get('/complaints/rma/', { params });
    return response.data;
  }

  async getRMA(id: number) {
    const response = await this.api.get(`/complaints/rma/${id}`);
    return response.data;
  }

  async createRMA(data: any) {
    const response = await this.api.post('/complaints/rma/', data);
    return response.data;
  }

  async updateRMA(id: number, data: any) {
    const response = await this.api.put(`/complaints/rma/${id}`, data);
    return response.data;
  }

  async approveRMA(id: number) {
    const response = await this.api.post(`/complaints/rma/${id}/approve`);
    return response.data;
  }

  async denyRMA(id: number, data?: any) {
    const response = await this.api.post(`/complaints/rma/${id}/deny`, data);
    return response.data;
  }

  async receiveRMA(id: number, data?: any) {
    const response = await this.api.post(`/complaints/rma/${id}/receive`, data);
    return response.data;
  }

  async inspectRMA(id: number, data?: any) {
    const response = await this.api.post(`/complaints/rma/${id}/inspect`, data);
    return response.data;
  }

  async disposeRMA(id: number, data?: any) {
    const response = await this.api.post(`/complaints/rma/${id}/dispose`, data);
    return response.data;
  }

  // Supplier Scorecards
  async getSupplierScorecardsDashboard() {
    const response = await this.api.get('/supplier-scorecards/supplier-scorecards/dashboard');
    return response.data;
  }

  async getSupplierRanking() {
    const response = await this.api.get('/supplier-scorecards/supplier-scorecards/ranking');
    return response.data;
  }

  async getSupplierScorecards(params?: { vendor_id?: number; period?: string; skip?: number; limit?: number }) {
    const response = await this.api.get('/supplier-scorecards/supplier-scorecards/', { params });
    return response.data;
  }

  async getSupplierScorecard(id: number) {
    const response = await this.api.get(`/supplier-scorecards/supplier-scorecards/${id}`);
    return response.data;
  }

  async createSupplierScorecard(data: any) {
    const response = await this.api.post('/supplier-scorecards/supplier-scorecards/', data);
    return response.data;
  }

  async updateSupplierScorecard(id: number, data: any) {
    const response = await this.api.put(`/supplier-scorecards/supplier-scorecards/${id}`, data);
    return response.data;
  }

  async calculateSupplierScorecard(vendorId: number) {
    const response = await this.api.post(`/supplier-scorecards/supplier-scorecards/calculate/${vendorId}`);
    return response.data;
  }

  async getSupplierHistory(vendorId: number) {
    const response = await this.api.get(`/supplier-scorecards/supplier-scorecards/vendor/${vendorId}/history`);
    return response.data;
  }

  async getSupplierAudits(params?: { vendor_id?: number; status?: string }) {
    const response = await this.api.get('/supplier-scorecards/supplier-audits/', { params });
    return response.data;
  }

  async getSupplierAuditsDueSoon() {
    const response = await this.api.get('/supplier-scorecards/supplier-audits/due-soon');
    return response.data;
  }

  async createSupplierAudit(data: any) {
    const response = await this.api.post('/supplier-scorecards/supplier-audits/', data);
    return response.data;
  }

  async updateSupplierAudit(id: number, data: any) {
    const response = await this.api.put(`/supplier-scorecards/supplier-audits/${id}`, data);
    return response.data;
  }

  async getApprovedSuppliers(params?: { vendor_id?: number; status?: string }) {
    const response = await this.api.get('/supplier-scorecards/approved-suppliers/', { params });
    return response.data;
  }

  async getApprovedSupplier(id: number) {
    const response = await this.api.get(`/supplier-scorecards/approved-suppliers/${id}`);
    return response.data;
  }

  async createApprovedSupplier(data: any) {
    const response = await this.api.post('/supplier-scorecards/approved-suppliers/', data);
    return response.data;
  }

  async updateApprovedSupplier(id: number, data: any) {
    const response = await this.api.put(`/supplier-scorecards/approved-suppliers/${id}`, data);
    return response.data;
  }

  // ============ QMS Standards ============

  async getQMSStandards(activeOnly: boolean = true) {
    const response = await this.api.get('/qms-standards/', { params: { active_only: activeOnly } });
    return response.data;
  }

  async getQMSStandard(id: number) {
    const response = await this.api.get(`/qms-standards/${id}`);
    return response.data;
  }

  async createQMSStandard(data: any) {
    const response = await this.api.post('/qms-standards/', data);
    return response.data;
  }

  async updateQMSStandard(id: number, data: any) {
    const response = await this.api.put(`/qms-standards/${id}`, data);
    return response.data;
  }

  async deleteQMSStandard(id: number) {
    const response = await this.api.delete(`/qms-standards/${id}`);
    return response.data;
  }

  async getQMSClauses(standardId: number) {
    const response = await this.api.get(`/qms-standards/${standardId}/clauses`);
    return response.data;
  }

  async createQMSClause(standardId: number, data: any) {
    const response = await this.api.post(`/qms-standards/${standardId}/clauses`, data);
    return response.data;
  }

  async bulkCreateQMSClauses(standardId: number, clauses: any[]) {
    const response = await this.api.post(`/qms-standards/${standardId}/clauses/bulk`, { clauses });
    return response.data;
  }

  async updateQMSClause(clauseId: number, data: any) {
    const response = await this.api.put(`/qms-standards/clauses/${clauseId}`, data);
    return response.data;
  }

  async deleteQMSClause(clauseId: number) {
    const response = await this.api.delete(`/qms-standards/clauses/${clauseId}`);
    return response.data;
  }

  async addQMSEvidence(clauseId: number, data: any) {
    const response = await this.api.post(`/qms-standards/clauses/${clauseId}/evidence`, data);
    return response.data;
  }

  async updateQMSEvidence(evidenceId: number, data: any) {
    const response = await this.api.put(`/qms-standards/evidence/${evidenceId}`, data);
    return response.data;
  }

  async deleteQMSEvidence(evidenceId: number) {
    const response = await this.api.delete(`/qms-standards/evidence/${evidenceId}`);
    return response.data;
  }

  async uploadQMSPdf(standardId: number, formData: FormData) {
    const response = await this.api.post(`/qms-standards/${standardId}/upload-pdf`, formData, {
      headers: { 'Content-Type': 'multipart/form-data' },
      timeout: 120000,
    });
    return response.data;
  }

  async getQMSAuditReadiness() {
    const response = await this.api.get('/qms-standards/audit-readiness');
    return response.data;
  }

  async getClauseAutoEvidence(clauseId: number) {
    const response = await this.api.get(`/qms-standards/clauses/${clauseId}/auto-evidence`);
    return response.data;
  }

  async autoLinkStandard(standardId: number) {
    const response = await this.api.post(`/qms-standards/${standardId}/auto-link`);
    return response.data;
  }

  // Generic get method for flexibility
  async get<T = any>(url: string, config?: { params?: Record<string, any> }): Promise<{ data: T }> {
    const response = await this.api.get<T>(url, config);
    return { data: response.data };
  }

  // Generic post method for flexibility
  async post<T = any>(url: string, data?: any): Promise<{ data: T }> {
    const response = await this.api.post<T>(url, data);
    return { data: response.data };
  }

  // Generic put method for flexibility
  async put<T = any>(url: string, data?: any): Promise<{ data: T }> {
    const response = await this.api.put<T>(url, data);
    return { data: response.data };
  }

  // Generic patch method for flexibility
  async patch<T = any>(url: string, data?: any): Promise<{ data: T }> {
    const response = await this.api.patch<T>(url, data);
    return { data: response.data };
  }

  // Generic delete method for flexibility
  async delete<T = any>(url: string): Promise<{ data: T }> {
    const response = await this.api.delete<T>(url);
    return { data: response.data };
  }

  // ============ Company Management ============

  async getCurrentCompany(): Promise<any> {
    const response = await this.api.get('/companies/me');
    return response.data;
  }

  async updateCurrentCompany(data: any): Promise<any> {
    const response = await this.api.put('/companies/me', data);
    return response.data;
  }

  // Per-company AI egress kill switch (CUI / data-egress control). ADMIN-only
  // server-side (mirrors the sibling carrier / print egress switches); flipping
  // it is recorded on the tamper-evident audit trail. When OFF, no document
  // content leaves the system boundary to the Anthropic AI provider and
  // AI-backed features degrade gracefully. Returns the updated CompanyResponse.
  async updateCompanyAiEgress(allow: boolean): Promise<Company> {
    const response = await this.api.put('/companies/me/ai-egress', { allow_ai_egress: allow });
    return response.data;
  }

  // Per-company SMS egress kill switch (CUI / data-egress control). ADMIN-only
  // server-side (mirrors the sibling AI / carrier / print egress switches);
  // flipping it is recorded on the tamper-evident audit trail. When OFF, no
  // message body or mobile number leaves the system boundary to the commercial
  // SMS carrier and every SMS notification is suppressed (fail-closed). No
  // provider credential is ever exchanged over this route — it carries one
  // boolean. Returns the updated CompanyResponse.
  async updateCompanySmsEgress(allow: boolean): Promise<Company> {
    const response = await this.api.put('/companies/me/sms-egress', { allow_sms_egress: allow });
    return response.data;
  }

  // Company floor-PIN policy: require a PIN on every badge / employee-ID sign-in
  // (AS9100D 8.5.2). ADMIN-only server-side, refused to API tokens, audited.
  // The response carries `users_without_pin` so the console can say who a
  // policy turned ON will refuse at the kiosk.
  async updateCompanyFloorPinPolicy(requireFloorPin: boolean): Promise<FloorPinPolicyResponse> {
    const response = await this.api.put<FloorPinPolicyResponse>('/companies/me/floor-pin-policy', {
      require_floor_pin: requireFloorPin,
    });
    return response.data;
  }

  // ============ Platform Administration ============

  async getPlatformCompanies(): Promise<any[]> {
    const response = await this.api.get('/platform/companies');
    return response.data;
  }

  async getCompanyDetail(companyId: number): Promise<any> {
    const response = await this.api.get(`/platform/companies/${companyId}`);
    return response.data;
  }

  async updateCompany(companyId: number, data: any): Promise<any> {
    const response = await this.api.put(`/platform/companies/${companyId}`, data);
    return response.data;
  }

  async getCompanyDashboard(companyId: number): Promise<any> {
    const response = await this.api.get(`/platform/companies/${companyId}/dashboard`);
    return response.data;
  }

  async getCompanyUsers(companyId: number): Promise<any[]> {
    const response = await this.api.get(`/platform/companies/${companyId}/users`);
    return response.data;
  }

  async getPlatformOverview(): Promise<any> {
    const response = await this.api.get('/platform/overview');
    return response.data;
  }

  // Excel migration import kit (A0.2)
  async getImportTemplates(): Promise<ImportTemplateIndexResponse> {
    const response = await this.api.get<ImportTemplateIndexResponse>('/import/templates');
    return response.data;
  }

  async downloadImportTemplate(entity: string): Promise<{ blob: Blob; filename: string }> {
    const response = await this.api.get(`/import/templates/${entity}`, { responseType: 'blob', timeout: 30000 });
    const disposition: string | undefined = response.headers?.['content-disposition'];
    const match = disposition?.match(/filename="?([^";]+)"?/i);
    return { blob: response.data, filename: match?.[1] || `${entity}_template.xlsx` };
  }

  async importWorkOrders(file: File, dryRun = false): Promise<WorkOrderImportResponse> {
    const formData = new FormData();
    formData.append('file', file);
    const response = await this.api.post<WorkOrderImportResponse>('/work-orders/import', formData, {
      headers: { 'Content-Type': 'multipart/form-data' },
      params: { dry_run: dryRun },
      timeout: importTimeout(dryRun),
    });
    return response.data;
  }

  async importPurchaseOrders(file: File, dryRun = false): Promise<PurchaseOrderImportResponse> {
    const formData = new FormData();
    formData.append('file', file);
    const response = await this.api.post<PurchaseOrderImportResponse>('/purchasing/purchase-orders/import', formData, {
      headers: { 'Content-Type': 'multipart/form-data' },
      params: { dry_run: dryRun },
      timeout: importTimeout(dryRun),
    });
    return response.data;
  }

  async switchCompany(companyId: number): Promise<any> {
    const response = await this.api.post(`/auth/switch-company/${companyId}`);
    return response.data;
  }

  async getFirstDayChecklist(): Promise<import('../components/onboarding/firstDayChecklist').FirstDayChecklistState> {
    return (await this.api.get('/first-day-checklist')).data;
  }

  async saveFirstDayChecklist(payload: {
    expected_company_id: number;
    expected_version: number;
    completed_item_ids: string[];
    dismissed: boolean;
  }): Promise<import('../components/onboarding/firstDayChecklist').FirstDayChecklistState> {
    return (await this.api.put('/first-day-checklist', payload)).data;
  }

  async getKioskFirstShiftChecklist(): Promise<import('../components/onboarding/firstDayChecklist').FirstDayChecklistState> {
    return (await this.api.get('/shop-floor/first-shift-checklist')).data;
  }

  async saveKioskFirstShiftChecklist(payload: {
    expected_company_id: number;
    expected_version: number;
    completed_item_ids: string[];
    dismissed: boolean;
  }): Promise<import('../components/onboarding/firstDayChecklist').FirstDayChecklistState> {
    return (await this.api.put('/shop-floor/first-shift-checklist', payload)).data;
  }

  async getShopFloorInterlockPolicy(): Promise<import('../types/shopFloorInterlocks').ShopFloorInterlockPolicy> {
    return (await this.api.get('/shop-floor/interlock-policy')).data;
  }

  async updateShopFloorInterlockPolicy(payload: {
    enforce_qualification_interlock: boolean;
    enforce_calibration_interlock: boolean;
  }): Promise<import('../types/shopFloorInterlocks').ShopFloorInterlockPolicy> {
    return (await this.api.put('/shop-floor/interlock-policy', payload)).data;
  }

  async getRawVsAdjustedLaborIntegrity(
    days = 30
  ): Promise<import('../types/shopFloorInterlocks').LaborIntegrityReport> {
    return (await this.api.get('/shop-floor/labor-integrity', { params: { days } })).data;
  }

  async getEquipmentOotImpact(
    equipmentId: number,
    params?: { window_start?: string; window_end?: string }
  ): Promise<import('../types/shopFloorInterlocks').OotImpactReport> {
    return (await this.api.get(`/calibration/equipment/${equipmentId}/oot-impact`, { params })).data;
  }

  async runMockRecall(params: {
    query_type: import('../types/genealogyRecall').RecallQueryType;
    q: string;
    direction?: import('../types/genealogyRecall').RecallDirection;
    max_depth?: number;
  }): Promise<import('../types/genealogyRecall').MockRecallReport> {
    return (await this.api.get('/traceability/mock-recall', { params })).data;
  }

  async resolveBomEffectivity(
    partId: number,
    asOf?: string
  ): Promise<import('../types/genealogyRecall').BomEffectivityResolution> {
    return (
      await this.api.get(`/bom/part/${partId}/resolve-effectivity`, {
        params: asOf ? { as_of: asOf } : undefined,
      })
    ).data;
  }

  async auditBomEffectivity(partId: number): Promise<import('../types/genealogyRecall').BomEffectivityAudit> {
    return (await this.api.get(`/bom/part/${partId}/effectivity-audit`)).data;
  }
}

export const api = new ApiService();
export default api;
