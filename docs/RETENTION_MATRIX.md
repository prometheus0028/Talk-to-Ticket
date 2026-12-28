# Data Retention, Legal Hold & Deletion Matrix

This document defines how long **Talk to Ticket** retains each category of data, how deletions and legal holds are enforced in code, and what lifecycle rules your operations team must configure in cloud storage, PostgreSQL backups, and scheduled jobs.

---

## 1. Entity Retention Policy Matrix

All retention defaults are configurable via environment variables (see [`.env.example`](../.env.example)) and stored per tenant where noted (`tenants.retention_*` columns).

| Data Category | Storage / Database Tables | Default TTL (Env Var) | Purge Behavior | Legal Hold Override | Implementation Notes |
|---|---|---|---|---|---|
| **Uploaded MoM / transcript files** | Private object store (`docs/<uuid>.<ext>` via `local`, `azure_blob`, or `s3`) + `meeting_files` | `90 days` (`RETENTION_UPLOADED_FILES_DAYS=90`) | Delete binary object; set `storage_key = NULL`, `purged_at`, `parse_status = 'PURGED'`. Retains non-sensitive hash and audit ref. | Yes | Macro/encrypted files rejected at upload (`upload_guard.py`). Infected uploads rejected before storage or parsing when `MALWARE_SCAN_PROVIDER=clamav`. |
| **Normalized transcripts & turns** | `transcripts`, `transcript_turns` | `90 days` (`RETENTION_TRANSCRIPTS_DAYS=90`) | Transactional scrub (`normalized_text = '[PURGED]'`, `purged_at = now`); hard-delete linked `transcript_turns` rows. | Yes | Executes inside the same DB transaction as draft invalidation (`CONTENT_PURGED`). |
| **Extracted items & evidence quotes** | `extracted_items` | `180 days` (`RETENTION_EXTRACTED_ITEMS_DAYS=180`) | Scrub `source_text = '[PURGED]'`, `model_reasoning_summary = ''`, set `purged_at = now`. Structural telemetry remains. | Yes | Prevents any draft from keeping unsupported quotes after purge. |
| **Draft revisions, approvals & ADF payloads** | `drafts`, `draft_revisions`, `approvals` | `365 days` (`RETENTION_DRAFTS_DAYS=365`) | Non-terminal drafts (`NEEDS_ISSUE`, `PENDING_REVIEW`, `APPROVED`, `POST_FAILED`, `POST_UNCERTAIN`, `MANUAL_REVIEW`) transition to `CONTENT_PURGED`; scrub `body_text = '[PURGED]'` and `adf_json = {}`. Retain `content_hash`, `jira_issue_key`, `posted_comment_id`, `posted_at`, `last_reminded_at`, `reminder_count`, and `approvals.active_review_seconds`. | Yes | Terminal posted Jira references stay intact for audit reconciliation. Reminder timestamps and active review seconds store numeric/timestamp metadata only (no message content). |
| **Cached Jira issue snapshots & candidates** | `jira_issue_snapshots`, `issue_candidates` | `30 days` (`RETENTION_JIRA_SNAPSHOTS_DAYS=30`) | Delete stale cache rows not needed for active review/audit; re-fetched live from Jira API during matching. | No (ephemeral cache) | Updated in real time when signed Jira webhooks are configured. |
| **Incoming webhook delivery ledger** | `webhook_events` | Operational window (align with `RETENTION_JIRA_SNAPSHOTS_DAYS`) | Delete aged delivery dedup rows via scheduled DB cleanup job. | No | Stores delivery ID, event type, issue key, status, and short summary only — no secrets or full transcripts. |
| **Provider usage counters** | `usage_counters` | Operational window (e.g., 90–365 days) | Aggregate or delete aged daily counter rows via scheduled DB cleanup job. | No | Stores per-tenant daily counts and `429` cooldown timestamps only. |
| **OAuth state & PKCE nonces** | `oauth_states` (Atlassian Jira connections); signed `HttpOnly` cookie (Atlassian/Google SSO) | `600 s` (`OAUTH_STATE_TTL_SECONDS=600`) | Single-use (`consumed_at`); expired `oauth_states` rows deleted by scheduled cleanup job. SSO state cookies expire in browser after 10 min. | No | Only SHA-256 hash of `state` and Fernet-encrypted PKCE verifier are stored server-side. |
| **Revoked session denylist** | `revoked_sessions` | Until `expires_at` (`SESSION_MAX_AGE_SECONDS`, default `12h`) | Delete rows where `expires_at < now` via scheduled cleanup job. | No | Stores SHA-256 hash of logged-out session nonce only (prevents cookie replay after logout). |
| **Auto-capture dedup IDs & reminders** | `meetings` (`external_provider`, `external_meeting_id`), `drafts` (`last_reminded_at`, `reminder_count`) | Follows parent `meetings` / `drafts` TTL | Retained as non-content metadata so deleted/purged meetings are not silently re-imported and reminders obey cooldown. | Yes (follows parent) | External Slack/Teams/webhook/SMTP reminders are strictly content-minimal (never send transcripts or draft text). |
| **OAuth tokens & webhook secrets** | `jira_connections` (`access_token_encrypted`, `refresh_token_encrypted`, `webhook_secret_encrypted`) | Until disconnect, expiry/revocation, or tenant deletion | Immediate wipe of encrypted token/webhook columns on disconnect (`DELETE /api/v1/jira/connections/{id}`). Disconnected rows are excluded from `GET /api/v1/jira/connections` immediately; metadata persists only for historical FK/audit integrity. | No | Encrypted at rest with Fernet (`TOKEN_ENCRYPTION_KEY`); Google SSO access tokens are used once server-side during callback to read verified profile and are **never persisted**. |
| **Synthetic Demo workspace data** | `tenants` (`demo-workspace`), `users` (`is_demo = true`), `meetings` (`is_demo = true`) | Development/test only (never created in `staging`/`production`) | Isolated from real tenants; `POST /api/v1/auth/demo` is blocked with `403` in `staging`/`production`. | No | Real Atlassian OAuth connections cannot be linked inside Demo Mode (`403 DEMO_OAUTH_DISABLED`). |
| **Audit events** | `audit_events` | `730 days` (`RETENTION_AUDIT_DAYS=730`) | Append-only during the retention window. Archive/anonymize only via privileged compliance workflow after TTL expires. | Yes (extends indefinitely) | DB triggers block `UPDATE`/`DELETE`. Metadata redaction strips tokens, auth headers, and transcript content. |
| **Atlassian Personal Data Reporting API** | `users`, `speaker_aliases`, `meeting_speaker_maps`, `jira_connections` (personal), `jira_issue_snapshots` | Periodic (`Cycle-Period` header) | `"closed"` accounts anonymized (`Former User`, `@deleted.local`, `is_active=false`, tokens wiped, aliases/snapshots scrubbed); `"updated"` refreshed from Jira `/rest/api/3/user`. | Audit rows kept intact (append-only) | Implemented in [`backend/app/services/personal_data_reporting.py`](../backend/app/services/personal_data_reporting.py) (`POST /api/v1/jira/personal-data/report` + CLI `python -m app.services.personal_data_reporting`). |
| **Self-service GDPR JSON export** | Read-only export across user's own rows (`users`, `project_access`, `speaker_aliases`, personal `jira_connections` metadata, `meetings`, `drafts`, `approvals`, `audit_events`) | On-demand download (`GET /api/v1/users/me/export`, `Cache-Control: no-store`) | Logs `USER_DATA_EXPORTED` audit event. | N/A | Strictly user-scoped; never includes password hashes, OAuth tokens, refresh tokens, or webhook secrets. |

---

## 2. Transactional Purge & Safety Invariants

1. **No Actionable Drafts Without Evidence:** Purging a meeting (`POST /api/v1/meetings/{meeting_id}/purge`, implemented in [`backend/app/services/retention_service.py`](../backend/app/services/retention_service.py)) atomically transitions every linked non-terminal draft to `CONTENT_PURGED`, scrubs `draft_revisions.body_text` and `adf_json`, removes uploaded objects from storage, scrubs `transcripts` / `extracted_items`, and deletes `transcript_turns` in a single database transaction.
2. **Legal Hold Enforcement:** When either `meetings.legal_hold = true` or `tenants.legal_hold = true`, `purge_meeting_content` refuses to delete content, marks the `retention_jobs` row as `SKIPPED_LEGAL_HOLD` (`items_skipped_legal_hold = 1`), and logs a `RETENTION_SKIPPED_LEGAL_HOLD` audit event.
3. **Job & Audit Tracking:** Every purge run creates a row in `retention_jobs` (`id`, `scope`, `target_id`, `status`, `items_purged`, `items_skipped_legal_hold`, `error_summary`, `created_at`, `completed_at`) and appends a `RETENTION_PURGED` event to `audit_events`.
4. **Append-Only Audit Triggers:** Migration [`0001_initial_schema.py`](../backend/migrations/versions/0001_initial_schema.py) installs database-level triggers (`trg_audit_events_no_update` and `trg_audit_events_no_delete` on SQLite; a `BEFORE UPDATE OR DELETE ON audit_events` trigger on PostgreSQL) to reject edits and deletions at the SQL layer.

---

## 3. Built-In Today vs. Operations Team Responsibilities

| Control | Built into Talk to Ticket Today | Must Be Configured by Company Ops |
|---|---|---|
| Per-meeting manual purge + legal hold check | Yes (`POST /api/v1/meetings/{meeting_id}/purge`) | Assign policy owner (`PROJECT_ADMIN` / `TEAM_LEAD`) |
| Immediate wipe & hiding of disconnected Jira credentials | Yes (`DELETE /api/v1/jira/connections/{id}`) | Revoke the OAuth app in Atlassian Admin if offboarding a tenant |
| Pre-storage malware scanning | Yes (optional `MALWARE_SCAN_PROVIDER=clamav`) | Deploy `clamd` sidecar or enable Azure Defender for Storage |
| Append-only `audit_events` DB triggers | Yes (SQLite & PostgreSQL migrations) | Restrict DB superuser/admin roles and ship logs to immutable SIEM/archive |
| Automated TTL sweeps (90 d / 180 d / 365 d / 730 d) | Policy constants & `retention_jobs` schema ready | Schedule a periodic cron / Azure Container Apps Job to invoke `purge_meeting_content` for expired meetings and prune cache/nonce tables |
| Periodic Atlassian Personal Data Reporting | Yes (`personal_data_reporting.py` API & CLI) | Schedule Container Apps Job / cron per Atlassian `Cycle-Period` |
| Backup & snapshot expiration | N/A (external infrastructure) | Set PostgreSQL PITR/backup retention and Blob soft-delete retention to match your approved TTLs, or use cryptographic erasure (KMS key destruction) |

---

## 4. Privileged Access & Backup Caveat

Application-level database triggers protect against application bugs and standard SQL tampering, **not** against a host or database superuser who can disable triggers, modify underlying SQLite/PostgreSQL storage, or read unencrypted backups. Enforce least-privilege DB roles, private VNet access, and encryption at rest (Azure Database for PostgreSQL TDE / CMK and Azure Storage encryption + lifecycle policies) in production.
