import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { ArrowRight, Bell } from "lucide-react";
import { useState } from "react";
import { Link } from "react-router-dom";
import { ConfidenceBadge } from "../components/ConfidenceBadge";
import { ConfirmDialog } from "../components/ConfirmDialog";
import { StatusBadge } from "../components/StatusBadge";
import { useAuth } from "../hooks/useAuth";
import { api, ApiClientError } from "../services/api";
import type { ReminderSendResult } from "../services/types";

const PAGE_SIZE = 20;

export function ReviewQueuePage() {
  const { user } = useAuth();
  const [statusFilter, setStatusFilter] = useState("");
  const [assignedToMe, setAssignedToMe] = useState(false);
  const [page, setPage] = useState(0);
  const [reminderPreview, setReminderPreview] = useState<ReminderSendResult | null>(null);
  const [reminderBusy, setReminderBusy] = useState(false);
  const [reminderMsg, setReminderMsg] = useState<{ kind: "ok" | "err"; text: string } | null>(null);

  const canSendReminders = user && ["team_lead", "project_admin"].includes(user.role);

  const { data, isLoading } = useQuery({
    queryKey: ["drafts", statusFilter, assignedToMe, page],
    queryFn: ({ signal }) =>
      api.listDrafts({
        status: statusFilter || undefined,
        assigned_to_me: assignedToMe,
        offset: page * PAGE_SIZE,
        limit: PAGE_SIZE,
        signal,
      }),
    placeholderData: keepPreviousData,
  });

  const hasPrev = page > 0;
  const hasNext = (data?.length ?? 0) === PAGE_SIZE;

  const handlePreviewReminders = async () => {
    setReminderBusy(true);
    setReminderMsg(null);
    try {
      const preview = await api.sendReminders({ min_age_hours: 0, cooldown_hours: 24, dry_run: true });
      setReminderPreview(preview);
    } catch (err) {
      setReminderMsg({
        kind: "err",
        text: err instanceof ApiClientError ? err.body.message : "Could not check pending drafts for reminders.",
      });
    } finally {
      setReminderBusy(false);
    }
  };

  const handleConfirmSendReminders = async () => {
    setReminderBusy(true);
    setReminderMsg(null);
    try {
      const res = await api.sendReminders({ min_age_hours: 0, cooldown_hours: 24, dry_run: false });
      setReminderPreview(null);
      setReminderMsg({
        kind: "ok",
        text:
          res.channels_delivered.length > 0
            ? `Sent reminders for ${res.sent}/${res.eligible} draft(s) via ${res.channels_delivered.join(", ")} (${res.skipped_cooldown} skipped by 24h cooldown).`
            : `Recorded reminder cooldown for ${res.eligible} eligible draft(s). Configure Slack, Teams, webhook, or SMTP to deliver external nudges.`,
      });
    } catch (err) {
      setReminderPreview(null);
      setReminderMsg({
        kind: "err",
        text: err instanceof ApiClientError ? err.body.message : "Failed to dispatch reminders.",
      });
    } finally {
      setReminderBusy(false);
    }
  };

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h1 className="text-2xl font-semibold">Review Queue</h1>
          <p className="text-sm text-[var(--ink-secondary)]">
            Verify evidence and approve draft updates.
          </p>
        </div>
        {canSendReminders && (
          <button
            type="button"
            className="btn-secondary !py-2 !text-xs"
            disabled={reminderBusy}
            onClick={() => void handlePreviewReminders()}
          >
            <Bell className="h-3.5 w-3.5" aria-hidden="true" />
            {reminderBusy ? "Checking..." : "Send Pending Reminders"}
          </button>
        )}
      </div>

      {reminderMsg && (
        <div
          role={reminderMsg.kind === "err" ? "alert" : "status"}
          className={`rounded-lg border border-[#D1D5DB] bg-transparent px-3.5 py-2.5 text-xs font-medium ${
            reminderMsg.kind === "ok" ? "text-[#205A28]" : "text-[#C72B32]"
          }`}
        >
          {reminderMsg.text}
        </div>
      )}

      <div className="card-surface flex flex-wrap items-center gap-4 p-4">
        <label className="flex items-center gap-2 text-xs font-medium">
          Status:
          <select
            className="input-field !w-auto !py-1 !text-xs"
            value={statusFilter}
            onChange={(e) => {
              setStatusFilter(e.target.value);
              setPage(0);
            }}
          >
            <option value="">All statuses</option>
            <option value="PENDING_REVIEW">Pending Review</option>
            <option value="NEEDS_ISSUE">Needs Issue</option>
            <option value="APPROVED">Approved</option>
            <option value="POSTED">Posted</option>
            <option value="POST_UNCERTAIN">Post Uncertain</option>
            <option value="POST_FAILED">Post Failed</option>
            <option value="REJECTED">Rejected</option>
          </select>
        </label>
        <label className="flex items-center gap-2 text-xs font-medium">
          <input
            type="checkbox"
            checked={assignedToMe}
            onChange={(e) => {
              setAssignedToMe(e.target.checked);
              setPage(0);
            }}
          />
          Assigned to me
        </label>
      </div>

      {isLoading ? (
        <div className="space-y-2">
          {Array.from({ length: 4 }).map((_, i) => (
            <div key={i} className="h-20 animate-pulse rounded-xl bg-[var(--bg-subtle)]" />
          ))}
        </div>
      ) : !data || data.length === 0 ? (
        <div className="card-surface p-8 text-center text-sm text-[var(--ink-secondary)]">
          No drafts match your filters.
        </div>
      ) : (
        <div className="space-y-3">
          {data.map((d) => (
            <Link
              key={d.id}
              to={`/drafts/${d.id}`}
              className="card-surface flex flex-wrap items-center justify-between gap-3 p-4 hover:border-[var(--accent)]"
            >
              <div className="min-w-0 flex-1 space-y-1">
                <div className="flex flex-wrap items-center gap-2">
                  <span className="font-mono text-sm font-semibold text-[var(--accent)]">
                    {d.jira_issue_key ?? "UNMATCHED"}
                  </span>
                  <span className="text-sm font-medium">{d.meeting_title}</span>
                  <StatusBadge status={d.status} />
                  <ConfidenceBadge band={d.evidence_item?.confidence_band} />
                </div>
                <p className="truncate text-xs text-[var(--ink-secondary)]">
                  {d.current_revision?.body_text ?? d.evidence_item?.source_text ?? ""}
                </p>
                <div className="text-xs text-[var(--ink-muted)]">
                  Work owner: {d.work_owner_name ?? "Unresolved"} · Jira assignee:{" "}
                  {d.jira_assignee_display_name ?? "—"} · Reviewer: {d.reviewer_name ?? "Unassigned"}
                </div>
              </div>
              <ArrowRight className="h-4 w-4 text-[var(--ink-muted)]" aria-hidden="true" />
            </Link>
          ))}
        </div>
      )}

      {(hasPrev || hasNext) && (
        <div className="flex items-center justify-between gap-3 pt-1 text-xs">
          <span className="text-[var(--ink-muted)]">Page {page + 1}</span>
          <div className="flex items-center gap-2">
            <button
              type="button"
              className="btn-secondary !px-3 !py-1.5 !text-xs"
              disabled={!hasPrev}
              onClick={() => setPage((p) => Math.max(0, p - 1))}
            >
              Previous
            </button>
            <button
              type="button"
              className="btn-secondary !px-3 !py-1.5 !text-xs"
              disabled={!hasNext}
              onClick={() => setPage((p) => p + 1)}
            >
              Next
            </button>
          </div>
        </div>
      )}

      <ConfirmDialog
        open={reminderPreview !== null}
        onOpenChange={(open) => !open && setReminderPreview(null)}
        title="Send Pending-Approval Reminders?"
        description="Reminders are strictly content-minimal (project key, ticket key, age in hours, and login-gated link). Transcripts and draft comments are never sent externally."
        confirmLabel={reminderPreview && reminderPreview.eligible > 0 ? "Send Reminders" : "Close"}
        tone="primary"
        busy={reminderBusy}
        details={
          reminderPreview
            ? [
                { label: "Eligible Drafts", value: String(reminderPreview.eligible) },
                { label: "Skipped (24h Cooldown)", value: String(reminderPreview.skipped_cooldown) },
              ]
            : []
        }
        onConfirm={() => {
          if (reminderPreview && reminderPreview.eligible > 0) {
            void handleConfirmSendReminders();
          } else {
            setReminderPreview(null);
          }
        }}
      />
    </div>
  );
}
