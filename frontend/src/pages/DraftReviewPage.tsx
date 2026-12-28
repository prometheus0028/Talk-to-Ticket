import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  AlertTriangle,
  CheckCircle2,
  ExternalLink,
  History,
  Info,
  PlusCircle,
  RefreshCw,
  Send,
  ShieldCheck,
  XCircle,
} from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { ConfidenceBadge } from "../components/ConfidenceBadge";
import { ConfirmDialog } from "../components/ConfirmDialog";
import { FLAG_DETAILS, KIND_OPTIONS, formatFlagLabel } from "../components/FlagInfo";
import { StatusBadge } from "../components/StatusBadge";
import { TtsPlayer } from "../components/TtsPlayer";
import { useAuth } from "../hooks/useAuth";
import { api, ApiClientError } from "../services/api";

export function DraftReviewPage() {
  const { id = "" } = useParams();
  const navigate = useNavigate();
  const { user } = useAuth();
  const qc = useQueryClient();
  const [editText, setEditText] = useState("");
  const [editNote, setEditNote] = useState("");
  const [pendingNavTo, setPendingNavTo] = useState<string | null>(null);
  const [manualIssue, setManualIssue] = useState("");
  const [resolvedDueDate, setResolvedDueDate] = useState("");
  const [message, setMessage] = useState<{ kind: "ok" | "err"; text: string } | null>(null);
  const [conflictOpen, setConflictOpen] = useState(false);
  const [confirmKind, setConfirmKind] = useState<"approve" | "post" | "withdraw" | "reject" | "create_issue" | null>(
    null
  );
  const [rejectReason, setRejectReason] = useState("");
  const [syncIssueFields, setSyncIssueFields] = useState(false);
  const [newIssueType, setNewIssueType] = useState("Task");
  const [newIssueSummary, setNewIssueSummary] = useState("");
  const [newIssueDescription, setNewIssueDescription] = useState("");
  const [newIssueAssignee, setNewIssueAssignee] = useState("");
  const [newIssueDueDate, setNewIssueDueDate] = useState("");
  const [actionBusy, setActionBusy] = useState(false);
  const [activeReviewSec, setActiveReviewSec] = useState(0);
  const [highlightedField, setHighlightedField] = useState<
    "issue" | "due_date" | "owner" | "kind" | "reviewer" | "comment" | "evidence" | null
  >(null);
  const [inspectedFlags, setInspectedFlags] = useState<string[]>([]);
  const highlightTimerRef = useRef<number | null>(null);

  const draftQuery = useQuery({
    queryKey: ["draft", id],
    queryFn: () => api.getDraft(id),
    enabled: !!id,
  });

  const revsQuery = useQuery({
    queryKey: ["draft-revs", id],
    queryFn: () => api.listDraftRevisions(id),
    enabled: !!id,
  });

  const auditQuery = useQuery({
    queryKey: ["draft-audit", id],
    queryFn: () => api.listDraftAudit(id),
    enabled: !!id,
  });

  const directoryQuery = useQuery({
    queryKey: ["directory"],
    queryFn: api.listDirectory,
  });

  const presenceQuery = useQuery({
    queryKey: ["draft-presence", id],
    queryFn: () => api.getDraftPresence(id),
    enabled: !!id,
  });

  useEffect(() => {
    if (!id) return;
    void api.heartbeatDraftPresence(id).catch(() => undefined);
    const timer = window.setInterval(() => {
      void api.heartbeatDraftPresence(id).catch(() => undefined);
    }, 20_000);
    return () => window.clearInterval(timer);
  }, [id]);

  const projectKey = draftQuery.data?.project_key ?? "";
  const assignableUsersQuery = useQuery({
    queryKey: ["jira-assignable-users", projectKey],
    queryFn: () => api.listAssignableUsers(projectKey),
    enabled: !!projectKey,
  });

  const currentRevId = draftQuery.data?.current_revision?.id;
  const currentRevBody = draftQuery.data?.current_revision?.body_text;
  const currentDue = draftQuery.data?.resolved_due_date ?? "";

  useEffect(() => {
    if (currentRevBody !== undefined) {
      setEditText(currentRevBody);
    }
  }, [currentRevId, currentRevBody]);

  useEffect(() => {
    setResolvedDueDate(currentDue);
  }, [currentDue]);

  // Warn on tab close/reload when the editor has unsaved changes.
  const currentDraftStatus = draftQuery.data?.status;
  const editorLocked = Boolean(
    currentDraftStatus && ["POSTED", "POSTING", "CONTENT_PURGED"].includes(currentDraftStatus)
  );
  const editorDirty = !editorLocked && currentRevBody !== undefined && editText !== currentRevBody;
  useEffect(() => {
    if (!editorDirty) return;
    const onBeforeUnload = (e: BeforeUnloadEvent) => {
      e.preventDefault();
      e.returnValue = "";
    };
    window.addEventListener("beforeunload", onBeforeUnload);
    return () => window.removeEventListener("beforeunload", onBeforeUnload);
  }, [editorDirty]);

  // Track active foreground review time (only while this tab is visible and draft awaits review).
  const draftStatus = draftQuery.data?.status;
  useEffect(() => {
    setActiveReviewSec(0);
    setHighlightedField(null);
    setInspectedFlags([]);
  }, [id]);

  useEffect(() => {
    return () => {
      if (highlightTimerRef.current !== null) {
        window.clearTimeout(highlightTimerRef.current);
      }
    };
  }, []);

  const focusField = (
    section: "issue" | "due_date" | "owner" | "kind" | "reviewer" | "comment" | "evidence",
    elementId: string,
    hint: string
  ) => {
    setHighlightedField(section);
    setMessage({ kind: "ok", text: hint });
    if (highlightTimerRef.current !== null) {
      window.clearTimeout(highlightTimerRef.current);
    }
    highlightTimerRef.current = window.setTimeout(() => {
      setHighlightedField((cur) => (cur === section ? null : cur));
    }, 4500);
    window.requestAnimationFrame(() => {
      const el = document.getElementById(elementId);
      if (!el) return;
      el.scrollIntoView({ behavior: "smooth", block: "center" });
      if ("focus" in el && typeof el.focus === "function") {
        window.setTimeout(() => {
          (el as HTMLElement).focus({ preventScroll: true });
        }, 250);
      }
    });
  };

  useEffect(() => {
    if (draftStatus !== "PENDING_REVIEW") return;
    const timer = window.setInterval(() => {
      if (document.visibilityState === "visible") {
        setActiveReviewSec((s) => Math.min(86400, s + 1));
      }
    }, 1000);
    return () => window.clearInterval(timer);
  }, [id, draftStatus]);

  const invalidate = () => {
    void qc.invalidateQueries({ queryKey: ["draft", id] });
    void qc.invalidateQueries({ queryKey: ["draft-revs", id] });
    void qc.invalidateQueries({ queryKey: ["draft-audit", id] });
    void qc.invalidateQueries({ queryKey: ["dashboard-summary"] });
  };

  const runAction = async (fn: () => Promise<unknown>, okText: string) => {
    setMessage(null);
    setActionBusy(true);
    try {
      await fn();
      setMessage({ kind: "ok", text: okText });
      setConfirmKind(null);
      setRejectReason("");
      invalidate();
    } catch (err) {
      if (err instanceof ApiClientError && err.status === 409 && err.body.code === "STALE_REVISION_CONFLICT") {
        setConflictOpen(true);
      }
      setMessage({
        kind: "err",
        text:
          err instanceof ApiClientError
            ? `${err.body.message}${err.body.next_action ? ` — ${err.body.next_action}` : ""}`
            : "Action failed.",
      });
      setConfirmKind(null);
    } finally {
      setActionBusy(false);
    }
  };

  const editMutation = useMutation({
    mutationFn: () =>
      api.editDraft(id, {
        expected_revision_id: draftQuery.data?.current_revision_id ?? "",
        body_text: editText,
        edit_note: editNote || undefined,
      }),
  });

  const d = draftQuery.data;
  if (draftQuery.isLoading) return <div className="h-64 animate-pulse rounded-xl bg-white border border-[var(--border-subtle)]" />;
  if (!d) return <div className="card-surface p-6 text-sm text-[#C72B32]">Draft not found or unauthorized.</div>;

  const rev = d.current_revision;
  const isLocked = ["POSTED", "POSTING", "CONTENT_PURGED"].includes(d.status);
  const isDirty = !isLocked && rev !== undefined && rev !== null && editText !== rev.body_text;

  // Guard against accidental tab close/reload when edits are unsaved.
  const handleSafeNavigate = (to: string) => {
    if (isDirty) {
      setPendingNavTo(to);
      return;
    }
    navigate(to);
  };

  const INSPECTION_ONLY_FLAGS = new Set([
    "evidence_not_mappable",
    "prompt_injection_detected",
    "transcription_low_confidence",
  ]);

  const handleResolveFlag = (flag: string) => {
    switch (flag) {
      case "deadline_ambiguous":
        focusField(
          "due_date",
          "resolved-due-date-input",
          "Pick an exact calendar date in 'Exact Due Date' and click Apply to clear 'Ambiguous deadline'."
        );
        return;
      case "issue_not_found":
      case "conflicting_issue_keys":
      case "low_match_signal":
        focusField(
          "issue",
          "manual-issue-key-input",
          `Select a candidate Jira ticket, enter a key and click Set, or create a new ticket to clear '${formatFlagLabel(flag)}'.`
        );
        return;
      case "owner_unresolved":
      case "owner_ambiguous":
        focusField(
          "owner",
          "work-owner-select",
          `Select a work owner from the dropdown to clear '${formatFlagLabel(flag)}'.`
        );
        return;
      case "kind_uncertain":
        focusField(
          "kind",
          "statement-kind-select",
          "Verify and select (or confirm) the Statement Type to clear 'Type uncertain'."
        );
        return;
      case "speaker_unconfirmed":
        handleSafeNavigate(`/meetings/${d.meeting_id}#speaker-identity`);
        return;
      case "reviewer_unresolved":
        focusField(
          "reviewer",
          "reviewer-card",
          "Assign an eligible reviewer in the Reviewer section to clear 'Reviewer unassigned'."
        );
        return;
      case "prompt_injection_detected":
        setInspectedFlags((prev) => (prev.includes(flag) ? prev : [...prev, flag]));
        focusField(
          "evidence",
          "source-evidence-card",
          "Inspect the isolated quote in 'Exact Source Evidence'. Once reviewed, click 'Mark reviewed' on the flag."
        );
        return;
      case "evidence_not_mappable":
      case "transcription_low_confidence":
        setInspectedFlags((prev) => (prev.includes(flag) ? prev : [...prev, flag]));
        focusField(
          "comment",
          "draft-comment-textarea",
          `Verify the wording against 'Exact Source Evidence' and edit if needed. Once verified, click 'Mark reviewed' on '${formatFlagLabel(flag)}'.`
        );
        return;
      default:
        setInspectedFlags((prev) => (prev.includes(flag) ? prev : [...prev, flag]));
        focusField(
          "evidence",
          "source-evidence-card",
          `Review '${formatFlagLabel(flag)}' against the source evidence before clearing.`
        );
    }
  };
  const allFlags = Array.from(
    new Set([...(d.blocking_flags ?? []), ...(d.evidence_item?.uncertainty_flags ?? [])])
  );
  const currentKindMeta = KIND_OPTIONS.find((k) => k.value === (d.evidence_item?.kind ?? "next_step"));

  const hasIssue = Boolean(d.jira_issue_key);
  const hasAssignee = Boolean((d.jira_assignee_display_name ?? "").trim());
  const assignableUsers = assignableUsersQuery.data ?? [];
  const currentAssigneeValue = (d.jira_assignee_display_name ?? "").trim();
  const hasCurrentInOptions =
    !currentAssigneeValue ||
    assignableUsers.some((u) => u.display_name.toLowerCase() === currentAssigneeValue.toLowerCase());
  const assigneeSource = assignableUsers[0]?.source;
  const assigneeSourceLabel = assignableUsersQuery.isLoading
    ? "Loading team members..."
    : assigneeSource === "jira"
      ? `Live from Jira project ${d.project_key}`
      : assigneeSource === "mock_jira"
        ? `Sandbox (${d.project_key})`
        : "Workspace directory";
  const hasDueDate = Boolean((d.resolved_due_date ?? "").trim());
  const hasNoBlockingFlags = d.blocking_flags.length === 0;

  const missingRequirements: string[] = [];
  if (!hasIssue) missingRequirements.push("Target Jira issue");
  if (!hasAssignee) missingRequirements.push("Jira assignee");
  if (!hasDueDate) missingRequirements.push("Exact due date (YYYY-MM-DD)");
  if (!hasNoBlockingFlags) missingRequirements.push(`Blocking flags (${d.blocking_flags.join(", ")})`);

  const canApprove = d.status === "PENDING_REVIEW" && missingRequirements.length === 0 && Boolean(rev);
  const canPostLive = d.status === "APPROVED" && hasIssue && hasAssignee && hasDueDate;

  return (
    <div className="space-y-6">
      {/* Header */}
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div className="min-w-0 space-y-1.5">
          <div className="flex flex-wrap items-center gap-2.5">
            <h1 className="text-2xl font-semibold text-[var(--ink-primary)]">Draft Review</h1>
            <StatusBadge status={d.status} />
            {rev && (
              <span className="rounded-md border border-[var(--border-subtle)] bg-white px-2.5 py-0.5 font-mono text-xs text-[var(--ink-secondary)]">
                Rev #{rev.revision_number} · {rev.content_hash.slice(0, 10)}
              </span>
            )}
          </div>
          <p className="text-sm text-[var(--ink-secondary)]">
            Meeting:{" "}
            <Link
              to={`/meetings/${d.meeting_id}`}
              className="font-medium text-[#205A28] underline"
              onClick={(e) => {
                if (isDirty) {
                  e.preventDefault();
                  handleSafeNavigate(`/meetings/${d.meeting_id}`);
                }
              }}
            >
              {d.meeting_title}
            </Link>{" "}
            · Project: <strong>{d.project_key}</strong>
          </p>
          {(presenceQuery.data?.viewers ?? []).filter((v) => v.user_id !== user?.id).length > 0 && (
            <p className="text-xs font-medium text-[#205A28]">
              Also viewing:{" "}
              {(presenceQuery.data?.viewers ?? [])
                .filter((v) => v.user_id !== user?.id)
                .map((v) => v.display_name)
                .join(", ")}
            </p>
          )}
        </div>
        <Link
          to="/review"
          className="btn-secondary !text-xs"
          onClick={(e) => {
            if (isDirty) {
              e.preventDefault();
              handleSafeNavigate("/review");
            }
          }}
        >
          Back to Review Queue
        </Link>
      </div>

      {/* Live Jira webhook stale / deleted warnings */}
      {d.remote_issue_deleted && (
        <div
          role="alert"
          className="rounded-xl border border-[#C72B32] bg-[#C72B32] px-4 py-3 text-sm font-medium text-white"
        >
          Warning: Jira reported that ticket <strong>{d.jira_issue_key}</strong> was deleted remotely. Choose another
          issue or reject this draft before posting.
        </div>
      )}
      {!d.remote_issue_deleted && d.remote_updated_after_draft && (
        <div
          role="status"
          className="rounded-xl border border-[#C72B32] bg-[#C72B32] px-4 py-3 text-sm font-medium text-white"
        >
          Ticket <strong>{d.jira_issue_key}</strong> was updated directly in Jira after this draft was generated
          {d.remote_issue_status ? ` (Status: ${d.remote_issue_status}` : ""}
          {d.remote_issue_assignee ? ` · Assignee: ${d.remote_issue_assignee}` : ""}
          {d.remote_issue_status || d.remote_issue_assignee ? ")" : ""}. Review before approving or syncing fields.
        </div>
      )}

      {/* Feedback alert */}
      {message && (
        <div
          role={message.kind === "err" ? "alert" : "status"}
          className={`rounded-xl border border-[#D1D5DB] bg-transparent px-4 py-3 text-sm font-medium ${
            message.kind === "ok" ? "text-[#205A28]" : "text-[#C72B32]"
          }`}
        >
          {message.text}
        </div>
      )}

      {/* Dry-run notice */}
      {d.status === "DRY_RUN_DONE" && (
        <div className="flex flex-wrap items-center justify-between gap-4 rounded-xl border border-[#D1D5DB] bg-transparent px-5 py-3.5 text-sm text-[#C72B32]">
          <span className="min-w-0">
            <strong>Dry Run Completed — nothing was posted to Jira.</strong> Re-open this draft to send it live to{" "}
            <strong>{d.jira_issue_key}</strong>.
          </span>
          <button
            type="button"
            className="btn-primary !py-2 !text-xs"
            onClick={() =>
              void runAction(
                () => api.reopenDraft(d.id),
                "Draft re-opened as APPROVED. Click 'Post to Jira' to send it live."
              )
            }
          >
            Switch to Live Post
          </button>
        </div>
      )}

      {/* Required Before Posting Checklist Banner */}
      {!isLocked && (
        <section
          aria-label="Required fields before posting"
          className="card-surface p-5"
        >
          <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
            <h2
              className={`text-sm font-semibold ${
                missingRequirements.length === 0 ? "text-[#205A28]" : "text-[#C72B32]"
              }`}
            >
              {missingRequirements.length === 0
                ? "All required fields complete — ready to approve & post"
                : `Required before approving or posting (${missingRequirements.length} missing)`}
            </h2>
          </div>
          <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
            {[
              { label: "Target Jira Issue", ok: hasIssue, value: d.jira_issue_key ?? "Missing" },
              { label: "Jira Assignee", ok: hasAssignee, value: d.jira_assignee_display_name ?? "Required" },
              { label: "Due Date (YYYY-MM-DD)", ok: hasDueDate, value: d.resolved_due_date ?? "Required" },
              {
                label: "Safety Flags",
                ok: hasNoBlockingFlags,
                value: hasNoBlockingFlags ? "All clear" : `${d.blocking_flags.length} blocking`,
              },
            ].map((req) => (
              <div
                key={req.label}
                className={`flex items-center gap-2.5 rounded-lg border border-[#D1D5DB] bg-transparent px-3.5 py-2.5 text-xs ${
                  req.ok ? "text-[#205A28]" : "text-[#C72B32]"
                }`}
              >
                {req.ok ? (
                  <CheckCircle2 className="h-4 w-4 shrink-0" aria-hidden="true" />
                ) : (
                  <XCircle className="h-4 w-4 shrink-0" aria-hidden="true" />
                )}
                <div className="min-w-0">
                  <div className="font-semibold">{req.label}</div>
                  <div className="truncate text-[11px] text-[var(--ink-secondary)]">{req.value}</div>
                </div>
              </div>
            ))}
          </div>
        </section>
      )}

      {/* Spacious, non-overlapping responsive layout */}
      <div className="grid gap-6 lg:grid-cols-2 xl:grid-cols-12">
        {/* LEFT PANE: Issue, Mandatory Assignee/Due Date, Ownership & Flags */}
        <section className="card-surface space-y-5 p-5 xl:col-span-4" aria-label="Issue and required details">
          <div
            id="target-issue-section"
            className={`space-y-3 rounded-lg transition-shadow ${
              highlightedField === "issue" ? "p-2.5 ring-2 ring-[#C72B32] ring-offset-2" : ""
            }`}
          >
            <h2 className="text-xs font-bold uppercase tracking-wider text-[#205A28]">Target Jira Issue</h2>
            <div className="flex flex-wrap items-center gap-2">
              <div className="font-mono text-xl font-bold text-[#205A28]">{d.jira_issue_key ?? "Unmatched"}</div>
              <ConfidenceBadge
                band={d.evidence_item?.confidence_band}
                score={d.evidence_item?.candidates.find((c) => c.issue_key === d.jira_issue_key)?.score}
              />
            </div>

            {d.evidence_item && d.evidence_item.candidates.length > 0 && (
              <div className="space-y-2">
                <div className="text-xs font-medium text-[var(--ink-muted)]">Ranked candidates:</div>
                {d.evidence_item.candidates.map((c) => (
                  <div key={c.id} className="rounded-lg border border-[#D1D5DB] bg-transparent p-3 text-xs">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div className="flex flex-wrap items-center gap-2">
                        <span className="font-mono font-bold text-[#205A28]">{c.issue_key}</span>
                        <span className="rounded border border-[#D1D5DB] px-1.5 py-0.5 font-mono text-[10px] font-semibold text-[var(--ink-secondary)]">
                          score {Number.isInteger(c.score) ? c.score : c.score.toFixed(1)}
                        </span>
                      </div>
                      <button
                        type="button"
                        disabled={isLocked}
                        className="shrink-0 font-semibold text-[#205A28] underline disabled:opacity-40"
                        onClick={() =>
                          d.evidence_item &&
                          void runAction(
                            () => api.selectItemIssue(d.evidence_item!.id, c.issue_key),
                            `Selected ${c.issue_key}.`
                          )
                        }
                      >
                        Select
                      </button>
                    </div>
                    <div className="mt-1 font-medium text-[var(--ink-primary)]">{c.summary}</div>
                    <div className="mt-0.5 text-[11px] text-[var(--ink-muted)]">{c.explanation}</div>
                  </div>
                ))}
              </div>
            )}

            {d.evidence_item && !isLocked && (
              <div className="space-y-2.5 pt-1">
                <div className="flex items-center gap-2">
                  <input
                    id="manual-issue-key-input"
                    className="input-field min-w-0 flex-1 font-mono text-xs uppercase"
                    placeholder="Manual key (e.g. TTT-1)"
                    aria-label="Manual Jira issue key"
                    value={manualIssue}
                    onChange={(e) => setManualIssue(e.target.value)}
                  />
                  <button
                    type="button"
                    className="btn-secondary !px-3 !py-2 !text-xs"
                    disabled={!manualIssue.trim()}
                    onClick={() =>
                      void runAction(async () => {
                        await api.selectItemIssue(d.evidence_item!.id, manualIssue.trim().toUpperCase());
                        setHighlightedField((cur) => (cur === "issue" ? null : cur));
                      }, `Updated issue key to ${manualIssue.trim().toUpperCase()}.`)
                    }
                  >
                    Set
                  </button>
                </div>
                <button
                  type="button"
                  className="btn-secondary w-full justify-center !py-2 !text-xs"
                  onClick={() => {
                    const seed = (rev?.body_text || d.evidence_item?.source_text || "").trim();
                    setNewIssueSummary(seed.slice(0, 140));
                    setNewIssueDescription(seed);
                    setNewIssueAssignee(d.jira_assignee_display_name ?? "");
                    setNewIssueDueDate(d.resolved_due_date ?? "");
                    setConfirmKind("create_issue");
                  }}
                >
                  <PlusCircle className="h-3.5 w-3.5 shrink-0" aria-hidden="true" />
                  Create New Jira Ticket
                </button>
              </div>
            )}
          </div>

          {/* Mandatory Jira Assignee & Due Date */}
          <div className="space-y-4 border-t border-[var(--border-subtle)] pt-4 text-xs">
            <div className="flex flex-col gap-1.5">
              <label htmlFor="jira-assignee-select" className="flex items-center justify-between gap-2 font-semibold text-[var(--ink-primary)]">
                <span>Jira Assignee <span className="text-[#C72B32]">*</span></span>
                {!hasAssignee && <span className="text-[11px] text-[#C72B32]">Required</span>}
              </label>
              <select
                id="jira-assignee-select"
                className="input-field !py-2 !text-xs"
                value={currentAssigneeValue}
                disabled={isLocked || assignableUsersQuery.isLoading}
                onChange={(e) => {
                  const selected = e.target.value;
                  void runAction(
                    () => api.updateDraftDetails(d.id, { jira_assignee_display_name: selected }),
                    selected ? `Jira assignee saved: ${selected}.` : "Jira assignee cleared."
                  );
                }}
              >
                <option value="">— Select Jira assignee —</option>
                {!hasCurrentInOptions && (
                  <option value={currentAssigneeValue}>{currentAssigneeValue} (current)</option>
                )}
                {assignableUsers.map((u) => (
                  <option key={u.account_id} value={u.display_name}>
                    {u.display_name}
                    {u.email ? ` (${u.email})` : ""}
                  </option>
                ))}
              </select>
              <span className="block text-[11px] leading-relaxed text-[var(--ink-muted)]">
                {assignableUsersQuery.isError
                  ? "Could not load Jira team list. Please retry or check your Jira connection."
                  : assigneeSourceLabel}
              </span>
            </div>

            <div
              className={`flex flex-col gap-1.5 rounded-lg transition-shadow ${
                highlightedField === "due_date" ? "p-2.5 ring-2 ring-[#C72B32] ring-offset-2" : ""
              }`}
            >
              <label htmlFor="resolved-due-date-input" className="flex items-center justify-between gap-2 font-semibold text-[var(--ink-primary)]">
                <span>Exact Due Date <span className="text-[#C72B32]">*</span></span>
                {!hasDueDate && <span className="text-[11px] text-[#C72B32]">Required</span>}
              </label>
              <div className="flex items-center gap-2">
                <input
                  id="resolved-due-date-input"
                  type="date"
                  className="input-field min-w-0 flex-1 !py-2 !text-xs"
                  value={resolvedDueDate}
                  disabled={isLocked}
                  onChange={(e) => setResolvedDueDate(e.target.value)}
                />
                <button
                  type="button"
                  className="btn-secondary !px-3 !py-2 !text-xs"
                  disabled={isLocked || !resolvedDueDate}
                  onClick={() =>
                    void runAction(async () => {
                      await api.updateDraftDetails(d.id, { due_date_iso: resolvedDueDate });
                      setHighlightedField((cur) => (cur === "due_date" ? null : cur));
                    }, `Due date set to ${resolvedDueDate} and deadline warning cleared.`)
                  }
                >
                  Apply
                </button>
              </div>
              {highlightedField === "due_date" && (
                <span className="text-[11px] font-medium text-[#C72B32]">
                  Select a date and click Apply.
                </span>
              )}
            </div>

            <div
              className={`flex flex-col gap-1.5 rounded-lg transition-shadow ${
                highlightedField === "kind" ? "p-2.5 ring-2 ring-[#C72B32] ring-offset-2" : ""
              }`}
            >
              <div className="flex items-center justify-between gap-2">
                <label htmlFor="statement-kind-select" className="font-semibold text-[var(--ink-primary)]">
                  Statement Type (Kind)
                </label>
                {!isLocked && allFlags.includes("kind_uncertain") && (
                  <button
                    type="button"
                    className="text-[11px] font-semibold text-[#205A28] underline"
                    onClick={() =>
                      void runAction(async () => {
                        await api.updateDraftDetails(d.id, { kind: d.evidence_item?.kind ?? "next_step" });
                        setHighlightedField((cur) => (cur === "kind" ? null : cur));
                      }, "Statement type confirmed and 'Type uncertain' cleared.")
                    }
                  >
                    Confirm current
                  </button>
                )}
              </div>
              <select
                id="statement-kind-select"
                className="input-field !py-2 !text-xs"
                value={d.evidence_item?.kind ?? "next_step"}
                disabled={isLocked}
                onChange={(e) =>
                  void runAction(async () => {
                    await api.updateDraftDetails(d.id, { kind: e.target.value });
                    setHighlightedField((cur) => (cur === "kind" ? null : cur));
                  }, `Updated type to ${e.target.value.replace(/_/g, " ")} and rebuilt preview.`)
                }
              >
                {KIND_OPTIONS.map((k) => (
                  <option key={k.value} value={k.value}>
                    {k.label}
                  </option>
                ))}
              </select>
              {currentKindMeta && (
                <span className="block text-[11px] leading-relaxed text-[var(--ink-muted)]">
                  {currentKindMeta.help}
                </span>
              )}
            </div>

            <div
              className={`flex flex-col gap-1.5 rounded-lg transition-shadow ${
                highlightedField === "owner" ? "p-2.5 ring-2 ring-[#C72B32] ring-offset-2" : ""
              }`}
            >
              <label htmlFor="work-owner-select" className="font-semibold text-[var(--ink-primary)]">
                Work Owner
              </label>
              <select
                id="work-owner-select"
                className="input-field !py-2 !text-xs"
                value={d.work_owner_user_id ?? ""}
                disabled={isLocked}
                onChange={(e) =>
                  void runAction(
                    async () => {
                      if (e.target.value) {
                        await api.updateDraftDetails(d.id, { work_owner_user_id: e.target.value });
                        setHighlightedField((cur) => (cur === "owner" ? null : cur));
                      } else {
                        await api.updateDraftDetails(d.id, { clear_work_owner: true });
                      }
                    },
                    e.target.value ? "Work owner confirmed." : "Work owner cleared."
                  )
                }
              >
                <option value="">Unresolved</option>
                {(directoryQuery.data ?? []).map((u) => (
                  <option key={u.id} value={u.id}>
                    {u.display_name}
                  </option>
                ))}
              </select>
              <span className="block text-[11px] leading-relaxed text-[var(--ink-muted)]">{d.work_owner_reason}</span>
            </div>

            <div
              id="reviewer-card"
              tabIndex={-1}
              className={`rounded-lg border border-[#D1D5DB] bg-transparent p-3 transition-shadow ${
                highlightedField === "reviewer" ? "ring-2 ring-[#C72B32] ring-offset-2" : ""
              }`}
            >
              <span className="font-semibold text-[var(--ink-primary)]">Reviewer: </span>
              <span className="text-[var(--ink-secondary)]">{d.reviewer_name ?? "Unassigned"}</span>
              <div className="mt-1 text-[11px] text-[var(--ink-muted)]">{d.reviewer_reason}</div>
            </div>
          </div>

          {allFlags.length > 0 && (
            <div className="space-y-2.5 rounded-xl border border-[#D1D5DB] bg-transparent p-3.5 text-xs text-[#C72B32]">
              <div className="flex items-center gap-1.5 font-semibold">
                <AlertTriangle className="h-4 w-4 shrink-0" aria-hidden="true" />
                <span>Ambiguities &amp; Flags ({allFlags.length})</span>
              </div>
              <ul className="space-y-2">
                {allFlags.map((flag) => {
                  const detail = FLAG_DETAILS[flag];
                  return (
                    <li key={flag} className="rounded-lg border border-[#D1D5DB] bg-transparent p-2.5 text-[11px] text-[var(--ink-primary)]">
                      <div className="flex items-start justify-between gap-2">
                        <strong className="text-[#C72B32]">{formatFlagLabel(flag)}</strong>
                        {!isLocked && (
                          <div className="flex shrink-0 items-center gap-2.5">
                            <button
                              type="button"
                              className="font-semibold text-[#205A28] underline"
                              onClick={() => handleResolveFlag(flag)}
                            >
                              Resolve
                            </button>
                            {INSPECTION_ONLY_FLAGS.has(flag) && inspectedFlags.includes(flag) && (
                              <button
                                type="button"
                                className="font-semibold text-[#C72B32] underline"
                                onClick={() =>
                                  void runAction(
                                    () => api.updateDraftDetails(d.id, { clear_flags: [flag] }),
                                    `Marked '${formatFlagLabel(flag)}' as reviewed and cleared.`
                                  )
                                }
                              >
                                Mark reviewed
                              </button>
                            )}
                          </div>
                        )}
                      </div>
                      <p className="mt-1 leading-relaxed text-[var(--ink-secondary)]">
                        {detail?.help ?? "Verify this detail before approving."}
                      </p>
                    </li>
                  );
                })}
              </ul>
            </div>
          )}
        </section>

        {/* CENTER PANE: Proposed Comment, ADF Preview & Approval/Posting */}
        <section className="card-surface space-y-5 p-5 xl:col-span-5" aria-label="Proposed Jira comment editor and approval">
          <div className="space-y-3">
            <h2 className="text-base font-semibold text-[var(--ink-primary)]">Proposed Jira Comment</h2>
            <TtsPlayer text={editText} label="Play draft" />
          </div>

          <textarea
            id="draft-comment-textarea"
            className={`input-field min-h-[140px] resize-y text-sm leading-relaxed transition-shadow ${
              highlightedField === "comment" ? "ring-2 ring-[#C72B32] ring-offset-2" : ""
            }`}
            aria-label="Draft comment text"
            value={editText}
            onChange={(e) => setEditText(e.target.value)}
            disabled={isLocked}
          />

          <div className="flex flex-wrap items-center gap-2.5">
            <input
              className="input-field min-w-[180px] flex-1 !py-2 !text-xs"
              placeholder="Optional edit note for revision history..."
              value={editNote}
              onChange={(e) => setEditNote(e.target.value)}
              disabled={isLocked}
            />
            <button
              type="button"
              className="btn-secondary !py-2 !text-xs"
              disabled={isLocked || !rev}
              onClick={() =>
                void runAction(
                  async () => {
                    await editMutation.mutateAsync();
                    setEditNote("");
                  },
                  "Saved new immutable revision."
                )
              }
            >
              Save New Revision
            </button>
            {isDirty && (
              <span className="rounded-full border border-[#D1D5DB] bg-transparent px-2.5 py-0.5 text-[11px] font-semibold text-[#C72B32]">
                Unsaved changes
              </span>
            )}
          </div>

          <div className="rounded-xl border border-[#D1D5DB] bg-transparent p-4 text-xs">
            <div className="mb-2.5 flex items-center gap-1.5 font-bold uppercase tracking-wide text-[#205A28]">
              <Info className="h-3.5 w-3.5 shrink-0" aria-hidden="true" />
              Jira Comment Preview
            </div>
            <div className="rounded-lg border border-[var(--border-subtle)] bg-white p-3.5 leading-relaxed">
              <p className="break-words text-sm text-[var(--ink-primary)]">
                <strong className="text-[#205A28]">
                  [{(d.evidence_item?.kind ?? "UPDATE").replace(/_/g, " ").toUpperCase()}]
                </strong>{" "}
                {rev?.body_text}
              </p>
              <p className="mt-2.5 break-all border-t border-[var(--border-subtle)] pt-2 text-[11px] italic text-[var(--ink-muted)]">
                Posted via Talk to Ticket · ref:{d.id}:r{rev?.revision_number ?? 1}
              </p>
            </div>
          </div>

          {!isLocked && missingRequirements.length > 0 && (
            <p className="rounded-lg border border-[#D1D5DB] bg-transparent px-3.5 py-2.5 text-xs font-medium text-[#C72B32]">
              Cannot approve or post yet — missing: {missingRequirements.join(", ")}.
            </p>
          )}

          <div className="flex flex-wrap items-center gap-2.5 border-t border-[var(--border-subtle)] pt-4">
            <button
              type="button"
              className="btn-primary"
              disabled={!canApprove}
              title={canApprove ? "Approve exact current revision" : `Missing: ${missingRequirements.join(", ")}`}
              onClick={() => setConfirmKind("approve")}
            >
              <ShieldCheck className="h-4 w-4 shrink-0" aria-hidden="true" />
              Approve Exact Revision
            </button>
            {d.status === "PENDING_REVIEW" && (
              <span
                className="rounded-full border border-[#D1D5DB] bg-transparent px-2.5 py-1 font-mono text-[11px] text-[var(--ink-secondary)]"
                title="Foreground time spent reviewing this draft before approving"
              >
                Active review: {Math.floor(activeReviewSec / 60)}:{String(activeReviewSec % 60).padStart(2, "0")}
              </span>
            )}

            {d.status === "APPROVED" && (
              <>
                <button
                  type="button"
                  className="btn-primary"
                  disabled={!canPostLive}
                  title={canPostLive ? "Post approved revision to Jira" : `Missing: ${missingRequirements.join(", ")}`}
                  onClick={() => setConfirmKind("post")}
                >
                  <Send className="h-4 w-4 shrink-0" aria-hidden="true" />
                  Post to Jira
                </button>
                <button
                  type="button"
                  className="btn-secondary"
                  disabled={!canPostLive}
                  title="Test locally without writing to Jira"
                  onClick={() =>
                    void runAction(
                      () => api.postDraft(d.id, true),
                      "Dry-run completed (simulated only — nothing was posted to Jira)."
                    )
                  }
                >
                  Dry Run (No Post)
                </button>
                <button
                  type="button"
                  className="btn-secondary"
                  onClick={() => setConfirmKind("withdraw")}
                >
                  Withdraw
                </button>
              </>
            )}

            {d.status === "POST_UNCERTAIN" && (
              <button
                type="button"
                className="btn-secondary"
                onClick={() =>
                  void runAction(
                    () => api.reconcileDraft(d.id),
                    "Reconciliation check completed against Jira comments."
                  )
                }
              >
                <RefreshCw className="h-4 w-4 shrink-0" aria-hidden="true" />
                Reconcile with Jira
              </button>
            )}

            {["PENDING_REVIEW", "NEEDS_ISSUE"].includes(d.status) && (
              <button
                type="button"
                className="btn-danger"
                onClick={() => setConfirmKind("reject")}
              >
                <XCircle className="h-4 w-4 shrink-0" aria-hidden="true" />
                Reject
              </button>
            )}
          </div>

          {d.status === "POSTED" && d.posted_comment_id && (
            <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-[#D1D5DB] bg-transparent p-3.5 text-xs text-[#205A28]">
              <span className="flex items-center gap-2 font-medium">
                <CheckCircle2 className="h-4 w-4 shrink-0" aria-hidden="true" />
                Verified Jira comment ID: <code className="font-bold">{d.posted_comment_id}</code>
              </span>
              {d.posted_comment_url && /^https?:\/\//i.test(d.posted_comment_url) && (
                <a
                  href={d.posted_comment_url}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="inline-flex shrink-0 items-center gap-1 font-semibold underline"
                >
                  Open in Jira
                  <ExternalLink className="h-3.5 w-3.5" aria-hidden="true" />
                </a>
              )}
            </div>
          )}
        </section>

        {/* RIGHT PANE: Evidence Provenance, Revisions & Audit */}
        <section className="card-surface space-y-5 p-5 lg:col-span-2 xl:col-span-3" aria-label="Evidence provenance and revision history">
          <div className="space-y-2.5">
            <h2 className="text-xs font-bold uppercase tracking-wider text-[#205A28]">
              Exact Source Evidence
            </h2>
            {!d.evidence_item ? (
              <p className="text-xs text-[var(--ink-muted)]">No source evidence item attached.</p>
            ) : (
              <div
                id="source-evidence-card"
                tabIndex={-1}
                className={`space-y-2.5 rounded-xl border border-[#D1D5DB] bg-transparent p-3.5 text-xs transition-shadow ${
                  highlightedField === "evidence" || highlightedField === "comment"
                    ? "ring-2 ring-[#C72B32] ring-offset-2"
                    : ""
                }`}
              >
                <div className="flex flex-wrap items-center gap-2 font-semibold text-[#205A28]">
                  <span>{d.evidence_item.speaker_label ?? "Document"}</span>
                  {Boolean(d.evidence_item.source_ref.start_time_label) && (
                    <span className="font-normal text-[var(--ink-muted)]">
                      @{String(d.evidence_item.source_ref.start_time_label)}
                    </span>
                  )}
                  {Boolean(d.evidence_item.source_ref.page_number) && (
                    <span className="font-normal text-[var(--ink-muted)]">
                      p.{String(d.evidence_item.source_ref.page_number)}
                    </span>
                  )}
                  {Boolean(d.evidence_item.source_ref.table_ref) && (
                    <span className="font-normal text-[var(--ink-muted)]">
                      {String(d.evidence_item.source_ref.table_ref)}
                    </span>
                  )}
                </div>
                <blockquote className="break-words border-l-2 border-[#205A28] pl-3 italic leading-relaxed text-[var(--ink-primary)]">
                  “{d.evidence_item.source_text}”
                </blockquote>
                <div className="text-[11px] leading-relaxed text-[var(--ink-secondary)]">
                  <strong>AI Rationale:</strong> {d.evidence_item.model_reasoning_summary}
                </div>
              </div>
            )}
          </div>

          <div className="space-y-2.5 border-t border-[var(--border-subtle)] pt-4">
            <h3 className="flex items-center gap-1.5 text-xs font-bold uppercase tracking-wider text-[var(--ink-muted)]">
              <History className="h-3.5 w-3.5 shrink-0" aria-hidden="true" />
              Immutable Revisions ({revsQuery.data?.length ?? 0})
            </h3>
            <ul className="max-h-52 space-y-2 overflow-y-auto pr-1 text-xs">
              {(revsQuery.data ?? []).map((r) => (
                <li key={r.id} className="rounded-lg border border-[#D1D5DB] bg-transparent p-2.5">
                  <div className="flex items-center justify-between gap-2 font-mono text-[11px]">
                    <strong className="text-[#205A28]">r{r.revision_number}</strong>
                    <span className="text-[var(--ink-muted)]">{r.content_hash.slice(0, 10)}</span>
                  </div>
                  <div className="mt-1 break-words text-[var(--ink-secondary)]">{r.edit_note}</div>
                </li>
              ))}
            </ul>
          </div>

          <div className="space-y-2 border-t border-[var(--border-subtle)] pt-4">
            <h3 className="text-xs font-bold uppercase tracking-wider text-[var(--ink-muted)]">Draft Audit Trail</h3>
            {(auditQuery.data ?? []).length === 0 ? (
              <p className="text-[11px] text-[var(--ink-muted)]">No audit events recorded yet.</p>
            ) : (
              <ul className="max-h-44 space-y-1.5 overflow-y-auto pr-1 text-[11px] text-[var(--ink-secondary)]">
                {(auditQuery.data ?? []).map((ev) => (
                  <li key={ev.id} className="flex items-center justify-between gap-2">
                    <span className="truncate font-mono font-medium text-[var(--ink-primary)]">{ev.action}</span>
                    <span
                      className={`shrink-0 font-semibold ${
                        ev.outcome === "success" ? "text-[#205A28]" : "text-[#C72B32]"
                      }`}
                    >
                      {ev.outcome}
                    </span>
                  </li>
                ))}
              </ul>
            )}
          </div>
        </section>
      </div>

      {/* Confirmation Modals */}
      <ConfirmDialog
        open={pendingNavTo !== null}
        onOpenChange={(open) => !open && setPendingNavTo(null)}
        title="Discard Unsaved Changes?"
        description="You have unsaved edits in the draft comment editor. Leaving now will discard them."
        confirmLabel="Discard & Leave"
        cancelLabel="Stay & Edit"
        tone="danger"
        onConfirm={() => {
          const target = pendingNavTo;
          setPendingNavTo(null);
          if (target) {
            navigate(target);
          }
        }}
      />

      <ConfirmDialog
        open={confirmKind === "approve"}
        onOpenChange={(open) => !open && setConfirmKind(null)}
        title="Approve Exact Revision"
        description="This approval binds to the exact revision below. Editing later automatically withdraws approval."
        confirmLabel="Confirm Approval"
        tone="primary"
        busy={actionBusy}
        details={[
          { label: "Jira Issue", value: d.jira_issue_key ?? "—" },
          { label: "Revision", value: rev ? `#${rev.revision_number} (${rev.content_hash.slice(0, 12)})` : "—" },
          { label: "Jira Assignee", value: d.jira_assignee_display_name ?? "—" },
          { label: "Due Date", value: d.resolved_due_date ?? "—" },
          { label: "Active Review Time", value: `${activeReviewSec}s` },
        ]}
        onConfirm={() => {
          if (!rev) return;
          void runAction(
            () => api.approveDraft(d.id, rev.id, rev.content_hash, activeReviewSec),
            `Approved immutable revision #${rev.revision_number} (${activeReviewSec}s active review).`
          );
        }}
      />

      <ConfirmDialog
        open={confirmKind === "post"}
        onOpenChange={(open) => !open && setConfirmKind(null)}
        title="Post Approved Comment to Jira?"
        description="This will write the exact approved ADF comment directly onto the live Jira ticket below. Duplicate comments are blocked automatically."
        confirmLabel="Post to Jira Now"
        tone="primary"
        busy={actionBusy}
        details={[
          { label: "Target Ticket", value: d.jira_issue_key ?? "—" },
          { label: "Revision", value: rev ? `#${rev.revision_number}` : "—" },
          { label: "Jira Assignee", value: d.jira_assignee_display_name ?? "—" },
          { label: "Due Date", value: d.resolved_due_date ?? "—" },
        ]}
        onConfirm={() => {
          setMessage(null);
          setActionBusy(true);
          void api
            .postDraft(d.id, false, undefined, syncIssueFields)
            .then((attempt) => {
              const syncedNote =
                attempt.fields_synced && attempt.fields_synced.length > 0
                  ? ` Also synced Jira ticket fields: ${attempt.fields_synced.join(", ")}.`
                  : "";
              const warnNote = attempt.field_sync_warning ? ` (${attempt.field_sync_warning})` : "";
              setMessage({
                kind: attempt.field_sync_warning ? "err" : "ok",
                text: `Posted approved revision to ${attempt.jira_issue_key}.${syncedNote}${warnNote}`,
              });
              setConfirmKind(null);
              invalidate();
            })
            .catch((err: unknown) => {
              setMessage({
                kind: "err",
                text:
                  err instanceof ApiClientError
                    ? `${err.body.message}${err.body.next_action ? ` — ${err.body.next_action}` : ""}`
                    : "Post failed.",
              });
              setConfirmKind(null);
            })
            .finally(() => setActionBusy(false));
        }}
      >
        <div className="flex items-start gap-2.5 rounded-lg border border-[#D1D5DB] bg-transparent p-3 text-xs">
          <input
            id="sync-issue-fields-checkbox"
            type="checkbox"
            className="mt-0.5 h-4 w-4 accent-[#205A28]"
            checked={syncIssueFields}
            onChange={(e) => setSyncIssueFields(e.target.checked)}
          />
          <label htmlFor="sync-issue-fields-checkbox" className="cursor-pointer leading-relaxed text-[var(--ink-primary)]">
            <strong>Also sync Jira Assignee &amp; Due Date fields on the ticket itself</strong>
            <span className="mt-0.5 block text-[11px] text-[var(--ink-muted)]">
              Optional. Updates the ticket&apos;s Assignee to <strong>{d.jira_assignee_display_name ?? "—"}</strong> and
              Due date to <strong>{d.resolved_due_date ?? "—"}</strong> in Jira after posting the comment.
            </span>
          </label>
        </div>
      </ConfirmDialog>

      <ConfirmDialog
        open={confirmKind === "create_issue"}
        onOpenChange={(open) => !open && setConfirmKind(null)}
        title="Create New Jira Ticket?"
        description={`Creates a brand-new ticket in project ${d.project_key} and links this draft to the new issue key. Nothing is created until you confirm below.`}
        confirmLabel="Create Ticket in Jira"
        tone="primary"
        busy={actionBusy}
        details={[{ label: "Project", value: d.project_key }]}
        onConfirm={() => {
          if (!newIssueSummary.trim()) {
            setMessage({ kind: "err", text: "Please enter a ticket summary." });
            return;
          }
          setMessage(null);
          setActionBusy(true);
          void api
            .createIssueForDraft(d.id, {
              project_key: d.project_key,
              summary: newIssueSummary.trim(),
              description: newIssueDescription.trim(),
              issue_type: newIssueType,
              assignee_display_name: newIssueAssignee || undefined,
              due_date_iso: newIssueDueDate || undefined,
            })
            .then((res) => {
              setMessage({
                kind: "ok",
                text: `Created ${res.is_mock ? "mock " : ""}Jira ticket ${res.issue_key} and linked it to this draft.`,
              });
              setConfirmKind(null);
              invalidate();
            })
            .catch((err: unknown) => {
              setMessage({
                kind: "err",
                text:
                  err instanceof ApiClientError
                    ? `${err.body.message}${err.body.next_action ? ` — ${err.body.next_action}` : ""}`
                    : "Failed to create Jira ticket.",
              });
            })
            .finally(() => setActionBusy(false));
        }}
      >
        <div className="space-y-3 text-xs">
          <label className="flex flex-col gap-1.5">
            <span className="font-semibold text-[var(--ink-primary)]">Issue Type</span>
            <select
              className="input-field !py-2 !text-xs"
              value={newIssueType}
              onChange={(e) => setNewIssueType(e.target.value)}
            >
              <option value="Task">Task</option>
              <option value="Bug">Bug</option>
              <option value="Story">Story</option>
            </select>
          </label>
          <label className="flex flex-col gap-1.5">
            <span className="font-semibold text-[var(--ink-primary)]">
              Summary <span className="text-[#C72B32]">*</span>
            </span>
            <input
              className="input-field !py-2 !text-xs"
              maxLength={255}
              placeholder="Short actionable ticket title..."
              value={newIssueSummary}
              onChange={(e) => setNewIssueSummary(e.target.value)}
            />
          </label>
          <label className="flex flex-col gap-1.5">
            <span className="font-semibold text-[var(--ink-primary)]">Description</span>
            <textarea
              className="input-field min-h-[72px] !text-xs"
              placeholder="Context for the new Jira ticket..."
              value={newIssueDescription}
              onChange={(e) => setNewIssueDescription(e.target.value)}
            />
          </label>
          <div className="grid gap-3 sm:grid-cols-2">
            <label className="flex flex-col gap-1.5">
              <span className="font-semibold text-[var(--ink-primary)]">Assignee (optional)</span>
              <select
                className="input-field !py-2 !text-xs"
                value={newIssueAssignee}
                onChange={(e) => setNewIssueAssignee(e.target.value)}
              >
                <option value="">— Unassigned —</option>
                {assignableUsers.map((u) => (
                  <option key={u.account_id} value={u.display_name}>
                    {u.display_name}
                  </option>
                ))}
              </select>
            </label>
            <label className="flex flex-col gap-1.5">
              <span className="font-semibold text-[var(--ink-primary)]">Due Date (optional)</span>
              <input
                type="date"
                className="input-field !py-2 !text-xs"
                value={newIssueDueDate}
                onChange={(e) => setNewIssueDueDate(e.target.value)}
              />
            </label>
          </div>
        </div>
      </ConfirmDialog>

      <ConfirmDialog
        open={confirmKind === "withdraw"}
        onOpenChange={(open) => !open && setConfirmKind(null)}
        title="Withdraw Approval?"
        description="Withdrawing approval prevents this draft from being posted to Jira until it is reviewed and approved again."
        confirmLabel="Withdraw Approval"
        tone="danger"
        busy={actionBusy}
        details={[
          { label: "Jira Issue", value: d.jira_issue_key ?? "—" },
          { label: "Revision", value: rev ? `#${rev.revision_number}` : "—" },
        ]}
        onConfirm={() => void runAction(() => api.withdrawApproval(d.id), "Approval withdrawn.")}
      />

      <ConfirmDialog
        open={confirmKind === "reject"}
        onOpenChange={(open) => !open && setConfirmKind(null)}
        title="Reject This Draft?"
        description="Rejected drafts are permanently blocked from posting to Jira and recorded in the append-only audit trail."
        confirmLabel="Reject Draft"
        tone="danger"
        busy={actionBusy}
        details={[{ label: "Jira Issue", value: d.jira_issue_key ?? "Unmatched" }]}
        onConfirm={() =>
          void runAction(
            () => api.rejectDraft(d.id, rejectReason.trim() || "Rejected during review"),
            "Draft rejected."
          )
        }
      >
        <label className="flex flex-col gap-1.5 text-xs">
          <span className="font-semibold text-[var(--ink-primary)]">Reason (optional)</span>
          <textarea
            className="input-field min-h-[80px] text-xs"
            placeholder="Explain why this update should not be posted..."
            value={rejectReason}
            onChange={(e) => setRejectReason(e.target.value)}
          />
        </label>
      </ConfirmDialog>

      <ConfirmDialog
        open={conflictOpen}
        onOpenChange={setConflictOpen}
        title="Draft Updated by Another Teammate"
        description="A newer revision was saved while you were editing. Reload the latest revision so you don't overwrite your teammate's change."
        confirmLabel="Load Latest Revision"
        tone="primary"
        onConfirm={() => {
          setConflictOpen(false);
          invalidate();
        }}
      />
    </div>
  );
}
