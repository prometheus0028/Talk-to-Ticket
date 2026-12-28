# Talk to Ticket — Design Note

## 1. Problem & Goal

Engineering and operations teams spend significant time after status meetings rewriting updates into Jira comments, chasing absent owners, and resolving ambiguous action items ("fix that by tomorrow"). Unchecked LLM automation is risky in enterprise Jira because hallucinations, misattributed owners, wrong tickets, or duplicate posts erode trust and corrupt audit history.

**Talk to Ticket** converts meeting records (MoM `.docx`/`.pdf`, `.vtt`/`.srt`/`.txt`/`.md`, pasted notes with optional browser dictation, and optional Teams/Zoom/Google Meet transcript sync) into **evidence-backed Jira update drafts** that authorized humans review and approve before anything writes to Jira.

---

## 2. Architecture & Request Flow

```text
Meeting Input (Upload / Paste / Optional Auto-Capture)
  └─► Safe Parse, Malware Scan (opt. ClamAV) & Secret Redaction
        └─► Speaker Identity Confirmation (Jira-synced directory; self-intro suggestion)
              └─► AI Extraction (verbatim source_text separated from third-person proposed_comment)
                    └─► Deterministic Evidence Validator (subsequence + qualifier + date + injection)
                          └─► Project-Scoped Jira Matcher (exact key + BM25 + desc overlap + opt. embeddings)
                                └─► Transparent Confidence Band (high / medium / low / uncalibrated + score)
                                      └─► Human Review & Flag Resolution (Resolve jumps to exact control)
                                            └─► Hash-Bound Approval (SHA-256 revision binding)
                                                  └─► Backend Jira REST v3 Post + Opt. Field Sync + Reconciliation
                                                        └─► Live SSE Sync, Audit Log & Content-Minimal Reminders
```

### Non-Negotiable Safety & Security Invariants

1. **SSO-First Authentication & Environment Isolation (`auth.py`, `config.py`):**
   - **Sign in with Atlassian** (OAuth 2.0 3LO + PKCE `S256` + signed `HttpOnly` state cookie) provisions/joins the tenant keyed by Jira `cloud_id` and mirrors global and per-project Jira permissions on every login (`PROJECT_ADMIN`, `TEAM_LEAD`, `MEMBER`).
   - **Sign in with Google** (OAuth 2.0 + PKCE `S256` + signed `HttpOnly` state cookie) requires `email_verified = true` and prevents demo-account hijacking.
   - **Mock / Demo Mode** (`POST /api/v1/auth/demo`) runs in an isolated synthetic tenant seeded with mock Jira/LLM settings; it is disabled (`403 DEMO_MODE_DISABLED`) and hidden in `staging`/`production`. Demo sessions cannot start live Atlassian OAuth (`403 DEMO_OAUTH_DISABLED`).
   - Local API self-registration (`POST /api/v1/auth/register`) is enforced off in `staging`/`production` via `settings.local_registration_enabled`.
   - **`Connect with Atlassian`** on **Jira Connections** links an additional personal Jira site to an existing authenticated user without changing login identity.

2. **Upload Guard & Optional Malware Scanning (`upload_guard.py`, `malware_scanner.py`):**
   - Enforces size limits, magic-byte/MIME validation, macro/encryption rejection, and bounded reads before parsing or storage.
   - Optional ClamAV `clamd` TCP (`zINSTREAM`) scanning (`MALWARE_SCAN_PROVIDER=clamav`, disabled by default) runs prior to persistence/parsing, rejecting infected files (`400 MALWARE_DETECTED`) and failing closed (`503`) by default when unreachable.

3. **Strict Evidence Separation & Fail-Closed Validation (`llm_extractor.py`, `evidence_validator.py`):**
   - `source_text` is immutable and verified verbatim against a single source transcript turn; the polished third-person `proposed_comment` never replaces or mutates the quote.
   - Normalizes spoken Jira keys (`"TTT 1"`, `"triple T one"` → `"TTT-1"`) during parsing/matching.
   - Rejects hallucinated or cross-speaker quotes not found as a deletion-only subsequence of the referenced turn.
   - Restores the full verbatim turn if negations (`not`, `failed`, `blocked`) or hedges (`might`, `maybe`) were stripped.
   - Flags relative dates (`tomorrow`, `EOW`) and ambiguous numeric dates (`05/06/2026` — even when omitted from `explicit_due_date_text`) as `deadline_ambiguous`.
   - Blocks indirect prompt injection in mock extraction and flags `prompt_injection_detected` deterministically at the validator layer.
   - Redacts API keys, tokens, and secrets before calling external LLM or embeddings providers.

4. **Project-Scoped Matching & Optional Embeddings (`jira_matcher.py`, `embeddings.py`):**
   - Exact Jira keys in evidence override lexical and semantic similarity; conflicting exact keys always route to `NEEDS_ISSUE`; unknown or unauthorized keys are never auto-matched.
   - For small ticket corpora, a low-confidence `description_overlap` fallback matches spoken descriptions to ticket descriptions while flagging confidence transparently.
   - Optional vector embeddings (`EMBEDDINGS_PROVIDER`, disabled by default) add cosine similarity with secret redaction and graceful fallback to BM25.
   - Every candidate exposes its score, rank, signals, and explanation via `<ConfidenceBadge />`.

5. **Role, Owner & Flag Resolution Lifecycle (`owner_resolver.py`, `workflow.py`, `meetings.py`):**
   - Speaker, **Work Owner**, **Jira Assignee**, and **Approver** are stored separately.
   - Explicit spoken self-introductions auto-suggest speaker mappings only when unambiguous; duplicate names/aliases remain `owner_ambiguous`, and reported speech remains unresolved.
   - **Flags stay visible until actually resolved:** Clicking **Resolve** scrolls to, highlights, and focuses the exact control (or navigates to **Speaker Identity Confirmation** on the meeting page for `speaker_unconfirmed`). Resolving an issue, confirming/updating a statement type (`kind_uncertain`), confirming speakers (`speaker_unconfirmed`), or applying an exact due date (`deadline_ambiguous`) automatically clears the corresponding flag from both `draft.blocking_flags` and `extracted_items.uncertainty_flags`. Inspection-only safety flags (`evidence_not_mappable`, `prompt_injection_detected`, `transcription_low_confidence`) expose **Mark reviewed** only after inspection.
   - Every edit mints a new immutable `DraftRevision` bound to a canonical SHA-256 `content_hash`. Approving and posting require a live Jira Assignee, an exact ISO due date (`YYYY-MM-DD`), and zero unresolved blocking flags.
   - **Owner Self-Approval Policy:** Defaults to `allow_self_approval = true` so each work owner with approval permission can approve their own draft. `PROJECT_ADMIN` can toggle it off anytime in **Audit & Settings** to enforce 4-eyes review; every change is logged immutably as `GOVERNANCE_POLICY_UPDATED`.

6. **Multi-Connection Hygiene, Performance & Reliability:**
   - **Shared Workspace** connections are managed exclusively by `PROJECT_ADMIN`; **Personal** connections stay private to their owner. Projects and issues from all active connections display simultaneously (grouped per connection); **Validate** also runs **Discover Projects**; **Disconnect** wipes tokens immediately and removes the connection from active listing.
   - Constant-query batch loaders eliminate N+1 queries across meetings, drafts, and triage endpoints.
   - Frontend uses 250 ms debounced search, TanStack Query `AbortSignal` request cancellation, server-backed `offset`/`limit` pagination (Meetings, Review Queue, Audit Log), unsaved-changes warnings (`beforeunload` + confirmation modal), and fixed navigation bars.

7. **Content-Minimal Notifications & Optional Auto-Capture:**
   - Slack, Teams, generic webhooks, and optional SMTP reminders send only project key, ticket key, age in hours, and a login-gated deep link — never transcripts or draft bodies — protected by a per-draft cooldown (`last_reminded_at`).
   - Optional HTTPS-only meeting capture adapters (Teams Graph, Zoom Server-to-Server OAuth, Google Meet Drive Service Account) are disabled by default, deduplicate by `(tenant_id, external_provider, external_meeting_id)`, and import transcripts with `diarization_confirmed = false`.

---

## 3. Data Privacy, Retention & Compliance

- OAuth tokens and webhook secrets are Fernet-encrypted at rest (`TOKEN_ENCRYPTION_KEY`) and wiped immediately on disconnect.
- `audit_events` rows are protected by SQLite/PostgreSQL triggers blocking `UPDATE` and `DELETE`.
- `retention_service.py` enforces legal-hold-aware transactional meeting purges; `GET /api/v1/users/me/export` provides self-service redacted GDPR JSON exports; `personal_data_reporting.py` implements the Atlassian Personal Data Reporting API for GDPR account closures and updates.
- `approvals.active_review_seconds` records foreground tab review time on approval so **Overview → Efficiency & Quality Metrics** separates active review speed from idle queue wait time.
- See [`RETENTION_MATRIX.md`](RETENTION_MATRIX.md) and [`RESULTS_SUMMARY.md`](RESULTS_SUMMARY.md) for TTLs and measured evaluation results.
