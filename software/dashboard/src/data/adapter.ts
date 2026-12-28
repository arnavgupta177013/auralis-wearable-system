/**
 * Transport-independent data adapter.
 *
 * Method names follow the operationIds in software/backend/contracts/openapi/planned-v1.json.
 * The UI talks only to this interface. Today the mock adapter serves deterministic synthetic
 * fixtures; the HTTP adapter (http.ts) will replace it operation by operation as the gateway
 * implements each endpoint (x-implementation-status).
 */
import type {
  AppNotification,
  CapabilityView,
  ConsentPurpose, ConsentChange,
  ConsentRecord,
  DeletionRequest,
  DeviceInfo,
  ExportJob,
  FeatureAvailability,
  LinkDiagnostics,
  LocalIdentity,
  Preferences,
  PrivacySummary,
  RecordingSession,
  RegisteredDevice,
  SessionAnalytics,
  SyncState,
  TrendBucket,
  EnrolmentCodeReceipt,
  AuthSession,
  SessionTimeline,
} from "../domain/contracts";

export interface Page<T> {
  items: T[];
  next_cursor: string | null;
}

export interface RestClient {
  request_enrolment_code(body: { label: string }): Promise<EnrolmentCodeReceipt>;
  enrol_client(body: { code: string }): Promise<AuthSession>;
  get_local_identity(): Promise<LocalIdentity>;
  /** POST /devices/{id}/connection-attempts; needs the local_storage consent. */
  request_connection(deviceId: string): Promise<{ accepted: boolean }>;
  list_devices(): Promise<Page<RegisteredDevice>>;
  get_device(deviceId: string): Promise<RegisteredDevice>;
  get_device_capabilities(deviceId: string): Promise<CapabilityView>;
  get_link_diagnostics(deviceId: string): Promise<LinkDiagnostics>;
  list_feature_availability(): Promise<FeatureAvailability[]>;
  get_sync_status(): Promise<SyncState>;
  list_sessions(params?: { device_id?: string; origin?: string }): Promise<Page<RecordingSession>>;
  get_session(sessionId: string): Promise<RecordingSession>;
  get_session_analytics(sessionId: string): Promise<SessionAnalytics>;
  /** Reduced view of list_session_inferences: every stored window of one recording, in order. */
  list_session_inferences(sessionId: string): Promise<SessionTimeline>;
  get_trends(params: { days: number }): Promise<TrendBucket[]>;
  list_notifications(): Promise<Page<AppNotification>>;
  acknowledge_notification(id: string): Promise<AppNotification>;
  get_preferences(): Promise<Preferences>;
  replace_preferences(p: Preferences, ifMatch: number): Promise<Preferences>;
  list_consents(): Promise<ConsentRecord[]>;
  grant_consent(change: ConsentChange): Promise<ConsentRecord>;
  withdraw_consent(purpose: ConsentPurpose): Promise<ConsentRecord>;
  get_privacy_summary(): Promise<PrivacySummary>;
  replace_retention(recordsDays: number | null): Promise<PrivacySummary>;
  create_export(body: { format: "jsonl" | "csv"; include_synthetic: boolean; session_id?: string }): Promise<ExportJob>;
  get_export(id: string): Promise<ExportJob>;
  download_export(id: string): Promise<Blob>;
  create_deletion_request(body: { scope: DeletionRequest["scope"]; target_id: string | null; confirm: true }): Promise<DeletionRequest>;
  get_deletion_request(id: string): Promise<DeletionRequest>;
}

export interface RealtimeClient {
  /** Opens the stream for one device and delivers raw (unvalidated) message batches. */
  connect(deviceId: string, onBatch: (batch: unknown[]) => void): () => void;
}

export interface DataSource {
  kind: "mock" | "http";
  rest: RestClient;
  realtime: RealtimeClient;
  /** Clock used for ages and freshness. The simulator's playback clock in demo mode. */
  now(): number;
}

export class ApiError extends Error {
  constructor(
    readonly code: string,
    readonly status: number,
    readonly correlationId: string,
    readonly retryable: boolean,
  ) {
    super(code);
  }
}

export type { DeviceInfo };
