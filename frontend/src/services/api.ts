import type {
  ApiErrorBody,
  AuditEvent,
  CreateIssueResult,
  DashboardMetrics,
  DashboardSummary,
  DirectoryUser,
  Draft,
  DraftPresenceViewer,
  DraftRevision,
  ExtractedItem,
  GovernanceSettings,
  JiraAssigneeOption,
  JiraConnection,
  JiraIssueSummary,
  JiraMemberSyncResult,
  JiraProject,
  JiraSite,
  Meeting,
  MeetingCaptureProviderStatus,
  MeetingDetail,
  MeetingFile,
  MeetingSyncResult,
  ModeStatus,
  PostAttempt,
  ProcessingRun,
  ReminderSendResult,
  SessionResponse,
  SpeakerAlias,
  Transcript,
  UsageSummaryItem,
  WebhookSecretResult,
} from "./types";

const API_BASE = "/api/v1";

function readCookie(name: string): string | null {
  const match = document.cookie.match(new RegExp(`(?:^|; )${name}=([^;]*)`));
  return match ? decodeURIComponent(match[1]) : null;
}

export class ApiClientError extends Error {
  status: number;
  body: ApiErrorBody;

  constructor(status: number, body: ApiErrorBody) {
    super(body.message);
    this.status = status;
    this.body = body;
  }
}

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  const method = (init.method ?? "GET").toUpperCase();
  const headers = new Headers(init.headers);
  if (init.body && !(init.body instanceof FormData) && !headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }
  if (!["GET", "HEAD", "OPTIONS"].includes(method)) {
    const csrf = readCookie("ttt_csrf");
    if (csrf && !headers.has("X-CSRF-Token")) {
      headers.set("X-CSRF-Token", csrf);
    }
  }
  const resp = await fetch(`${API_BASE}${path}`, {
    ...init,
    headers,
    credentials: "include",
  });
  if (!resp.ok) {
    let body: ApiErrorBody;
    try {
      body = (await resp.json()) as ApiErrorBody;
    } catch {
      body = {
        code: `HTTP_${resp.status}`,
        message: resp.statusText || "Request failed.",
        correlation_id: resp.headers.get("X-Correlation-ID") ?? "-",
        retryable: resp.status >= 500,
        field_errors: {},
        next_action: null,
      };
    }
    throw new ApiClientError(resp.status, body);
  }
  if (resp.status === 204) {
    return undefined as T;
  }
  return (await resp.json()) as T;
}

export const api = {
  getPublicConfig: () => request<ModeStatus>("/config/public"),
  me: () => request<SessionResponse>("/auth/me"),
  login: (email: string, password: string) =>
    request<SessionResponse>("/auth/login", { method: "POST", body: JSON.stringify({ email, password }) }),
  register: (payload: { email: string; display_name: string; password: string; workspace_name: string }) =>
    request<SessionResponse>("/auth/register", { method: "POST", body: JSON.stringify(payload) }),
  logout: () => request<void>("/auth/logout", { method: "POST" }),
  enterDemo: () => request<SessionResponse>("/auth/demo", { method: "POST" }),
  startAtlassianSso: () => request<{ authorization_url: string }>("/auth/atlassian/start", { method: "POST" }),
  startGoogleSso: () => request<{ authorization_url: string }>("/auth/google/start", { method: "POST" }),

  getDashboard: () => request<DashboardSummary>("/dashboard/summary"),
  getDashboardMetrics: (baselineManualMinutes = 4, hourlyRateInr = 0) =>
    request<DashboardMetrics>(
      `/dashboard/metrics?baseline_manual_minutes=${encodeURIComponent(String(baselineManualMinutes))}&hourly_rate_inr=${encodeURIComponent(String(hourlyRateInr))}`
    ),
  getGovernanceSettings: () => request<GovernanceSettings>("/settings/governance"),
  updateGovernanceSettings: (payload: {
    allow_self_approval?: boolean;
    route_fallback_to_jira_assignee?: boolean;
  }) =>
    request<GovernanceSettings>("/settings/governance", {
      method: "PUT",
      body: JSON.stringify(payload),
    }),
  sendReminders: (payload: { min_age_hours?: number; cooldown_hours?: number; dry_run?: boolean }) =>
    request<ReminderSendResult>("/reminders/send", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  getMeetingCaptureStatus: () =>
    request<{ providers: MeetingCaptureProviderStatus[] }>("/integrations/meetings/status"),
  syncExternalMeetings: (payload: {
    provider: "teams" | "zoom" | "google_meet";
    project_key: string;
    lookback_days?: number;
    limit?: number;
  }) =>
    request<MeetingSyncResult>("/integrations/meetings/sync", {
      method: "POST",
      body: JSON.stringify(payload),
    }),

  listConnections: () => request<JiraConnection[]>("/jira/connections"),
  connectMockJira: (can_read = true, can_comment = true) =>
    request<JiraConnection>("/jira/connections/mock", {
      method: "POST",
      body: JSON.stringify({ can_read, can_comment }),
    }),
  startOAuth: (redirect_after = "/jira") =>
    request<{ authorization_url: string }>("/jira/connections/oauth/start", {
      method: "POST",
      body: JSON.stringify({ redirect_after }),
    }),
  validateConnection: (id: string) =>
    request<{ connection: JiraConnection; detail: string }>(`/jira/connections/${id}/validate`, { method: "POST" }),
  listJiraSites: (id: string) => request<JiraSite[]>(`/jira/connections/${id}/sites`),
  listJiraProjects: (id: string) => request<JiraProject[]>(`/jira/connections/${id}/projects`),
  discoverJiraProjects: (id: string) =>
    request<JiraProject[]>(`/jira/connections/${id}/projects/discover`, { method: "POST" }),
  updateJiraProjects: (id: string, project_keys: string[], grant_admin_access = false) =>
    request<JiraConnection>(`/jira/connections/${id}/projects`, {
      method: "PUT",
      body: JSON.stringify({ project_keys, grant_admin_access }),
    }),
  switchJiraSite: (id: string, cloud_id: string) =>
    request<JiraConnection>(`/jira/connections/${id}/site`, {
      method: "PUT",
      body: JSON.stringify({ cloud_id }),
    }),
  updateJiraConnectionScope: (id: string, scope: "personal" | "workspace") =>
    request<JiraConnection>(`/jira/connections/${id}/scope`, {
      method: "PUT",
      body: JSON.stringify({ scope }),
    }),
  rotateWebhookSecret: (id: string) =>
    request<WebhookSecretResult>(`/jira/connections/${id}/webhook-secret`, { method: "POST" }),
  heartbeatDraftPresence: (draftId: string) =>
    request<{ draft_id: string; viewers: DraftPresenceViewer[] }>(`/drafts/${draftId}/presence`, { method: "POST" }),
  getDraftPresence: (draftId: string) =>
    request<{ draft_id: string; viewers: DraftPresenceViewer[] }>(`/drafts/${draftId}/presence`),
  getUsageSummary: () => request<{ items: UsageSummaryItem[] }>("/usage/summary"),
  disconnectJira: (id: string) => request<JiraConnection>(`/jira/connections/${id}`, { method: "DELETE" }),
  searchJiraIssues: (connection_id: string, q?: string) =>
    request<JiraIssueSummary[]>(
      `/jira/issues?connection_id=${encodeURIComponent(connection_id)}${q ? `&q=${encodeURIComponent(q)}` : ""}`
    ),
  listAssignableUsers: (project_key: string) =>
    request<JiraAssigneeOption[]>(`/jira/assignable-users?project_key=${encodeURIComponent(project_key)}`),

  listMeetings: (q?: string, opts?: { offset?: number; limit?: number; signal?: AbortSignal }) => {
    const sp = new URLSearchParams();
    if (q) sp.set("q", q);
    if (typeof opts?.offset === "number") sp.set("offset", String(opts.offset));
    if (typeof opts?.limit === "number") sp.set("limit", String(opts.limit));
    const qs = sp.toString();
    return request<Meeting[]>(`/meetings${qs ? `?${qs}` : ""}`, { signal: opts?.signal });
  },
  getMeeting: (id: string) => request<MeetingDetail>(`/meetings/${id}`),
  createMeeting: (payload: {
    title: string;
    project_key: string;
    source_type: string;
    timezone?: string;
    connection_id?: string | null;
  }) => request<Meeting>("/meetings", { method: "POST", body: JSON.stringify(payload) }),
  uploadMeetingFile: (meetingId: string, file: File | Blob, fileKind: "mom" | "transcript", filename?: string) => {
    const form = new FormData();
    if (filename) {
      form.append("file", file, filename);
    } else {
      form.append("file", file);
    }
    form.append("file_kind", fileKind);
    return request<MeetingFile>(`/meetings/${meetingId}/files`, { method: "POST", body: form });
  },
  parseMeetingFiles: (meetingId: string) =>
    request<Transcript>(`/meetings/${meetingId}/parse`, { method: "POST" }),
  updateTranscript: (meetingId: string, text: string, source_kind = "paste") =>
    request<Transcript>(`/meetings/${meetingId}/transcript`, {
      method: "PUT",
      body: JSON.stringify({ text, source_kind }),
    }),
  updateSpeakers: (meetingId: string, mappings: Array<{ speaker_label: string; resolved_user_id: string | null; confirmed: boolean }>) =>
    request(`/meetings/${meetingId}/speakers`, { method: "PUT", body: JSON.stringify({ mappings }) }),
  processMeeting: (meetingId: string) =>
    request<ProcessingRun>(`/meetings/${meetingId}/process`, { method: "POST" }),
  listMeetingItems: (meetingId: string) => request<ExtractedItem[]>(`/meetings/${meetingId}/items`),
  purgeMeeting: (meetingId: string) => request(`/meetings/${meetingId}/purge`, { method: "POST" }),

  selectItemIssue: (itemId: string, issue_key: string) =>
    request<Draft>(`/items/${itemId}/issue`, { method: "PUT", body: JSON.stringify({ issue_key }) }),

  listDrafts: (params?: {
    status?: string;
    meeting_id?: string;
    assigned_to_me?: boolean;
    offset?: number;
    limit?: number;
    signal?: AbortSignal;
  }) => {
    const sp = new URLSearchParams();
    if (params?.status) sp.set("status", params.status);
    if (params?.meeting_id) sp.set("meeting_id", params.meeting_id);
    if (params?.assigned_to_me) sp.set("assigned_to_me", "true");
    if (typeof params?.offset === "number") sp.set("offset", String(params.offset));
    if (typeof params?.limit === "number") sp.set("limit", String(params.limit));
    const qs = sp.toString();
    return request<Draft[]>(`/drafts${qs ? `?${qs}` : ""}`, { signal: params?.signal });
  },
  listTriage: () => request<Draft[]>("/triage"),
  getDraft: (id: string) => request<Draft>(`/drafts/${id}`),
  listDraftRevisions: (id: string) => request<DraftRevision[]>(`/drafts/${id}/revisions`),
  editDraft: (id: string, payload: { expected_revision_id: string; body_text: string; edit_note?: string }) =>
    request<Draft>(`/drafts/${id}`, { method: "PATCH", body: JSON.stringify(payload) }),
  updateDraftDetails: (
    id: string,
    payload: {
      kind?: string;
      work_owner_user_id?: string;
      clear_work_owner?: boolean;
      jira_assignee_display_name?: string;
      due_date_iso?: string;
      clear_flags?: string[];
    }
  ) => request<Draft>(`/drafts/${id}/details`, { method: "PATCH", body: JSON.stringify(payload) }),
  reopenDraft: (id: string) => request<Draft>(`/drafts/${id}/reopen`, { method: "POST" }),
  approveDraft: (id: string, revision_id: string, content_hash: string, active_review_seconds?: number) =>
    request<Draft>(`/drafts/${id}/approve`, {
      method: "POST",
      body: JSON.stringify({
        revision_id,
        content_hash,
        ...(typeof active_review_seconds === "number" ? { active_review_seconds } : {}),
      }),
    }),
  rejectDraft: (id: string, reason: string) =>
    request<Draft>(`/drafts/${id}/reject`, { method: "POST", body: JSON.stringify({ reason }) }),
  withdrawApproval: (id: string) => request<Draft>(`/drafts/${id}/withdraw-approval`, { method: "POST" }),
  postDraft: (id: string, dry_run = false, connection_id?: string, sync_issue_fields = false) =>
    request<PostAttempt>(`/drafts/${id}/post`, {
      method: "POST",
      body: JSON.stringify({ dry_run, connection_id, sync_issue_fields }),
    }),
  createIssueForDraft: (
    id: string,
    payload: {
      project_key: string;
      summary: string;
      description?: string;
      issue_type?: string;
      assignee_display_name?: string;
      due_date_iso?: string;
      connection_id?: string;
    }
  ) =>
    request<CreateIssueResult>(`/drafts/${id}/create-issue`, {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  reconcileDraft: (id: string) =>
    request<{ draft_id: string; status: string; outcome: string; match_count: number; pages_checked: number }>(
      `/drafts/${id}/reconcile`,
      { method: "POST" }
    ),
  listDraftAudit: (id: string) => request<AuditEvent[]>(`/drafts/${id}/audit`),

  listAudit: (opts?: { action?: string; offset?: number; limit?: number; signal?: AbortSignal }) => {
    const sp = new URLSearchParams();
    if (opts?.action) sp.set("action", opts.action);
    if (typeof opts?.offset === "number") sp.set("offset", String(opts.offset));
    if (typeof opts?.limit === "number") sp.set("limit", String(opts.limit));
    const qs = sp.toString();
    return request<AuditEvent[]>(`/audit${qs ? `?${qs}` : ""}`, { signal: opts?.signal });
  },
  listDirectory: () => request<DirectoryUser[]>("/users/directory"),
  syncDirectoryFromJira: () =>
    request<JiraMemberSyncResult>("/users/sync-jira", { method: "POST" }),
  deactivateDirectoryUser: (userId: string) =>
    request<void>(`/users/directory/${encodeURIComponent(userId)}`, { method: "DELETE" }),
  listAliases: () => request<SpeakerAlias[]>("/aliases"),
  createAlias: (user_id: string, alias_text: string) =>
    request<SpeakerAlias>("/aliases", { method: "POST", body: JSON.stringify({ user_id, alias_text }) }),
  exportMyData: async (): Promise<Blob> => {
    const resp = await fetch(`${API_BASE}/users/me/export`, {
      method: "GET",
      credentials: "include",
    });
    if (!resp.ok) {
      throw new Error(`Export failed (HTTP ${resp.status})`);
    }
    return resp.blob();
  },
};
