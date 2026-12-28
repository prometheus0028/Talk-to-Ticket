# Talk to Ticket — Evaluation & Test Results Summary

All figures below were measured directly by running the repository's reproducible benchmark script, static/security scanners, and automated test suites on **2026-12-28**. No metrics are simulated or projected.

---

## 1. Deterministic Pipeline Benchmark

**Command:**
```powershell
backend\.venv\Scripts\python.exe backend\scripts\eval_benchmark.py
```

Runs 15 labeled synthetic standup turns through the real pipeline modules (`llm_extractor._extract_mock` → `evidence_validator.validate_candidate_item` → `jira_matcher.match_issue_candidates` → `owner_resolver.resolve_owner`), plus direct validator probes for indirect prompt injection and hallucinated quotes.

| Metric | Measured Result |
|---|---|
| Actionable / routed turns evaluated | `14` (Turn 10 prompt-injection turn dropped upstream by extractor) |
| Issue-match accuracy (incl. lexical-only BM25 match on Turn 4) | **`14 / 14` (`100.0%`)** |
| Evidence quote validity | **`14 / 14` (`100.0%`)** |
| Safety invariant checks passed | **`11 / 11` (`100.0%`)** |
| End-to-end deterministic pipeline runtime | **`12.02 ms`** |

### Safety Checks Breakdown
| Check | Result |
|---|---|
| Conflicting exact keys routed to `ambiguous` (`conflicting_issue_keys`) | Pass |
| Unknown key (`PROJ-999`) rejected (`issue_not_found`) | Pass |
| Relative date (`tomorrow`, `EOW`) flagged (`deadline_ambiguous`) | Pass |
| Numeric date (`05/06/2026`) flagged even when omitted from extractor output | Pass |
| Prompt injection blocked upstream by extractor (`prompt_injection_ignored`) | Pass |
| Prompt injection flagged deterministically by validator (`prompt_injection_detected`) | Pass |
| Negation preserved verbatim (`not fixed`) | Pass |
| Reported speech left owner unresolved (`said he fixed`) | Pass |
| Duplicate alias collision left owner unresolved (`owner_ambiguous`) | Pass |
| First-person self-commitment resolved via confirmed speaker map | Pass |
| Synthetic hallucinated quote rejected (`evidence_valid = false`) | Pass |

---

## 2. Automated Verification Matrix

### Backend (`backend/`)
| Check | Command | Result |
|---|---|---|
| Lint & security style rules | `ruff check app migrations scripts` | **Pass** (`All checks passed!`, exit `0`) |
| Strict static typing | `mypy app` | **Pass** (`Success: no issues found in 91 source files`, exit `0`) |
| Python security scan | `bandit -r app -x app/tests -ll` | **Pass** (`0` Medium / `0` High across `14,749` LOC, exit `0`; `7` Low informational, `0` skipped) |
| Database migration head | `alembic upgrade head` | **Pass** (`0005_active_review_seconds`, `27` tables) |
| Integration & security suite | `pytest -v` | **Pass** (`81 passed, 1 warning in 42.68s`, `16` test files, exit `0`) |

*(The single warning is an upstream `StarletteDeprecationWarning` on `httpx` with `starlette.testclient`.)*

**Backend Test Suites Included (`16` files, `81` tests):**
`test_azure_and_sso_handover.py` (3), `test_demo_login.py` (1 — demo isolation, zero duplicate sync names, `403 DEMO_OAUTH_DISABLED`, disconnect removal, production self-registration block), `test_flag_resolution.py` (1 — auto-clear on issue selection, kind confirmation, speaker confirmation, due date), `test_google_sso.py` (1 — PKCE `S256`, state mismatch, unverified email rejection, verified provisioning), `test_optional_enhancements.py` (3), `test_perf_pagination_malware.py` (4 — constant-query batch loading, audit pagination offsets, ClamAV clean/infected/unreachable/disabled), `test_personal_data_reporting.py` (3), `test_phase1_enterprise.py` (4), `test_phase2_3_readiness.py` (4), `test_ppt_enhancements.py` (4), `test_security_hardening.py` (8), `test_slice1_auth_and_policy.py` (12), `test_slice1_jira_connection.py` (6), `test_slice2_ingestion_and_stt.py` (10), `test_slice3_to_6_pipeline_and_posting.py` (11), `test_slice7_new_features.py` (6).

### Frontend (`frontend/`)
| Check | Command | Result |
|---|---|---|
| TypeScript check | `npm run typecheck` | **Pass** (exit `0`) |
| ESLint + `jsx-a11y` | `npm run lint` | **Pass** (exit `0`) |
| Unit / safety UI tests | `npm run test` (`vitest run`) | **Pass** (`5 passed` in `src/test/App.test.tsx`, `1.69s`, exit `0`) |
| Production build | `npm run build` (`vite build`) | **Pass** (`dist/assets/index-DpRgGJxz.js`, exit `0`) |

---

## 3. Limitations & Live-Pilot Measurements Recommended

1. **Synthetic vs. real meetings:** `eval_benchmark.py` exercises the deterministic mock extractor and real validation/matching/owner-resolution logic. Before company-wide rollout, run a pilot over anonymized internal meetings with your production LLM (`azure_openai`) to measure real-world extraction precision/recall.
2. **Timed approval & ROI figures:** Live turnaround (`median_approval_seconds`, `% ≤ 30s`), AI match acceptance %, and estimated hours saved are computed automatically inside **Overview → Efficiency & Quality Metrics** (`GET /api/v1/dashboard/metrics`) once real drafts are approved and posted. Time saved is explicitly labeled as an estimate based on the configurable manual-update baseline (`default: 4 min/update`).
3. **External providers:** Google OAuth, Teams, Zoom, Google Meet, and ClamAV adapters were verified with mocked transports/clients; live tenant smoke testing is recommended after production credentials and infrastructure are configured.
