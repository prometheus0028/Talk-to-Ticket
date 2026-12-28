import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { motion } from "framer-motion";
import {
  AlertTriangle,
  ArrowRight,
  CheckCircle2,
  ClipboardCheck,
  Clock,
  FileText,
  HelpCircle,
  MessageSquarePlus,
  TrendingUp,
} from "lucide-react";
import { useState } from "react";
import { Link } from "react-router-dom";
import { StatusBadge } from "../components/StatusBadge";
import { api } from "../services/api";

export function OverviewPage() {
  const [baselineInput, setBaselineInput] = useState("4");
  const [hourlyRateInput, setHourlyRateInput] = useState("0");

  const parsedBaseline = Number(baselineInput);
  const baselineMin =
    baselineInput.trim() !== "" && Number.isFinite(parsedBaseline)
      ? Math.min(120, Math.max(0.5, parsedBaseline))
      : 4;
  const parsedRate = Number(hourlyRateInput);
  const hourlyRateInr =
    hourlyRateInput.trim() !== "" && Number.isFinite(parsedRate)
      ? Math.min(50000, Math.max(0, parsedRate))
      : 0;

  const { data, isLoading, isError } = useQuery({
    queryKey: ["dashboard-summary"],
    queryFn: api.getDashboard,
  });

  const metricsQuery = useQuery({
    queryKey: ["dashboard-metrics", baselineMin, hourlyRateInr],
    queryFn: () => api.getDashboardMetrics(baselineMin, hourlyRateInr),
    placeholderData: keepPreviousData,
  });

  if (isLoading) {
    return (
      <div className="space-y-4">
        <div className="h-8 w-56 animate-pulse rounded bg-[var(--bg-subtle)]" />
        <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-5">
          {Array.from({ length: 5 }).map((_, i) => (
            <div key={i} className="h-24 animate-pulse rounded-xl bg-[var(--bg-subtle)]" />
          ))}
        </div>
      </div>
    );
  }

  if (isError || !data) {
    return (
      <div className="card-surface p-6 text-sm text-[var(--danger)]">
        Could not load dashboard metrics. Verify backend availability and try refreshing.
      </div>
    );
  }

  const stats = [
    { label: "Meetings Processed", value: data.meetings_processed, icon: FileText, tone: "text-[var(--ink-primary)]" },
    { label: "Awaiting Review", value: data.drafts_awaiting_review, icon: ClipboardCheck, tone: "text-[var(--info)]" },
    { label: "Needs Issue Triage", value: data.needs_issue_triage, icon: HelpCircle, tone: "text-[var(--amber)]" },
    { label: "Blockers in Triage", value: data.blockers_awaiting_triage, icon: AlertTriangle, tone: "text-[var(--amber)]" },
    { label: "Posted to Jira", value: data.updates_posted, icon: CheckCircle2, tone: "text-[var(--accent)]" },
  ];

  return (
    <motion.div
      initial={{ opacity: 0, y: 6 }}
      animate={{ opacity: 1, y: 0 }}
      transition={{ duration: 0.2 }}
      className="space-y-6"
    >
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight">Workspace Overview</h1>
          <p className="text-sm text-[var(--ink-secondary)]">
            Track meeting processing, review progress, and approved Jira updates.
          </p>
        </div>
        <Link to="/meetings/new" className="btn-primary">
          <MessageSquarePlus className="h-4 w-4" aria-hidden="true" />
          New Meeting
        </Link>
      </div>

      {data.failed_or_uncertain_posts > 0 && (
        <div className="flex items-center justify-between rounded-xl border border-[#C72B32] bg-[#C72B32] px-4 py-3 text-sm text-white">
          <span className="flex items-center gap-2 font-medium">
            <AlertTriangle className="h-4 w-4" aria-hidden="true" />
            {data.failed_or_uncertain_posts} post(s) failed or have uncertain outcome requiring reconciliation.
          </span>
          <Link to="/triage" className="font-semibold underline">
            Open Triage
          </Link>
        </div>
      )}

      <section className="grid gap-4 sm:grid-cols-2 lg:grid-cols-5" aria-label="Workspace metrics">
        {stats.map((s) => {
          const Icon = s.icon;
          return (
            <div key={s.label} className="card-surface p-4">
              <div className="mb-2 flex items-center justify-between text-xs font-medium text-[var(--ink-secondary)]">
                <span>{s.label}</span>
                <Icon className={`h-4 w-4 ${s.tone}`} aria-hidden="true" />
              </div>
              <div className={`text-2xl font-semibold ${s.tone}`}>{s.value}</div>
            </div>
          );
        })}
      </section>

      <div className="grid gap-6 lg:grid-cols-2">
        <section className="card-surface p-5">
          <div className="mb-4 flex items-center justify-between">
            <h2 className="text-base font-semibold">Recent Meetings</h2>
            <Link to="/meetings" className="inline-flex items-center gap-1 text-xs font-medium text-[var(--accent)]">
              View all <ArrowRight className="h-3.5 w-3.5" aria-hidden="true" />
            </Link>
          </div>
          {data.recent_meetings.length === 0 ? (
            <div className="rounded-lg border border-[#D1D5DB] bg-transparent p-5 text-center text-sm text-[var(--ink-secondary)]">
              No meetings yet.
            </div>
          ) : (
            <ul className="divide-y divide-[var(--border-subtle)]">
              {data.recent_meetings.map((m) => (
                <li key={m.id} className="flex items-center justify-between py-3">
                  <div>
                    <Link to={`/meetings/${m.id}`} className="text-sm font-medium hover:text-[var(--accent)]">
                      {m.title}
                    </Link>
                    <div className="text-xs text-[var(--ink-muted)]">
                      {m.project_key} · {m.source_type.replace(/_/g, " ")}
                      {m.is_demo ? " · DEMO" : ""}
                    </div>
                  </div>
                  <ArrowRight className="h-4 w-4 text-[var(--ink-muted)]" aria-hidden="true" />
                </li>
              ))}
            </ul>
          )}
        </section>

        <section className="card-surface p-5">
          <div className="mb-4 flex items-center justify-between">
            <h2 className="text-base font-semibold">Recent Verified Posts</h2>
            <Link to="/review" className="inline-flex items-center gap-1 text-xs font-medium text-[var(--accent)]">
              Review Queue <ArrowRight className="h-3.5 w-3.5" aria-hidden="true" />
            </Link>
          </div>
          {data.recent_posts.length === 0 ? (
            <div className="rounded-lg border border-[#D1D5DB] bg-transparent p-5 text-center text-sm text-[var(--ink-secondary)]">
              No Jira posts yet.
            </div>
          ) : (
            <ul className="divide-y divide-[var(--border-subtle)]">
              {data.recent_posts.map((p) => (
                <li key={p.draft_id} className="flex items-center justify-between py-3">
                  <div>
                    <Link to={`/drafts/${p.draft_id}`} className="text-sm font-medium hover:text-[var(--accent)]">
                      {p.jira_issue_key}
                    </Link>
                    <div className="text-xs text-[var(--ink-muted)]">Comment ID: {p.posted_comment_id}</div>
                  </div>
                  <StatusBadge status="POSTED" />
                </li>
              ))}
            </ul>
          )}
        </section>
      </div>

      {/* Measured Quality & Estimated Time-Savings Dashboard */}
      {metricsQuery.data && (
        <section className="card-surface space-y-4 p-5" aria-label="Efficiency and quality metrics">
          <div className="flex flex-wrap items-start justify-between gap-3">
            <div>
              <h2 className="flex items-center gap-2 text-base font-semibold">
                <TrendingUp className="h-4 w-4 text-[#205A28]" aria-hidden="true" />
                Efficiency &amp; Quality Metrics
              </h2>
              <p className="mt-1 text-xs text-[var(--ink-secondary)]">
                Workspace turnaround, match quality, and estimated time savings.
              </p>
            </div>
            <div className="flex flex-wrap items-center gap-3 text-xs">
              <label className="flex flex-col gap-1">
                <span className="font-medium text-[var(--ink-secondary)]">Manual baseline (min/update)</span>
                <input
                  type="number"
                  min={0.5}
                  max={120}
                  step={0.5}
                  className="input-field !w-28 !py-1 !text-xs"
                  value={baselineInput}
                  onChange={(e) => setBaselineInput(e.target.value)}
                  onBlur={() => setBaselineInput(String(baselineMin))}
                />
              </label>
              <label className="flex flex-col gap-1">
                <span className="font-medium text-[var(--ink-secondary)]">Blended rate (₹/hr, opt.)</span>
                <input
                  type="number"
                  min={0}
                  max={50000}
                  step={100}
                  className="input-field !w-28 !py-1 !text-xs"
                  value={hourlyRateInput}
                  onChange={(e) => setHourlyRateInput(e.target.value)}
                  onBlur={() => setHourlyRateInput(String(hourlyRateInr))}
                />
              </label>
            </div>
          </div>

          <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
            <div className="rounded-lg border border-[#D1D5DB] bg-transparent p-3.5">
              <div className="flex items-center justify-between text-xs text-[var(--ink-secondary)]">
                <span>Median Approval Time</span>
                <Clock className="h-3.5 w-3.5 text-[#205A28]" aria-hidden="true" />
              </div>
              <div className="mt-1.5 text-xl font-semibold text-[var(--ink-primary)]">
                {metricsQuery.data.median_approval_seconds !== null
                  ? `${metricsQuery.data.median_approval_seconds}s`
                  : "—"}
              </div>
              <div className="mt-0.5 text-[11px] text-[var(--ink-muted)]">
                {metricsQuery.data.timing_source === "active_review"
                  ? "Active review"
                  : metricsQuery.data.timing_source === "mixed"
                    ? "Active + queue mixed"
                    : "Queue turnaround"}{" "}
                · {metricsQuery.data.approvals_count} approval(s)
                {metricsQuery.data.under_30s_rate !== null ? ` · ${metricsQuery.data.under_30s_rate}% ≤ 30s` : ""}
              </div>
            </div>

            <div className="rounded-lg border border-[#D1D5DB] bg-transparent p-3.5">
              <div className="text-xs text-[var(--ink-secondary)]">AI Match Acceptance</div>
              <div className="mt-1.5 text-xl font-semibold text-[var(--ink-primary)]">
                {metricsQuery.data.ai_match_acceptance_rate !== null
                  ? `${metricsQuery.data.ai_match_acceptance_rate}%`
                  : "—"}
              </div>
              <div className="mt-0.5 text-[11px] text-[var(--ink-muted)]">
                Measured · {metricsQuery.data.ai_match_accepted}/{metricsQuery.data.ai_match_total} kept top match
              </div>
            </div>

            <div className="rounded-lg border border-[#D1D5DB] bg-transparent p-3.5">
              <div className="text-xs text-[var(--ink-secondary)]">Evidence Validity</div>
              <div className="mt-1.5 text-xl font-semibold text-[#205A28]">
                {metricsQuery.data.evidence_valid_rate !== null
                  ? `${metricsQuery.data.evidence_valid_rate}%`
                  : "—"}
              </div>
              <div className="mt-0.5 text-[11px] text-[var(--ink-muted)]">
                Measured · {metricsQuery.data.evidence_valid_count}/{metricsQuery.data.evidence_items_total} verbatim
              </div>
            </div>

            <div className="rounded-lg border border-[#D1D5DB] bg-transparent p-3.5">
              <div className="text-xs text-[var(--ink-secondary)]">Est. Time Saved</div>
              <div className="mt-1.5 text-xl font-semibold text-[#205A28]">
                {metricsQuery.data.estimated_hours_saved} hrs
              </div>
              <div className="mt-0.5 text-[11px] text-[var(--ink-muted)]">
                Estimate ({metricsQuery.data.baseline_manual_minutes}m baseline × {metricsQuery.data.posted_count} posted)
                {hourlyRateInr > 0
                  ? ` · ₹${metricsQuery.data.estimated_value_saved_inr.toLocaleString("en-IN")}`
                  : ""}
              </div>
            </div>
          </div>
        </section>
      )}
    </motion.div>
  );
}
