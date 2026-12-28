# Talk to Ticket

**Talk to Ticket** converts meeting records — Minutes of Meeting (`.docx`, `.pdf`), transcripts (`.txt`, `.md`, `.vtt`, `.srt`), and pasted notes — into **evidence-backed Jira update drafts** with mandatory human review before anything writes to Jira.

> **Core Safety Rule:** AI proposes. Deterministic services validate. An authorized human approves. Only the backend posts the exact approved revision to Jira.

> **Deploying for your company or setting up Azure + Jira Cloud + Google SSO?** See [**`HANDOFF_GUIDE.md`**](HANDOFF_GUIDE.md) and [`.env.example`](.env.example) for step-by-step credential setup, Azure deployment architecture, API reference, security controls, and the handover checklist.

---

## How It Works

```text
Meeting Input (MoM / Transcript / Paste / Optional Auto-Capture)
  └─► Safe Parse, Malware Scan (opt.) & Optional OCR
        └─► Speaker Identity Confirmation (Jira-Synced Team Directory)
              └─► AI Extraction (Verbatim Quote + Third-Person Proposed Comment)
                    └─► Deterministic Validation + Project-Scoped Jira Matching
                          └─► Human Review (Assignee + Exact Due Date + Flags + Comment Preview)
                                └─► Immutable Revision Approval (SHA-256 Hash-Bound)
                                      └─► Backend Jira REST v3 Post + Optional Field Sync
                                            └─► Live SSE Sync + Audit Log
```

---

## Key Capabilities

- **SSO & Isolated Mock/Demo Sign-In:** Sign in with **Atlassian OAuth 2.0 (3LO)** (PKCE `S256`, signed `HttpOnly` state cookie, real Jira role hierarchy mirrored globally and per project) or **Google OAuth 2.0** (PKCE `S256`, strict `email_verified` check). In `development`/`test` only, **Enter Mock / Demo Mode** starts an isolated synthetic workspace backed by mock Jira/LLM adapters (hidden and `403`-blocked in `staging`/`production`). API self-registration is enforced off in `staging`/`production`.
- **3 Meeting Input Modes + Multi-File Drag-and-Drop:** Drag-and-drop or select **multiple** MoM/transcript files in order (`.docx`, text or scanned `.pdf` with optional Tesseract OCR, `.txt`, `.md`, `.vtt`, `.srt`) with reorder/remove controls, or paste text with optional **Live Browser Dictation**.
- **Evidence-Backed AI Extraction:** Keeps verbatim `source_text` strictly separate from the polished third-person `proposed_comment` (uses actual speaker names and exact calendar dates, normalizes spoken Jira keys such as `"TTT 1"` → `"TTT-1"`, preserves negations/blockers/hedges, flags ambiguous numeric dates like `05/06/2026`, rejects hallucinated keys/dates, and isolates prompt-injection text).
- **Safe Jira Matching, Spoken Introductions & Confidence Scores:** Matches authorized tickets using exact-key + BM25 + metadata + optional semantic/vector embeddings (`EMBEDDINGS_PROVIDER`, disabled by default; never overrides a contradictory exact key, never cross-project), with a low-confidence `description_overlap` fallback for small ticket corpora. Displays a transparent **`ConfidenceBadge`** (`high` / `medium` / `low` / `uncalibrated` plus score), auto-suggests speaker mappings from explicit spoken self-introductions (never guesses duplicate names), and lets reviewers **Create a New Jira Ticket** with explicit approval.
- **Human Review, Smart Flag Resolution & Governance Gates:** Every edit creates a new immutable SHA-256 hash-bound revision, with **unsaved-changes protection** (`beforeunload` + confirmation modal). Approving and posting require a matched Jira issue, a live Jira **Assignee** from the dropdown (server-validated), an **exact due date (`YYYY-MM-DD`)**, and zero unresolved blocking flags. Ambiguity flags remain visible until resolved: clicking **Resolve** scrolls to, highlights, and focuses the exact control (or navigates to **Speaker Identity Confirmation** on the meeting page), **Type uncertain** supports one-click **Confirm current**, and inspection-only safety flags expose **Mark reviewed** only after inspection. **Owner Self-Approval** defaults to enabled; `PROJECT_ADMIN` can toggle it off in **Audit & Settings → Workspace Approval Policy** to enforce 4-eyes review (logged as `GOVERNANCE_POLICY_UPDATED`). Tracks foreground **active review seconds**, enforces duplicate-run/duplicate-comment blocking, supports optional opt-in syncing of Jira's **Assignee** & **Due date** fields, and provides paginated reconciliation for `POST_UNCERTAIN` outcomes.
- **Multi-Connection Jira Management & Real-Time Sync:** Manage multiple connected Jira sites simultaneously — **Jira Sites & Enabled Projects** and **Authorized Issues** display projects/issues from every active connection (e.g., both Mock Sandbox and live Atlassian OAuth) grouped per connection. Clicking **Validate** validates permissions and runs **Discover Projects** immediately; **Connect with Atlassian** links additional sites to an already signed-in account (and in Demo Mode redirects to `/login`; server returns `403 DEMO_OAUTH_DISABLED`); **Disconnect** wipes tokens immediately and hides the connection from the active list; the **Sandbox Mode** button turns solid green (**Connected**) when a mock sandbox is active. Supports **Shared Workspace** vs. **Personal** scope (Shared Workspace management is restricted to `PROJECT_ADMIN`), Jira-synced Team Members Directory (deduplicated by `jira_account_id` and email), signed HMAC-SHA256 incoming Jira webhooks with remote edit/deletion warnings, live SSE updates across open tabs, soft draft presence, stale-revision conflict modal, and DB-backed provider usage / rate-limit tracking.
- **Performance & Navigation Ergonomics:** Fixed left sidebar and sticky top bar; constant-query batch loading for meetings, drafts, and triage lists; **250 ms debounced search** on Meetings; TanStack Query **`AbortSignal` cancellation** on stale in-flight requests; and **Previous / Next pagination** on Meetings, Review Queue, and Audit Log (`offset`/`limit`).
- **Absent-Owner Reminders, GDPR Export & Efficiency Dashboard:** Trigger strictly content-minimal reminders (project key, ticket key, age, login-gated link — never transcripts) via Slack, Teams, generic webhook, or optional SMTP email from **Review Queue → Send Pending Reminders** or `python -m app.services.reminder_service` (24 h cooldown). Includes **Self-Service GDPR JSON Export** (`GET /api/v1/users/me/export` in **Audit & Settings** — zero secrets/tokens). **Overview → Efficiency & Quality Metrics** displays measured active review time (with queue-turnaround fallback), AI match acceptance %, evidence validity %, and configurable baseline estimated time/₹ saved.
- **Optional Meeting Auto-Capture (Teams / Zoom / Google Meet):** Disabled-by-default HTTPS-only adapters sync transcripts directly into draft-ready meetings from **New Meeting → Import from Teams, Zoom, or Google Meet** (`diarization_confirmed=false` until a human confirms speakers; deduplicated per provider meeting ID).
- **Read-Only Text-to-Speech Playback:** Uses **Azure AI Speech Neural TTS** when configured, with automatic fallback to browser `SpeechSynthesis`. Never autoplays and never approves or writes to Jira.
- **Cloud-Ready Storage, Malware Scanning, Worker & Privacy Controls:** Supports SQLite (local dev) and PostgreSQL (production); Local, Azure Blob Storage (connection string or Managed Identity), and S3-compatible object storage (S3/R2/MinIO/GCS); optional **ClamAV `clamd` TCP malware scanning** (`MALWARE_SCAN_PROVIDER=clamav`, disabled by default; fail-closed or fail-open per config); standalone durable queue worker (`python -m app.workers.runner`); append-only `audit_events` DB triggers; legal-hold-aware transactional meeting purges; Atlassian Personal Data Reporting API integration; and fail-closed production config validation.

---

## Tech Stack

| Layer | Technologies |
|---|---|
| **Backend** | Python `3.11`–`3.13`, FastAPI, SQLAlchemy `2.0`, Alembic, Pydantic v2, httpx, Argon2id (`argon2-cffi`), Fernet (`cryptography`), `itsdangerous`, `structlog`, `rank-bm25`, `python-docx`, `pypdf`, `pdfplumber`, `pypdfium2` + Tesseract OCR |
| **Frontend** | React `19`, TypeScript, Vite, Tailwind CSS v4, TanStack Query v5, React Router v7, Radix Dialog, Lucide Icons, Framer Motion |
| **Database** | SQLite (single-user local dev) · PostgreSQL `16` (multi-user / production, `27` tables, `5` Alembic migrations) |
| **Cloud / AI / Auth** | Atlassian Jira Cloud REST v3 + OAuth 2.0 (3LO), Google OAuth 2.0 (PKCE `S256`), Azure OpenAI (LLM & Embeddings), Azure AI Speech (Neural TTS), Azure Blob Storage / S3-compatible storage, OpenAI & OpenAI-compatible endpoints, optional ClamAV |
| **Testing & Quality** | `pytest`, `respx`, `ruff`, `mypy --strict`, `bandit`, `vitest`, `eslint` (`jsx-a11y`), Playwright + `@axe-core/playwright` |
| **Containers** | `backend/Dockerfile` (API + Worker + `tesseract-ocr` + cloud SDKs), `frontend/Dockerfile` (`nginx:1.27-alpine` with SSE-safe `/api/` proxy), `docker-compose.prod.yml` |

---

## Prerequisites

- **Python** `3.11`–`3.13` (recommended via [`uv`](https://docs.astral.sh/uv/))
- **Node.js** `20+` and `npm`
- *(Optional for local deployment)* Docker + Docker Compose
- *(Optional for local scanned-PDF OCR)* `tesseract-ocr` (pre-installed in [`backend/Dockerfile`](backend/Dockerfile))

---

## Quick Start (Download Dependencies & Run Locally)

### 1. Copy the environment template

```powershell
git clone https://github.com/prometheus0028/Talk-to-Ticket.git
cd Talk-to-Ticket
Copy-Item .env.example .env
```

*(macOS/Linux: `cp .env.example .env`)*

The defaults run locally in sandbox/mock mode with zero external credentials. To connect **Azure Cloud**, **Atlassian Jira Cloud OAuth / SSO**, or **Google OAuth**, follow [**`HANDOFF_GUIDE.md`**](HANDOFF_GUIDE.md).

### 2. Install backend dependencies & initialize the database

Using `uv` (recommended):

```powershell
cd backend
uv sync --extra dev
.\.venv\Scripts\alembic.exe upgrade head
.\.venv\Scripts\python.exe -m app.db.seed
```

*(Standard `pip` alternative: create a virtualenv, run `pip install -e ".[dev]"`, then `alembic upgrade head` and `python -m app.db.seed`. If connecting to Azure Blob or S3 without Docker, also install `azure-storage-blob azure-identity` or `boto3`.)*

### 3. Install frontend dependencies

```powershell
cd ..\frontend
npm install
```

*(Optional, for Playwright E2E tests: `npx playwright install chromium`.)*

### 4. Start the application

Open separate terminals and visit **`http://localhost:5173`** (always use `localhost`, not `127.0.0.1`, so session and OAuth cookies share the same host):

```powershell
# Terminal 1 — Backend API (http://localhost:8000)
cd backend
.\.venv\Scripts\uvicorn.exe app.main:app --reload --port 8000

# Terminal 2 — Frontend UI (http://localhost:5173)
cd frontend
npm run dev

# Terminal 3 — Optional separate queue worker (required when WORKER_MODE=queue_worker)
cd backend
.\.venv\Scripts\python.exe -m app.workers.runner
```

*(macOS/Linux: use `.venv/bin/uvicorn` and `.venv/bin/python`.)*

*(Windows shortcut: `scripts\start_dev.ps1` starts the dev stack from a single script.)*

### 5. Sign in

Open `http://localhost:5173/login`:

- **Mock / Demo Mode (development/test only):** Click **Enter Mock / Demo Mode** to launch the isolated synthetic workspace immediately (no password needed; automatically seeds sample users, meetings, and mock Jira issues).
- **Atlassian Jira Cloud SSO (`JIRA_MODE=oauth_3lo`):** Click **Sign in with Atlassian** once `ATLASSIAN_*` keys and both callback URLs are configured per [`HANDOFF_GUIDE.md`](HANDOFF_GUIDE.md).
- **Google SSO (optional):** Click **Sign in with Google** once `GOOGLE_CLIENT_ID` and `GOOGLE_CLIENT_SECRET` are configured per [`HANDOFF_GUIDE.md`](HANDOFF_GUIDE.md).

---

## Containerized Production Stack (Docker Compose)

Ready-to-use container manifests are included in [`backend/Dockerfile`](backend/Dockerfile), [`frontend/Dockerfile`](frontend/Dockerfile), [`frontend/nginx.conf`](frontend/nginx.conf), and [`docker-compose.prod.yml`](docker-compose.prod.yml):

```bash
# Ensure .env is populated for production (including POSTGRES_USER / POSTGRES_PASSWORD for the db service)
docker compose -f docker-compose.prod.yml up -d --build
```

For managed **Azure Container Apps** / **Azure Database for PostgreSQL** / **Azure Blob Storage** deployment, see Section 5 of [**`HANDOFF_GUIDE.md`**](HANDOFF_GUIDE.md).

---

## Verification & Quality Checks

```powershell
# Backend (from backend/)
.\.venv\Scripts\ruff.exe check app migrations scripts
.\.venv\Scripts\mypy.exe app
.\.venv\Scripts\bandit.exe -r app -x app/tests -ll
.\.venv\Scripts\pytest.exe -v
.\.venv\Scripts\python.exe scripts\eval_benchmark.py

# Frontend (from frontend/)
npm run typecheck
npm run lint
npm run test
npm run build
```

---

## Documentation

| File | Purpose |
|---|---|
| [**`HANDOFF_GUIDE.md`**](HANDOFF_GUIDE.md) | Complete company handover guide: every credential in `.env.example`, Atlassian & Google OAuth setup, Jira role hierarchy, Azure deployment, webhooks, reminders, auto-capture, malware scanning, API & DB overview, troubleshooting, and handoff checklist |
| [`.env.example`](.env.example) | Single unified environment configuration template |
| [`docs/DESIGN_NOTE.md`](docs/DESIGN_NOTE.md) | Architecture & safety-invariant design note |
| [`docs/RESULTS_SUMMARY.md`](docs/RESULTS_SUMMARY.md) | Reproducible benchmark metrics, security scan output, and automated test results |
| [`docs/RETENTION_MATRIX.md`](docs/RETENTION_MATRIX.md) | Data retention TTLs, legal holds, purge mechanics, append-only audit triggers, and cloud lifecycle obligations |

---

## Repository Structure

```text
Talk_to_Ticket/
├── README.md
├── HANDOFF_GUIDE.md
├── .env.example
├── docker-compose.prod.yml
├── docs/
│   ├── DESIGN_NOTE.md
│   ├── RESULTS_SUMMARY.md
│   └── RETENTION_MATRIX.md
├── scripts/
│   └── start_dev.ps1
├── backend/
│   ├── Dockerfile               # Non-root Python 3.11 + tesseract-ocr + boto3 + Azure SDKs
│   ├── pyproject.toml
│   ├── alembic.ini
│   ├── scripts/
│   │   └── eval_benchmark.py    # Deterministic 15-turn safety & matching benchmark
│   ├── migrations/versions/     # 0001_initial_schema .. 0005_active_review_seconds
│   └── app/
│       ├── main.py
│       ├── api/                 # auth, deps, events, governance, health, integrations, jira, meetings, speech, webhooks, workflow
│       ├── core/                # config, crypto, errors, logging, policy, rate_limit, security
│       ├── db/                  # base, models (27 tables), seed
│       ├── integrations/
│       │   ├── jira/            # base, mock_adapter, cloud_adapter, oauth (PKCE S256)
│       │   └── meetings/        # base, teams_adapter, zoom_adapter, google_meet_adapter
│       ├── schemas/             # Pydantic request/response schemas
│       ├── services/            # adf_builder, audit_service, embeddings, event_bus, evidence_validator, jira_matcher, jql_builder, llm_extractor, malware_scanner, mom_parser, notifications, ocr_service, owner_resolver, personal_data_reporting, pipeline_service, posting_service, rate_limiter, reminder_service, retention_service, reviewer_policy, storage, stt_adapter, transcript_parser, tts_adapter, upload_guard
│       ├── workers/             # queue, runner
│       └── tests/               # 16 test suites (81 tests)
└── frontend/
    ├── Dockerfile               # Multi-stage Vite build -> Nginx 1.27
    ├── nginx.conf               # SPA routing + security headers + SSE-safe /api/ proxy
    ├── package.json
    ├── playwright.config.ts
    ├── e2e/                     # Playwright + @axe-core/playwright smoke tests
    └── src/
        ├── app/
        ├── components/          # AppShell, ConfidenceBadge, ConfirmDialog, FlagInfo, ModeBanner, StatusBadge, TtsPlayer
        ├── hooks/               # useAuth, useLiveEvents, useSpeechRecognition, useSpeechSynthesis
        ├── pages/               # Overview, Meetings, NewMeeting, MeetingWorkspace, ReviewQueue, DraftReview, Triage, JiraConnections, AuditSettings, Login
        ├── services/            # typed API client & DTOs
        ├── styles/              # Tailwind v4 design system
        └── test/                # Vitest unit/safety tests
```

> **Security reminder:** Never commit or share a real `.env` file or local `backend/data/talk_to_ticket.db`. Share only the repository source, [`.env.example`](.env.example), and [`HANDOFF_GUIDE.md`](HANDOFF_GUIDE.md).
