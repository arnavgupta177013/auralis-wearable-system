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
  CompatibilityReport,
  ConnectionAttempt,
  DeviceHealth,
  DiscoveryState,
  LiveSnapshot,
  DataGap,
  UserAnnotation,
  AuthClient,
  Scope,
  UsbPortList,
  UsbRawSamples,
} from "../domain/contracts";

export interface Page<T> {
  items: T[];
  next_cursor: string | null;
}

export interface RestClient {
  /** `scopes` omitted: read, write and export. Admin is granted only when asked for; the console shows the request. */
  request_enrolment_code(body: { label: string; scopes?: Scope[] }): Promise<EnrolmentCodeReceipt>;
  enrol_client(body: { code: string }): Promise<AuthSession>;
  /** POST /auth/session/logout: ends the session and clears the refresh cookie. */
  end_session(): Promise<void>;
  get_local_identity(): Promise<LocalIdentity>;
  /** POST /devices/{id}/connection-attempts; needs the local_storage consent. */
  request_connection(deviceId: string): Promise<ConnectionAttempt>;
  list_devices(): Promise<Page<RegisteredDevice>>;
  get_device(deviceId: string): Promise<RegisteredDevice>;
  update_device(deviceId: string, body: { display_name: string | null }): Promise<RegisteredDevice>;
  get_device_capabilities(deviceId: string): Promise<CapabilityView>;
  get_device_compatibility(deviceId: string): Promise<CompatibilityReport>;
  /** GET /devices/{id}/status: the latest status and the backend's freshness for it. */
  get_device_health(deviceId: string): Promise<DeviceHealth>;
  /** GET /devices/{id}/live: the latest window and status with the backend's freshness. */
  get_live_snapshot(deviceId: string): Promise<LiveSnapshot>;
  get_discovery(): Promise<DiscoveryState>;
  /** Which device link the gateway runs (from /health/ready, component ble_transport). */
  get_transport(): Promise<{ link: "ble" | "usb_serial_bench" | "simulated" | "none" }>;
  start_scan(durationS: number): Promise<DiscoveryState>;
  register_device(body: { candidate_id: string; display_name?: string | null }, idempotencyKey: string): Promise<RegisteredDevice>;
  get_link_diagnostics(deviceId: string): Promise<LinkDiagnostics>;
  list_feature_availability(): Promise<FeatureAvailability[]>;
  get_sync_status(): Promise<SyncState>;
  /** Newest first. `started_after` / `started_before` bound the time the session's first record was received. */
  list_sessions(params?: { device_id?: string; origin?: string; started_after?: string; started_before?: string }): Promise<Page<RecordingSession>>;
  /** Every recorded gap of one session, in order. */
  list_session_gaps(sessionId: string): Promise<DataGap[]>;
  /** Every user annotation of one session, in the order added. */
  list_session_annotations(sessionId: string): Promise<UserAnnotation[]>;
  /** Needs the local_storage consent and the write scope. The text is stored exactly as entered. */
  create_session_annotation(sessionId: string, body: { occurred_at: string | null; category: UserAnnotation["category"]; text: string }, idempotencyKey: string): Promise<UserAnnotation>;
  /** Admin scope: the browsers and apps enrolled with this gateway. */
  list_auth_clients(): Promise<AuthClient[]>;
  /** Admin scope: revoke one client; its sessions end. */
  revoke_auth_client(clientId: string): Promise<AuthClient>;
  /** Write scope: close the connection; nothing reconnects until request_connection. Records and consent unchanged. */
  disconnect_device(deviceId: string): Promise<ConnectionAttempt>;
  /** The serial ports of this computer (bench mode; `enabled` false otherwise). Opens no port. */
  list_usb_ports(): Promise<UsbPortList>;
  /** The bench firmware's raw sensor lines of the current USB connection (memory only at the gateway). */
  list_usb_raw_samples(): Promise<UsbRawSamples>;
  /** Restrict discovery to one listed port, or null for every Espressif USB port. */
  select_usb_port(port: string | null): Promise<UsbPortList>;
  /** Admin scope: the gateway disconnects the device and refuses its connections; its records are kept. */
  revoke_device(deviceId: string, idempotencyKey: string): Promise<RegisteredDevice>;
  get_session(sessionId: string): Promise<RecordingSession>;
  get_session_analytics(sessionId: string): Promise<SessionAnalytics>;
  /** Reduced view of list_session_inferences: every stored window of one recording, in order. */
  list_session_inferences(sessionId: string): Promise<SessionTimeline>;
  /** Daily buckets of one origin (default device_live): windows and those in a stress-like pattern. */
  get_trends(params: { days: number; device_id?: string; origin?: string }): Promise<TrendBucket[]>;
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
  /**
   * Opens the live feed for one device and delivers raw (unvalidated) message batches. `onProblem` reports why the
   * feed cannot be read (an ApiError) and null once it can again; the screens show it instead of old values.
   */
  connect(deviceId: string, onBatch: (batch: unknown[]) => void, onProblem?: (problem: ApiError | null) => void): () => void;
}

/** Session handling that only the backend has (ADR-B11): the credential lives in the adapter, never in the app. */
export interface AuthControl {
  /** After a reload: tries the refresh cookie once. True when a session was restored. */
  restore(): Promise<boolean>;
  /** Called when the gateway ends the session (refresh refused) or another tab logs out. */
  onEnded(listener: () => void): () => void;
}

export interface DataSource {
  kind: "mock" | "http";
  rest: RestClient;
  realtime: RealtimeClient;
  auth?: AuthControl;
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
