export interface ApiErrorBody {
  code: string;
  message: string;
  correlation_id: string;
  retryable: boolean;
  field_errors: Record<string, string[]>;
  next_action: string | null;
}

export interface ModeStatus {
  jira_mode: string;
  jira_is_mock: boolean;
  llm_provider: string;
  llm_is_mock: boolean;
  transcription_provider: string;
  transcription_is_mock: boolean;
  tts_provider?: string;
  storage_backend?: string;
  worker_mode: string;
  database_dialect: string;
  ocr_enabled: boolean;
  oauth_configured: boolean;
  google_oauth_configured?: boolean;
  service_account_configured: boolean;
  max_upload_mb: number;
  max_pdf_pages: number;
  max_audio_seconds: number;
  allow_self_approval: boolean;
  demo_login_enabled?: boolean;
  local_registration_enabled?: boolean;
  free_plan_notes: string[];
}

export interface User {
  id: string;
  tenant_id: string;
  email: string;
  display_name: string;
  role: string;
  is_demo: boolean;
  authorized_project_keys: string[];
}

export interface SessionResponse {
  user: User;
  csrf_token: string;
}

export interface JiraConnection {
  id: string;
  mode: string;
  scope?: string;
  is_mock: boolean;
  state: string;
  account_display_name: string | null;
  account_email: string | null;
  cloud_id: string | null;
  site_name: string | null;
  site_url: string | null;
  selected_project_keys: string[];
  scopes: string[];
  can_read_issues: boolean;
  can_create_comments: boolean;
  has_webhook_secret?: boolean;
  last_validated_at: string | null;
  last_error_code: string | null;
  last_error_message: string | null;
  updated_at: string;
}

export interface JiraSite {
  cloud_id: string;
  name: string;
  url: string;
  scopes: string[];
  is_selected: boolean;
}

export interface JiraProject {
  key: string;
  name: string;
  project_type: string;
  authorized_in_app: boolean;
  selected_in_connection?: boolean;
}

export interface WebhookSecretResult {
  connection_id: string;
  webhook_url: string;
  secret_once: string;
}

export interface UsageSummaryItem {
  usage_date: string;
  provider: string;
  request_count: number;
  rate_limited_count: number;
  backoff_seconds_remaining: number;
}

export interface DraftPresenceViewer {
  user_id: string;
  display_name: string;
}

export interface JiraIssueSummary {
  issue_key: string;
  project_key: string;
  summary: string;
  description: string;
  status_name: string;
  assignee_display_name: string | null;
  reporter_display_name: string | null;
  labels: string[];
  components: string[];
  linked_keys: string[];
  browse_url: string | null;
  is_mock: boolean;
}

export interface JiraAssigneeOption {
  account_id: string;
  display_name: string;
  email: string | null;
  source: string;
}

export interface MeetingFile {
  id: string;
  meeting_id: string;
  file_kind: string;
  source_order: number;
  original_filename: string;
  detected_mime: string;
  size_bytes: number;
  sha256_hash: string;
  parse_status: string;
  parse_warnings: string[];
  extracted_sections: Array<Record<string, unknown>>;
  page_count: number | null;
  purged_at: string | null;
  created_at: string;
}

export interface TranscriptTurn {
  id: string;
  turn_index: number;
  speaker_label: string | null;
  text: string;
  start_time_label: string | null;
  end_time_label: string | null;
  start_offset: number;
  end_offset: number;
  page_number: number | null;
  section_heading: string | null;
  table_ref: string | null;
  confidence: number | null;
}

export interface Transcript {
  id: string;
  meeting_id: string;
  source_kind: string;
  parser_version: string;
  normalized_text: string;
  language: string | null;
  transcription_provider: string | null;
  diarization_confirmed: boolean;
  confidence_avg: number | null;
  warnings: string[];
  turns: TranscriptTurn[];
  purged_at: string | null;
}

export interface SpeakerMapping {
  speaker_label: string;
  resolved_user_id: string | null;
  confirmed: boolean;
}

export interface Meeting {
  id: string;
  tenant_id: string;
  project_key: string;
  connection_id: string | null;
  created_by_user_id: string;
  designated_reviewer_id: string | null;
  title: string;
  meeting_date: string | null;
  timezone: string;
  source_type: string;
  attendees: string[];
  summary_text: string | null;
  content_fingerprint: string | null;
  duplicate_meeting_ids: string[];
  duplicate_acknowledged: boolean;
  legal_hold: boolean;
  purged_at: string | null;
  is_demo: boolean;
  file_count: number;
  has_transcript: boolean;
  latest_run_state: string | null;
  created_at: string;
  updated_at: string;
}

export interface MeetingDetail extends Meeting {
  files: MeetingFile[];
  transcript: Transcript | null;
  speaker_maps: SpeakerMapping[];
}

export interface IssueCandidate {
  id: string;
  issue_key: string;
  project_key: string;
  summary: string;
  status_name: string;
  assignee_display_name: string | null;
  score: number;
  rank: number;
  signals: string[];
  explanation: string;
}

export interface ExtractedItem {
  id: string;
  meeting_id: string;
  run_id: string;
  kind: string;
  source_text: string;
  speaker_label: string | null;
  source_ref: Record<string, unknown>;
  explicit_issue_keys: string[];
  explicit_owner_mentions: string[];
  explicit_due_date_text: string | null;
  commitment_type: string;
  uncertainty_flags: string[];
  model_reasoning_summary: string;
  evidence_valid: boolean;
  selected_issue_key: string | null;
  match_decision: string;
  confidence_band: string;
  resolved_owner_user_id: string | null;
  owner_resolution_reason: string;
  candidates: IssueCandidate[];
}

export interface DraftRevision {
  id: string;
  draft_id: string;
  revision_number: number;
  jira_issue_key: string | null;
  body_text: string;
  adf_json: Record<string, unknown>;
  content_hash: string;
  author_user_id: string | null;
  edit_note: string | null;
  created_at: string;
}

export interface Draft {
  id: string;
  meeting_id: string;
  meeting_title: string | null;
  item_id: string | null;
  project_key: string;
  jira_issue_key: string | null;
  work_owner_user_id: string | null;
  work_owner_name: string | null;
  work_owner_reason: string;
  jira_assignee_display_name: string | null;
  resolved_due_date: string | null;
  reviewer_user_id: string | null;
  reviewer_name: string | null;
  reviewer_reason: string;
  status: string;
  current_revision_id: string | null;
  blocking_flags: string[];
  posted_comment_id: string | null;
  posted_comment_url: string | null;
  posted_at: string | null;
  purged_at: string | null;
  remote_issue_deleted?: boolean;
  remote_updated_after_draft?: boolean;
  remote_issue_status?: string | null;
  remote_issue_assignee?: string | null;
  current_revision: DraftRevision | null;
  evidence_item: ExtractedItem | null;
  updated_at: string;
}

export interface PostAttempt {
  id: string;
  draft_id: string;
  revision_id: string;
  content_hash: string;
  idempotency_key: string;
  jira_issue_key: string;
  result_class: string;
  http_status: number | null;
  jira_comment_id: string | null;
  error_code: string | null;
  error_summary: string | null;
  fields_synced?: string[];
  field_sync_warning?: string | null;
  created_at: string;
  completed_at: string | null;
}

export interface CreateIssueResult {
  issue_key: string;
  project_key: string;
  summary: string;
  browse_url: string | null;
  is_mock: boolean;
  draft: Draft;
}

export interface AuditEvent {
  id: string;
  actor_user_id: string | null;
  actor_type: string;
  action: string;
  entity_type: string;
  entity_id: string;
  project_key: string | null;
  revision_id: string | null;
  outcome: string;
  correlation_id: string;
  metadata: Record<string, unknown>;
  created_at: string;
}

export interface DirectoryUser {
  id: string;
  display_name: string;
  email: string;
  role: string;
  is_active?: boolean;
  project_keys?: string[];
}

export interface JiraMemberSyncResult {
  added: number;
  existing: number;
  project_keys: string[];
  source: string;
  members: DirectoryUser[];
}

export interface SpeakerAlias {
  id: string;
  user_id: string;
  user_display_name: string | null;
  alias_text: string;
  approved: boolean;
}

export interface ProcessingRun {
  id: string;
  meeting_id: string;
  state: string;
  current_step: string;
  llm_provider: string;
  warnings: string[];
  error_code: string | null;
  error_message: string | null;
  started_at: string | null;
  completed_at: string | null;
  created_at: string;
}

export interface DashboardSummary {
  meetings_processed: number;
  drafts_awaiting_review: number;
  needs_issue_triage: number;
  blockers_awaiting_triage: number;
  updates_posted: number;
  failed_or_uncertain_posts: number;
  jira_connected: boolean;
  jira_is_mock: boolean;
  llm_is_mock: boolean;
  recent_meetings: Array<{
    id: string;
    title: string;
    project_key: string;
    source_type: string;
    is_demo: boolean;
    created_at: string;
  }>;
  recent_posts: Array<{
    draft_id: string;
    jira_issue_key: string | null;
    posted_comment_id: string | null;
    posted_comment_url: string | null;
    posted_at: string | null;
  }>;
}

export interface GovernanceSettings {
  allow_self_approval: boolean;
  route_fallback_to_jira_assignee: boolean;
  app_env: string;
  reminder_channels: string[];
}

export interface ReminderSendResult {
  tenant_id: string;
  dry_run: boolean;
  eligible: number;
  sent: number;
  channels_delivered: string[];
  skipped_cooldown: number;
  draft_ids: string[];
}

export interface DashboardMetrics {
  approvals_count: number;
  active_review_count?: number;
  timing_source?: string;
  median_approval_seconds: number | null;
  avg_approval_seconds: number | null;
  under_30s_count: number;
  under_30s_rate: number | null;
  ai_match_total: number;
  ai_match_accepted: number;
  ai_match_acceptance_rate: number | null;
  evidence_items_total: number;
  evidence_valid_count: number;
  evidence_valid_rate: number | null;
  posted_count: number;
  pending_review_count: number;
  needs_issue_count: number;
  is_estimate: boolean;
  baseline_manual_minutes: number;
  estimated_minutes_saved: number;
  estimated_hours_saved: number;
  hourly_rate_inr: number;
  estimated_value_saved_inr: number;
}

export interface MeetingCaptureProviderStatus {
  provider: "teams" | "zoom" | "google_meet";
  display_name: string;
  configured: boolean;
  setup_hint: string;
}

export interface MeetingSyncResult {
  provider: "teams" | "zoom" | "google_meet";
  project_key: string;
  fetched: number;
  imported: number;
  skipped_duplicates: number;
  meetings: Array<{
    id: string;
    title: string;
    external_meeting_id: string;
    project_key: string;
    turn_count: number;
  }>;
}
