# Talk to Ticket — Company Handover & Deployment Guide

This guide covers everything your engineering, DevOps, and security teams need to configure, deploy, operate, and use **Talk to Ticket** in production on **Azure + Atlassian Jira Cloud** — with no missing credentials, settings, or operational caveats.

---

## 1. Safety & Architecture Overview

Talk to Ticket turns meeting artifacts — Minutes of Meeting (`.docx`, `.pdf`), transcripts (`.txt`, `.md`, `.vtt`, `.srt`), and pasted notes — into **evidence-backed Jira update drafts** with mandatory human review before anything touches Jira.

**Non-negotiable invariants enforced on the backend:**
- **No autonomous Jira writes:** AI never posts comments, approves drafts, creates issues, assigns owners, or changes Jira fields.
- **Verbatim evidence separation:** `extracted_items.source_text` stores the exact quote and is kept separate from the polished third-person `draft_revisions.body_text`.
- **No invented data:** Unknown owners stay `Unresolved`; relative/ambiguous dates raise blocking flags until a human picks an exact `YYYY-MM-DD` date; hallucinated issue keys are rejected.
- **Mandatory pre-post gates:** Approval and posting require a matched Jira ticket, a live Jira **Assignee** validated against the team list, an **exact due date (`YYYY-MM-DD`)**, and zero unresolved blocking flags.
- **Hash-bound approvals:** Approving a draft binds cryptographically to `(revision_id, content_hash)` (SHA-256). Editing creates a new revision and automatically clears prior approval.
- **Safe posting & idempotency:** Duplicate extraction runs and duplicate comments are blocked; `POST_UNCERTAIN` timeouts require paginated comment reconciliation before retry; optional Jira field syncing (`Assignee` + `Due date`) runs only when explicitly checked and fails non-fatally without rolling back a posted comment.
- **Tenant & project isolation:** Every query enforces `tenant_id` and explicit `project_access` membership. Even `PROJECT_ADMIN` users cannot access projects they are not assigned to.
- **Append-only audit trail:** Database triggers block `UPDATE`/`DELETE` on `audit_events`; log/metadata redaction strips secrets, auth headers, and transcript text.
- **Fail-closed production startup:** In `APP_ENV=staging` or `APP_ENV=production`, startup aborts if placeholder secrets, SQLite, `COOKIE_SECURE=false`, non-`https://` URLs (`production`), or wildcard `CORS_ORIGINS=*` (`production`) are detected.

---

## 2. Quick Local Run (2 Minutes, Zero External Keys)

Copy [`.env.example`](.env.example) to `.env` and leave the defaults (`mock` / `local` / `browser`):

```powershell
# Terminal 1 — Backend API (http://localhost:8000)
cd backend
uv sync --extra dev
.\.venv\Scripts\alembic.exe upgrade head
.\.venv\Scripts\python.exe -m app.db.seed
.\.venv\Scripts\uvicorn.exe app.main:app --reload --port 8000

# Terminal 2 — Frontend UI (http://localhost:5173)
cd frontend
npm install
npm run dev
```

Open `http://localhost:5173/login` and click **Enter Mock / Demo Mode** to launch the isolated synthetic workspace immediately (no credentials required).

*(Always use `http://localhost:5173`, not `127.0.0.1:5173`, so HttpOnly session, CSRF, and OAuth state cookies share the same host.)*

---

## 3. Complete Environment Variable & Credential Setup (`.env.example`)

Copy [`.env.example`](.env.example) to `.env` (or map each key into **Azure Container Apps secrets / Key Vault**). Every section below matches `.env.example`.

### A. Core Application & Security Keys (`APP_*`, `SESSION_*`, `TOKEN_*`, `COOKIE_SECURE`)
| Variable | Production Value / How to Generate |
|---|---|
| `APP_ENV` | `production` (or `staging` / `development`) |
| `APP_BASE_URL` | Public HTTPS API URL, e.g. `https://api.yourcompany.com` (must use `https://` in production) |
| `FRONTEND_BASE_URL` | Public HTTPS UI URL, e.g. `https://tickets.yourcompany.com` (must use `https://` in production) |
| `CORS_ORIGINS` | Comma-separated allowed UI origins (exact match, e.g. `https://tickets.yourcompany.com`) |
| `SESSION_SECRET_KEY` | Generate: `python -c "import secrets; print(secrets.token_hex(32))"` |
| `TOKEN_ENCRYPTION_KEY` | Generate Fernet key (encrypts OAuth tokens & webhook secrets at rest): `python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"` |
| `COOKIE_SECURE` | `true` in staging/production (requires HTTPS) |

### B. Database (`DATABASE_URL`)
1. In **Azure Portal** → **Create a resource** → **Azure Database for PostgreSQL flexible server**.
2. Choose region, admin credentials, and create database **`talk_to_ticket`**.
3. Under **Networking**, allow your Azure Container Apps / VNet access and enforce TLS.
4. Set:
   ```env
   DATABASE_URL=postgresql+psycopg://USER:PASSWORD@your-pg-server.postgres.database.azure.com:5432/talk_to_ticket?sslmode=require
   ```
   *(If self-hosting Postgres via [`docker-compose.prod.yml`](docker-compose.prod.yml) instead of Azure Managed Postgres, also add `POSTGRES_USER` and `POSTGRES_PASSWORD` to `.env`.)*

### C. Background Worker (`WORKER_MODE`)
- `durable_db`: inline execution inside the API process (convenient for local dev).
- `queue_worker`: **recommended for production** — API enqueues durable DB jobs (`processing_jobs`) with lease recovery, and a separate worker container executes `python -m app.workers.runner` (`--once` and `--poll-seconds` flags supported).

### D. File Storage (`STORAGE_*`, `AZURE_STORAGE_*`, `S3_*`)
Supported backends: `local`, `azure_blob` (recommended on Azure), or `s3` (AWS S3 / Cloudflare R2 / MinIO / GCS interop).
Limits: `MAX_UPLOAD_MB` (default `25`, range `1–200`), `MAX_PDF_PAGES` (default `100`).

**Azure Blob Storage setup (`STORAGE_BACKEND=azure_blob`):**
1. **Azure Portal** → **Create a resource** → **Storage account** (Standard, LRS/GRS).
2. **Containers** → create a **Private** container named `talk-to-ticket`.
3. Set `STORAGE_BACKEND=azure_blob`, `AZURE_STORAGE_CONTAINER=talk-to-ticket`, `AZURE_STORAGE_PREFIX=uploads`.
4. **Auth Option 1 (Connection String):** Security + networking → **Access keys** → copy into `AZURE_STORAGE_CONNECTION_STRING`.
5. **Auth Option 2 (Managed Identity, recommended):** Assign **Storage Blob Data Contributor** to your Azure Container App identity, set `AZURE_STORAGE_ACCOUNT_URL=https://<account>.blob.core.windows.net`, and leave `AZURE_STORAGE_CONNECTION_STRING` empty.

**S3-compatible alternative (`STORAGE_BACKEND=s3`):** Fill `S3_BUCKET`, `S3_ENDPOINT_URL` (leave empty for AWS S3), `S3_REGION`, `S3_ACCESS_KEY_ID`, `S3_SECRET_ACCESS_KEY`, `S3_PREFIX`. Objects are written with `ServerSideEncryption="AES256"`.

*(Note: `azure-storage-blob`, `azure-identity`, and `boto3` are pre-installed in [`backend/Dockerfile`](backend/Dockerfile). If running outside Docker, install the package for your chosen backend manually.)*

### E. Atlassian Jira Cloud OAuth 2.0 & "Sign in with Atlassian" (`JIRA_*`, `ATLASSIAN_*`)

Only **one** company Jira/IT administrator needs to use the Atlassian Developer Console — **individual employees never open it**.

> **Ownership tip:** Register the app under a **shared company/IT account** (e.g., `platform-integrations@yourcompany.com`) rather than a single employee's personal profile, because Atlassian Developer Console apps belong to the creating account. For clean isolation, create **separate** OAuth apps for `staging` and `production`.

1. Open [Atlassian Developer Console](https://developer.atlassian.com/console/myapps/) → **Create → OAuth 2.0 integration**.
2. Name the app (e.g., `Talk to Ticket` or `Talk to Ticket (Prod)`).
3. **Permissions** *(click **Add** on each API, then **Configure**, and enable the exact scopes)*:
   - **User Identity API** → **`read:me`** *(required for "Sign in with Atlassian" profile lookup)*.
   - **Jira platform REST API** → **`read:jira-user`**, **`read:jira-work`**, **`write:jira-work`** *(the backend automatically requests `offline_access` for rotating refresh tokens)*.
4. **Authorization → OAuth 2.0 (3LO) → Configure** → paste **BOTH** Callback URLs (one per line, **exact match with no trailing slash**), then click **Save changes**:
   ```text
   https://api.yourcompany.com/api/v1/jira/connections/oauth/callback
   https://api.yourcompany.com/api/v1/auth/atlassian/callback
   ```
   *(For local testing, replace `https://api.yourcompany.com` with `http://localhost:8000`.)*
5. **Distribution → Sharing *(CRITICAL for company-wide access)*:**
   - By default, every new OAuth 2.0 (3LO) app starts as **`Not sharing`**, which lets **only the app creator** sign in.
   - Switch status to **`Sharing`** *(or **`Sharing within organization`**, if shown)* and save *(fill in your company's vendor name, internal contact email, or privacy URL if prompted)*.
   - **Personal Data Declaration → Yes:** Talk to Ticket stores Atlassian `accountId`, display name, and email, and **implements Atlassian's Personal Data Reporting API** (`POST https://api.atlassian.com/app/report-accounts/`, batches of 90, GDPR erasure for `"closed"` accounts, profile refresh for `"updated"` accounts, `Cycle-Period` and `429 Retry-After` handling) via [`backend/app/services/personal_data_reporting.py`](backend/app/services/personal_data_reporting.py):
     - **Admin API trigger:** `POST /api/v1/jira/personal-data/report` (`PROJECT_ADMIN` + CSRF)
     - **Scheduled CLI job (recommended in production):** `python -m app.services.personal_data_reporting` (run periodically via Azure Container Apps Job / cron per Atlassian's `Cycle-Period` guidance)
     - Check **"I confirm that I've implemented the Personal Data Reporting API"** once your company schedules the periodic runner.
   - You do **not** need to publish the app publicly on the Atlassian Marketplace for internal company use.
6. **Settings** → copy:
   - **Client ID** → `ATLASSIAN_CLIENT_ID`
   - **Secret** → `ATLASSIAN_CLIENT_SECRET` *(store in Azure Key Vault / Container Apps secrets — never commit or share in chat)*
7. Set in `.env` (or cloud secret manager):
   ```env
   JIRA_MODE=oauth_3lo
   ATLASSIAN_REDIRECT_URI=https://api.yourcompany.com/api/v1/jira/connections/oauth/callback
   ATLASSIAN_SSO_REDIRECT_URI=https://api.yourcompany.com/api/v1/auth/atlassian/callback
   ATLASSIAN_SSO_AUTO_PROVISION=true
   ATLASSIAN_SCOPES=read:me read:jira-work write:jira-work read:jira-user offline_access
   JIRA_REQUEST_TIMEOUT_SECONDS=15
   ```
8. **How everyone else in the company accesses it:**
   - Employees simply open `https://tickets.yourcompany.com`, click **Sign in with Atlassian**, and approve the consent prompt once.
   - Atlassian issues a per-user token encrypted at rest on the backend (`TOKEN_ENCRYPTION_KEY`); every user can see and act only on the Jira sites, projects, and permissions they already hold in Jira.
   - If your organization enforces app restrictions in **`admin.atlassian.com`**, allowlist the new OAuth app there.
   - **First admin sign-in checklist:** After deployment, have a Jira Project Admin sign in first → verify **Jira Connections** shows **Shared Workspace** → click **Discover Projects** to enable company projects → open **Audit & Settings → Sync from Jira** → then have a **second employee** (non-admin) sign in to confirm `Sharing` and role mirroring work end to end.
9. **Rotation & offboarding tips:**
   - If you rotate `ATLASSIAN_CLIENT_SECRET` in Developer Console, immediately update the backend secret and restart both API and Worker containers.
   - Disconnecting inside **Jira Connections** wipes encrypted tokens immediately; removing a user's Jira access blocks them on subsequent API calls and logins.
   - **When to use `service_account` instead:** `oauth_3lo` is recommended because Jira comments and ticket creations are attributed to the actual human user. If you explicitly prefer a single shared bot account, set `JIRA_MODE=service_account` and fill `JIRA_SERVICE_ACCOUNT_BASE_URL`, `JIRA_SERVICE_ACCOUNT_EMAIL`, and `JIRA_SERVICE_ACCOUNT_TOKEN` server-side (never sent from the browser).

### E2. Optional "Sign in with Google" OAuth 2.0 (`GOOGLE_*`)
The login screen supports **Sign in with Atlassian**, **Sign in with Google**, and (in `development`/`test` only) **Enter Mock / Demo Mode**.

1. Open [Google Cloud Console](https://console.cloud.google.com/) → create or select a project *(use your company's Google Workspace organisation for production, or **No organisation** for local testing)*.
2. Configure **APIs & Services → OAuth consent screen** (set **Internal** for Google Workspace companies, or **External** + add **Test users** while testing) with scopes `openid`, `email`, and `profile`.
3. Go to **Credentials → + Create Credentials → OAuth client ID → Web application**.
4. Add **Authorized JavaScript origins**:
   ```text
   https://tickets.yourcompany.com
   ```
   *(Local testing: `http://localhost:5173`.)*
5. Add **Authorized redirect URIs** *(exact match, no trailing slash)*:
   ```text
   https://api.yourcompany.com/api/v1/auth/google/callback
   ```
   *(Local testing: `http://localhost:8000/api/v1/auth/google/callback`.)*
6. Set `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`, and `GOOGLE_REDIRECT_URI` on the backend. Flows enforce PKCE (`S256`), signed `HttpOnly` state cookies, constant-time state comparison, and **`email_verified = true`**. Demo accounts cannot be hijacked via Google SSO. Once signed in, users link their Jira Cloud site via **Jira Connections → Connect with Atlassian**.

### F. LLM Extraction (`LLM_*`, `AZURE_OPENAI_*`, `OPENAI_*`)
**Recommended enterprise setup (Azure OpenAI):**
1. **Azure Portal** → create an **Azure OpenAI** (or Azure AI Foundry) resource.
2. In **Deployments**, deploy a chat model (e.g., `gpt-4o-mini` or `gpt-4o`) → `AZURE_OPENAI_DEPLOYMENT`.
3. Copy **Endpoint** (`AZURE_OPENAI_ENDPOINT`) and **KEY 1** (`AZURE_OPENAI_API_KEY`) from **Keys and Endpoint**.
4. Set:
   ```env
   LLM_PROVIDER=azure_openai
   AZURE_OPENAI_API_VERSION=2024-10-21
   ```
**Other supported providers:**
- `LLM_PROVIDER=openai` → set `OPENAI_API_KEY`, `OPENAI_MODEL`.
- `LLM_PROVIDER=openai_compatible` → set `LLM_BASE_URL`, `LLM_API_KEY`, `LLM_MODEL` (e.g., Groq, Gemini OpenAI endpoint, OpenRouter, or self-hosted vLLM/Ollama).

### G. Text-to-Speech (`TTS_PROVIDER`, `AZURE_SPEECH_*`)
1. **Azure Portal** → create an **Azure AI Services — Speech** resource.
2. Copy **KEY 1** (`AZURE_SPEECH_KEY`) and **Location/Region** (`AZURE_SPEECH_REGION`, e.g., `eastus`).
3. Set `TTS_PROVIDER=azure_speech` and optionally `AZURE_SPEECH_VOICE` (default `en-US-JennyNeural`; supports any Azure Neural voice).
   *(If left as `TTS_PROVIDER=browser`, playback uses built-in browser `SpeechSynthesis`. On error, the UI degrades gracefully without blocking review.)*

### H. OCR for Scanned PDFs (`OCR_ENABLED`)
- Set `OCR_ENABLED=true` in Docker/Linux deployments (`tesseract-ocr` is pre-installed in [`backend/Dockerfile`](backend/Dockerfile), and `pypdfium2` installs via `pdfplumber`).
- Keep `OCR_ENABLED=false` on hosts without Tesseract installed; scanned PDFs emit an explicit `OCR_ENGINE_UNAVAILABLE` warning rather than silently dropping pages.

### I. Governance & Retention Defaults (`ALLOW_SELF_APPROVAL`, `RETENTION_*`)
- `ALLOW_SELF_APPROVAL=true` (enabled by default so work owners with approval permission can approve their own drafts; set to `false` or toggle in **Audit & Settings** to enforce 4-eyes review).
- `ALLOW_LOCAL_REGISTRATION=false` (recommended default; **automatically enforced off** whenever `APP_ENV=staging` or `APP_ENV=production` so only SSO sign-in is available and arbitrary external accounts cannot self-register).
- `RATE_LIMIT_ENABLED=true` (enables per-client sliding-window throttling; pair with Azure Front Door WAF / API Management / Redis when scaling past 1 replica).
- Retention TTLs (`RETENTION_UPLOADED_FILES_DAYS=90`, `RETENTION_TRANSCRIPTS_DAYS=90`, `RETENTION_EXTRACTED_ITEMS_DAYS=180`, `RETENTION_DRAFTS_DAYS=365`, `RETENTION_JIRA_SNAPSHOTS_DAYS=30`, `RETENTION_AUDIT_DAYS=730`). See [`docs/RETENTION_MATRIX.md`](docs/RETENTION_MATRIX.md) for enforcement vs. cloud scheduling responsibilities.

### J. Optional Reviewer Notifications & Pending-Approval Reminders (`SLACK_WEBHOOK_URL`, `TEAMS_WEBHOOK_URL`, `NOTIFICATION_WEBHOOK_URL`, `SMTP_*`)
- **Slack:** Create an app at `api.slack.com/apps` → **Incoming Webhooks** → paste into `SLACK_WEBHOOK_URL`.
- **Microsoft Teams:** Channel **··· → Workflows / Connectors → Incoming Webhook** → paste into `TEAMS_WEBHOOK_URL`.
- **Generic webhook:** Set `NOTIFICATION_WEBHOOK_URL` to receive structured JSON (`event_type`, `project_key`, `issue_key`, `draft_id`, `url`, `text`).
- **SMTP Email (optional, for absent-owner reminders):** Set `SMTP_HOST`, `SMTP_PORT` (`587`), `SMTP_USE_TLS=true`, `SMTP_USERNAME`, `SMTP_PASSWORD`, and `SMTP_FROM_EMAIL` (`.local`/`.invalid` addresses are skipped automatically).
- Strictly **content-minimal**: triggers on `DRAFT_POSTED`, `POST_UNCERTAIN`, `POST_FAILED`, and `PENDING_APPROVAL_REMINDER` with project/issue key, age in hours, and login-gated deep link only — transcripts, quotes, and draft text are **never** sent. Per-draft cooldown is tracked via `drafts.last_reminded_at` and `drafts.reminder_count`.

### K. Optional Meeting Auto-Capture Adapters (`TEAMS_CAPTURE_*`, `ZOOM_CAPTURE_*`, `GMEET_CAPTURE_*`)
All three adapters are **disabled by default**, use **HTTPS-only** endpoints with host checks, deduplicate by `(tenant_id, external_provider, external_meeting_id)`, and import transcripts with `diarization_confirmed=false` (speakers must still be confirmed by a human):
- **Microsoft Teams:** Azure Portal → Entra ID → App registration → grant Application permissions `OnlineMeetings.Read.All` and `OnlineMeetingTranscript.Read.All` + Teams Application Access Policy → set `TEAMS_CAPTURE_TENANT_ID`, `TEAMS_CAPTURE_CLIENT_ID`, `TEAMS_CAPTURE_CLIENT_SECRET`, and `TEAMS_CAPTURE_ORGANIZER_USER_ID`.
- **Zoom:** `marketplace.zoom.us` → Server-to-Server OAuth app → add `cloud_recording:read:list_user_recordings:admin` (or user-level equivalent) → set `ZOOM_CAPTURE_ACCOUNT_ID`, `ZOOM_CAPTURE_CLIENT_ID`, and `ZOOM_CAPTURE_CLIENT_SECRET`.
- **Google Meet:** Google Cloud Console → enable Google Drive API → create Service Account JSON (`drive.readonly`) → share the **Meet Recordings** folder with the service account email as **Viewer** → set `GMEET_CAPTURE_SERVICE_ACCOUNT_JSON` (single-line JSON) and `GMEET_CAPTURE_FOLDER_ID`.

### L. Optional Vector / Semantic Embeddings (`EMBEDDINGS_*`)
Disabled by default (`EMBEDDINGS_PROVIDER=none`, exact-key + BM25 matching runs with zero external calls). To add semantic cosine similarity for Jira issue matching:
- **Azure OpenAI:** Deploy an embeddings model (e.g., `text-embedding-3-small`) and set `EMBEDDINGS_PROVIDER=azure_openai` + `AZURE_OPENAI_EMBEDDINGS_DEPLOYMENT`.
- **OpenAI:** Set `EMBEDDINGS_PROVIDER=openai`, `EMBEDDINGS_MODEL=text-embedding-3-small`, and `EMBEDDINGS_API_KEY` (falls back to `OPENAI_API_KEY`).
- **OpenAI-compatible / self-hosted:** Set `EMBEDDINGS_PROVIDER=openai_compatible`, `EMBEDDINGS_BASE_URL`, `EMBEDDINGS_API_KEY`, and `EMBEDDINGS_MODEL`.
- **Safety rule:** Semantic similarity **never** overrides a contradictory exact Jira key in evidence; secrets are redacted before leaving the process, and provider failures fall back cleanly to BM25 + exact-key.

### M. Optional Upload Malware Scanning (`MALWARE_SCAN_PROVIDER`, `CLAMAV_*`)
Disabled by default (`MALWARE_SCAN_PROVIDER=none`). To scan uploaded files before they are stored or parsed:
- **ClamAV (`clamd`):** Deploy a `clamd` sidecar/container reachable on TCP port `3310` and set `MALWARE_SCAN_PROVIDER=clamav`, `CLAMAV_HOST=<hostname>`, `CLAMAV_PORT=3310`, `CLAMAV_TIMEOUT_SECONDS=10`, and `MALWARE_SCAN_FAIL_CLOSED=true` (rejects uploads with `503` if the scanner is unreachable; infected payloads always return `400 MALWARE_DETECTED`).
- **Azure Defender for Storage (recommended on Azure):** Enable Microsoft Defender for Storage malware scanning directly on your private Azure Blob Storage account in addition to (or instead of) `clamd`.

---

## 4. Real Jira Permission & Role Hierarchy Mirroring

When a user clicks **Sign in with Atlassian**, Talk to Ticket calls `/rest/api/3/mypermissions` globally and for every accessible Jira project, automatically linking all sites and re-syncing roles on **every login**:

| Jira Permissions Returned | Talk to Ticket Role | Project Access Flags |
|---|---|---|
| Global `ADMINISTER` or any project `ADMINISTER_PROJECTS` | `PROJECT_ADMIN` | `can_admin=true`, `can_approve=true`, `is_project_lead=true` on administered projects |
| `EDIT_ISSUES` or `ASSIGN_ISSUES` (without admin) | `TEAM_LEAD` | `can_approve=true`, `can_admin=false` |
| `BROWSE_PROJECTS` only | `MEMBER` | `can_read=true`, `can_approve=false`, `can_admin=false` |
| `BROWSE_PROJECTS = false` | Excluded from project | No access granted |
| Transient permission API failure | Fails closed to least privilege | `can_read=true`, `can_comment=false`, `can_approve=false`, `can_admin=false` |

- **Shared Workspace vs. Personal Jira Connections (Role-Protected):**
  - **`Sign in with Atlassian`** (login page) authenticates the user, creates/joins the shared company workspace keyed by Jira `cloud_id`, and mirrors real Jira roles & projects on every sign-in.
  - **`Connect with Atlassian`** (**Jira Connections**) links an additional **Personal** Jira Cloud site to an already signed-in user (an admin can later promote it to **Shared Workspace**). Inside Demo Mode, clicking it signs out and navigates to `/login`, and `POST /api/v1/jira/connections/oauth/start` returns `403 DEMO_OAUTH_DISABLED` server-side so live Jira sites stay isolated from the sandbox.
  - **Only `PROJECT_ADMIN` users** can switch the active Jira Cloud site, modify/save enabled projects, change scope, generate/rotate webhook secrets, or **disconnect** a `SHARED WORKSPACE` connection. Controls are hidden/disabled for non-admin team members in the UI and strictly blocked (`403 INSUFFICIENT_ROLE`) on the backend.
  - **`PERSONAL`** OAuth connections remain private to the creating user — other team members cannot view, use, modify, or disconnect them (and only the owner can disconnect their own personal connection).
  - **Multi-connection project & issue visibility:** **Jira Sites & Enabled Projects** and **Authorized Issues** display projects/issues from every active connection simultaneously (grouped per connection). Clicking **Validate** validates permissions and immediately runs **Discover Projects** for that connection. **Disconnect** wipes all encrypted tokens/webhook secrets immediately, logs `CONNECTION_REVOKED`, and removes the connection from `GET /api/v1/jira/connections`.
- Placeholder accounts previously synced via **Sync from Jira** (`@jira-synced.local` when Atlassian hides a teammate's email) are automatically upgraded on their first real Atlassian sign-in by matching `jira_account_id`; directory syncing also matches by `jira_account_id` before falling back to email to prevent duplicate entries.

---

## 5. Production Deployment on Azure

Docker manifests are already included in the repository ([`backend/Dockerfile`](backend/Dockerfile), [`frontend/Dockerfile`](frontend/Dockerfile), [`frontend/nginx.conf`](frontend/nginx.conf), [`docker-compose.prod.yml`](docker-compose.prod.yml)).

### Recommended Azure Container Apps / App Service Topology
1. **Build & push images** to Azure Container Registry (`az acr build` or CI/CD):
   - Backend image (used by migration job, API, and worker): `backend/Dockerfile`
   - Frontend image: `frontend/Dockerfile`
2. **Pre-deploy migration job (must finish before starting API/worker):**
   ```bash
   alembic upgrade head
   ```
3. **API service** (`backend/Dockerfile`):
   - Command: `uvicorn app.main:app --host 0.0.0.0 --port 8000`
   - Health probe: `GET /api/v1/health`
   - Env: `APP_ENV=production`, `WORKER_MODE=queue_worker`, plus all secrets from Section 3.
   - *(Note on SSE: configure ingress/proxy timeout ≥ `3600s` and disable response buffering so `/api/v1/events/stream` delivers real-time updates reliably.)*
4. **Worker service** (`backend/Dockerfile`):
   - Command: `python -m app.workers.runner`
   - Env: identical backend secrets + `WORKER_MODE=queue_worker`.
   - Handles `pipeline_run` jobs with lease recovery and graceful `SIGTERM` shutdown.
5. **Frontend service** (`frontend/Dockerfile`):
   - Serves the compiled React SPA via `nginx:1.27-alpine` with security headers (`nosniff`, `DENY`, `strict-origin-when-cross-origin`) and SSE-safe `/api/` proxying.
   - *(Note: `frontend/nginx.conf` proxies `/api/` to `http://api:8000/api/` — update `proxy_pass` if your Azure API container uses a different internal hostname, or route `/api/*` directly via Azure Front Door / Container Apps ingress.)*

### Self-Hosted VM Alternative (Docker Compose)
```bash
docker compose -f docker-compose.prod.yml up -d --build
```
Starts `db` (PostgreSQL 16), `migrate` (`alembic upgrade head`), `api`, `worker`, and `frontend` using `.env` (must include `POSTGRES_USER` and `POSTGRES_PASSWORD` for the `db` container).

---

## 6. Post-Deployment Setup

### Post-Deployment Jobs: Webhooks, Reminders & Retention
1. **Real-Time Jira Webhooks:** Sign in as `PROJECT_ADMIN` → **Jira Connections** → **Real-Time Jira Webhook** → **Generate Webhook Secret**, then paste the URL and HMAC-SHA256 secret into **Jira Admin → System → Webhooks** (Issue `created`, `updated`, `deleted`).
2. **Absent-Owner / Pending-Approval Reminders (Optional):** Configure `SLACK_WEBHOOK_URL`, `TEAMS_WEBHOOK_URL`, `NOTIFICATION_WEBHOOK_URL`, or `SMTP_*` in `.env` (strictly content-minimal — never sends transcripts). Trigger manually from **Review Queue → Send Pending Reminders** or schedule a daily cron / Azure Container Apps Job:
   ```bash
   python -m app.services.reminder_service --min-age-hours 24 --cooldown-hours 24
   ```
3. **Owner Self-Approval Policy (Option B):** `ALLOW_SELF_APPROVAL` defaults to `true` (each owner with approval permission can approve their own draft). A `PROJECT_ADMIN` can toggle it off anytime under **Audit & Settings → Workspace Approval Policy** to enforce 4-eyes review (every change logs `GOVERNANCE_POLICY_UPDATED` in `audit_events`).
4. **Optional Meeting Auto-Capture (Disabled by Default):** Configure any of the three providers in `.env` (`.env.example` Section 12), then sync under **New Meeting → Import from Teams, Zoom, or Google Meet**:
   - **Microsoft Teams:** Entra ID App Registration with `OnlineMeetings.Read.All` and `OnlineMeetingTranscript.Read.All` application permissions + Teams Application Access Policy + `TEAMS_CAPTURE_ORGANIZER_USER_ID`.
   - **Zoom:** Server-to-Server OAuth app with `cloud_recording:read:list_user_recordings:admin` (or user-level equivalent).
   - **Google Meet:** Google Cloud Service Account JSON (`drive.readonly`) shared as Viewer on the target Meet Recordings Drive folder (`GMEET_CAPTURE_FOLDER_ID`).
   *(Imported transcripts are deduplicated and marked unconfirmed until a human confirms speakers.)*
5. **Retention & Lifecycle Scheduling:** See [`docs/RETENTION_MATRIX.md`](docs/RETENTION_MATRIX.md) Section 3 for Azure Blob lifecycle rules, PostgreSQL backup retention, and scheduled sweeps.

---

## 7. Everyday Team Workflow

1. **Sign in via Jira:** Click **Sign in with Atlassian**. Your Jira sites, projects, and real permission tier sync automatically.
2. **Manage projects & team:** Admins discover/enable Jira projects under **Jira Connections** (choose **Shared Workspace** vs. **Personal** scope) and sync team members under **Audit & Settings → Sync from Jira**.
3. **Create a meeting & run extraction:** Click **New Meeting**, pick a Jira project, drag-and-drop multiple MoM/transcript files (reordered if needed), paste notes (with optional **Live Dictation**), or click **Sync Now** under **Import from Teams, Zoom, or Google Meet** if configured; confirm speaker identities, then click **Run Extraction & Match**.
4. **Review, resolve & post:** Open any draft in **Review Queue** (or **Triage** for unmatched/failed/uncertain items):
   - Check the **`ConfidenceBadge`** (`high` / `medium` / `low` / `uncalibrated` + candidate score) next to each matched ticket.
   - Compare **Exact Source Evidence** against the editable **Proposed Jira Comment** (with optional read-aloud playback).
   - Select **Jira Assignee** from the live team dropdown, apply an **Exact Due Date (`YYYY-MM-DD`)**, adjust **Statement Type** / **Work Owner**, and resolve all blocking flags. Flags remain visible until resolved: clicking **Resolve** scrolls to, highlights, and focuses the exact control (or navigates to **Speaker Identity Confirmation** on the meeting page for `speaker_unconfirmed`); **Type uncertain** includes a **Confirm current** action when the suggested type is already right; inspection-only safety flags (`evidence_not_mappable`, `prompt_injection_detected`, `transcription_low_confidence`) expose **Mark reviewed** only after inspection.
   - Unsaved comment edits trigger a `beforeunload` warning and an in-page confirmation dialog before navigating away.
   - **Meetings** uses 250 ms debounced search; **Meetings**, **Review Queue**, and **Audit Log** support Previous / Next pagination with `AbortSignal` request cancellation; the sidebar and top bar remain fixed while scrolling.
   - If no Jira ticket exists yet, click **Create New Jira Ticket** to create and link one with confirmation.
   - Click **Approve Exact Revision** (owners with approval permission can self-approve by default; admins can toggle 4-eyes review in **Audit & Settings → Workspace Approval Policy**), then **Post to Jira** (optionally check the box to also sync Jira's own **Assignee** & **Due date** fields on the ticket).
   - Use **Review Queue → Send Pending Reminders** (`Team Lead` / `Project Admin`) to nudge absent owners with a dry-run preview before sending.
   - Open **Overview → Efficiency & Quality Metrics** to monitor measured active review time (with queue-turnaround fallback for older rows), AI match acceptance %, evidence validity %, and configurable estimated time/₹ saved.
   - Open **Audit & Settings → Privacy & Personal Data Export** anytime to download a redacted JSON copy of your own account data (`GET /api/v1/users/me/export`).
   - Open tabs sync automatically via SSE, show soft viewer presence, and pop a conflict modal if a teammate saves a newer revision while you are editing.

---

## 8. API & Database Reference

### Backend API Route Groups (`/api/v1`)
| Prefix / Router | Key Endpoints |
|---|---|
| `health` | `GET /health`, `GET /config/public` |
| `auth` | `POST /auth/register` *(disabled in staging/prod)*, `POST /auth/login` *(API/test only)*, `POST /auth/demo` *(dev/test only)*, `POST /auth/logout`, `GET /auth/me`, `POST /auth/atlassian/start`, `GET /auth/atlassian/callback`, `POST /auth/google/start`, `GET /auth/google/callback` |
| `jira` | `GET /jira/connections`, `POST /jira/connections/mock`, `POST /jira/connections/service-account`, `POST /jira/connections/oauth/start`, `GET /jira/connections/oauth/callback`, `GET .../sites`, `GET .../projects`, `POST .../projects/discover`, `PUT .../projects`, `PUT .../site`, `PUT .../scope`, `POST .../webhook-secret`, `POST .../validate`, `DELETE .../connections/{id}`, `GET /jira/issues`, `GET /jira/assignable-users`, `POST /jira/personal-data/report` |
| `meetings` | `POST/GET /meetings`, `GET /meetings/{id}`, `POST/GET /meetings/{id}/files`, `GET .../download`, `DELETE .../{file_id}`, `POST /meetings/{id}/parse`, `PUT /meetings/{id}/transcript`, `PUT /meetings/{id}/speakers` |
| `speech` | `POST /speech/tts` |
| `workflow` | `POST /meetings/{id}/process`, `GET /meetings/{id}/runs/{run_id}`, `GET /meetings/{id}/items`, `POST /meetings/{id}/purge`, `PUT /items/{item_id}/issue`, `GET /drafts` *(offset/limit)*, `GET /triage`, `GET/PATCH /drafts/{id}`, `GET .../revisions`, `PUT .../reviewer`, `POST .../approve`, `POST .../reject`, `POST .../withdraw-approval`, `PATCH .../details`, `POST .../reopen`, `POST .../create-issue`, `POST .../post`, `POST .../reconcile`, `GET .../audit`, `GET /audit` *(offset/limit)*, `GET /users/directory`, `POST /users/sync-jira`, `DELETE /users/directory/{id}`, `GET/POST /aliases`, `GET /dashboard/summary` |
| `governance` | `GET/PUT /settings/governance`, `POST /reminders/send`, `GET /dashboard/metrics`, `GET /users/me/export` |
| `meeting-integrations` | `GET /integrations/meetings/status`, `POST /integrations/meetings/sync` |
| `events` | `GET /events/stream` (SSE), `POST/GET /drafts/{id}/presence`, `GET /usage/summary` |
| `webhooks` | `POST /webhooks/jira/{connection_id}` |

### Database Schema (`27` tables, Migrations `0001`–`0005_active_review_seconds`)
- **Identity & Access:** `tenants`, `users`, `project_access`, `speaker_aliases`, `revoked_sessions`
- **Jira & Sync:** `jira_connections`, `jira_sites`, `oauth_states`, `jira_issue_snapshots`, `issue_candidates`, `webhook_events`
- **Meetings & Extraction:** `meetings`, `meeting_files`, `transcripts`, `transcript_turns`, `meeting_speaker_maps`, `processing_runs`, `processing_jobs`, `extracted_items`
- **Drafts, Approvals & Posting:** `drafts`, `draft_revisions`, `approvals`, `post_attempts`, `duplicate_reservations`
- **Governance & Usage:** `audit_events` *(append-only trigger)*, `retention_jobs`, `usage_counters`

---

## 9. Troubleshooting

| Issue | Likely Cause & Fix |
|---|---|
| `redirect_uri is not registered for client` on Atlassian SSO | Add **both** callback URLs (`/api/v1/jira/connections/oauth/callback` and `/api/v1/auth/atlassian/callback`) with **no trailing slash** in Atlassian Developer Console → **Authorization → OAuth 2.0 (3LO) → Configure** and click **Save changes**. |
| Only the app creator can sign in; other employees get an access error | In Atlassian Developer Console → **Distribution**, switch the app from **Not sharing** to **Sharing** (or **Sharing within organization**). Also check third-party app controls in `admin.atlassian.com`. |
| `invalid_client` after updating Atlassian credentials | Verify `ATLASSIAN_CLIENT_ID` / `ATLASSIAN_CLIENT_SECRET` match the active secret in Developer Console, update Key Vault / `.env`, and restart API and Worker containers. |
| User profile or `read:me` fails on Atlassian SSO | In Atlassian Developer Console → **Permissions → User Identity API**, add `read:me`. |
| Session/CSRF lost after sign-in locally | Open the UI at `http://localhost:5173` (not `127.0.0.1`) and match `APP_BASE_URL` / `FRONTEND_BASE_URL` / `CORS_ORIGINS`. |
| Production container fails immediately on boot | Check logs for `validate_runtime_safety()` message: replace placeholder secrets, switch off SQLite, set `COOKIE_SECURE=true`, use `https://` URLs, and ensure `CORS_ORIGINS` has no `*`. |
| Scanned PDF shows `OCR_ENGINE_UNAVAILABLE` | `tesseract-ocr` is not installed on the host. Use [`backend/Dockerfile`](backend/Dockerfile) with `OCR_ENABLED=true`, or install Tesseract locally. |
| `Storage` error mentioning `boto3` or `azure-storage-blob` | Pre-installed inside `backend/Dockerfile`; if running outside Docker, install the missing SDK in your virtualenv. |
| `Provider Usage & Rate Limits` is empty | Usage counters currently record posting and issue-creation calls (`workflow.py`), not logins or member syncs. |

---

## 10. Handover Checklist

### Before Sending the Repository (Source Code Hygiene)
- [ ] **Exclude** `.env` (contains personal credentials).
- [ ] **Exclude** `backend/data/` (contains local SQLite DB with real Jira data/tokens).
- [ ] **Exclude** `backend/.venv/`, `frontend/node_modules/`, `frontend/dist/`, and cache folders (`__pycache__`, `.mypy_cache`, `.pytest_cache`, `.ruff_cache`).
- [ ] Confirm `.env.example`, `README.md`, `HANDOFF_GUIDE.md`, `docs/DESIGN_NOTE.md`, `docs/RESULTS_SUMMARY.md`, `docs/RETENTION_MATRIX.md`, `backend/scripts/eval_benchmark.py`, `docker-compose.prod.yml`, `backend/Dockerfile`, and `frontend/Dockerfile` are included.

### Before Production Go-Live (Company DevOps Team)
- [ ] Build & smoke-test `backend/Dockerfile`, `frontend/Dockerfile`, and `docker-compose.prod.yml` in the target Azure environment (images were authored as manifests; Docker Desktop was not run on the handover workstation).
- [ ] Register the company's own Atlassian OAuth 2.0 (3LO) app under a shared IT/team email (separate apps for staging and production), add `read:me` + Jira scopes, register **both** HTTPS callback URLs (no trailing slash), and enable **Distribution → Sharing**.
- [ ] *(Optional)* Configure **Sign in with Google** OAuth credentials (`GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`, `GOOGLE_REDIRECT_URI`) and enable **ClamAV** (`MALWARE_SCAN_PROVIDER=clamav`) or **Azure Defender for Storage** malware scanning.
- [ ] Verify a **second non-admin employee** can sign in via Atlassian SSO (confirms `Sharing`, org allowlisting, and real Jira role mirroring).
- [ ] Provision Azure Database for PostgreSQL, private Azure Blob Storage container, Azure OpenAI (chat model), and optional Azure AI Speech.
- [ ] Generate fresh `SESSION_SECRET_KEY` and `TOKEN_ENCRYPTION_KEY` in Key Vault / Container Apps secrets.
- [ ] Configure `APP_ENV=production`, `COOKIE_SECURE=true`, `ALLOW_SELF_APPROVAL=true` (or `false` if 4-eyes review is required), `WORKER_MODE=queue_worker`, and `OCR_ENABLED=true`.
- [ ] Run `alembic upgrade head`, verify `GET /api/v1/health`, and sign in with Atlassian to confirm real Jira role mirroring (`PROJECT_ADMIN`, `TEAM_LEAD`, `MEMBER`).
- [ ] Generate and register the signed Jira webhook URL in Jira Admin.
- [ ] Configure Azure Blob lifecycle rules, PostgreSQL backup TTLs, a scheduled retention sweep job matching [`docs/RETENTION_MATRIX.md`](docs/RETENTION_MATRIX.md), a daily reminder job (`python -m app.services.reminder_service`) if reminders are used, and a periodic job running `python -m app.services.personal_data_reporting` (Atlassian Personal Data Reporting API).
- [ ] Verify end-to-end on one pilot project before enabling all company Jira projects.
