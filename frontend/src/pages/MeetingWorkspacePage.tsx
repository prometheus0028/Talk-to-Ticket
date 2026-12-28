import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { AlertTriangle, CheckCircle2, Play, Trash2, Users } from "lucide-react";
import { useEffect, useState } from "react";
import { Link, useLocation, useParams } from "react-router-dom";
import { ConfidenceBadge } from "../components/ConfidenceBadge";
import { ConfirmDialog } from "../components/ConfirmDialog";
import { formatFlagLabel } from "../components/FlagInfo";
import { StatusBadge } from "../components/StatusBadge";
import { TtsPlayer } from "../components/TtsPlayer";
import { useAuth } from "../hooks/useAuth";
import { api, ApiClientError } from "../services/api";

const STEPS = ["Source", "Parse / Transcribe", "Extract", "Match Jira", "Resolve Owner", "Review"];

export function MeetingWorkspacePage() {
  const { id = "" } = useParams();
  const location = useLocation();
  const { user } = useAuth();
  const qc = useQueryClient();
  const [error, setError] = useState<string | null>(null);
  const [speakersDirty, setSpeakersDirty] = useState(false);
  const [purgeOpen, setPurgeOpen] = useState(false);
  const [highlightSpeakers, setHighlightSpeakers] = useState(false);

  useEffect(() => {
    if (location.hash !== "#speaker-identity") return;
    setHighlightSpeakers(true);
    const scrollTimer = window.setTimeout(() => {
      document.getElementById("speaker-identity")?.scrollIntoView({ behavior: "smooth", block: "center" });
    }, 150);
    const clearTimer = window.setTimeout(() => setHighlightSpeakers(false), 4000);
    return () => {
      window.clearTimeout(scrollTimer);
      window.clearTimeout(clearTimer);
    };
  }, [location.hash, id]);

  const ACTIVE_RUN_STATES = new Set([
    "QUEUED",
    "PARSING",
    "TRANSCRIBING",
    "EXTRACTING",
    "MATCHING",
    "RESOLVING",
    "DRAFTING",
  ]);

  const meetingQuery = useQuery({
    queryKey: ["meeting", id],
    queryFn: () => api.getMeeting(id),
    enabled: !!id,
    refetchInterval: (query) => {
      const state = query.state.data?.latest_run_state;
      return state && ACTIVE_RUN_STATES.has(state) ? 2000 : false;
    },
  });

  const isRunActive = Boolean(
    meetingQuery.data?.latest_run_state && ACTIVE_RUN_STATES.has(meetingQuery.data.latest_run_state)
  );

  const itemsQuery = useQuery({
    queryKey: ["meeting-items", id],
    queryFn: () => api.listMeetingItems(id),
    enabled: !!id,
    refetchInterval: isRunActive ? 2000 : false,
  });

  const draftsQuery = useQuery({
    queryKey: ["meeting-drafts", id],
    queryFn: () => api.listDrafts({ meeting_id: id }),
    enabled: !!id,
    refetchInterval: isRunActive ? 2000 : false,
  });

  const directoryQuery = useQuery({
    queryKey: ["directory"],
    queryFn: api.listDirectory,
  });

  const processMutation = useMutation({
    mutationFn: () => api.processMeeting(id),
    onSuccess: (run) => {
      setSpeakersDirty(false);
      if (run.state === "FAILED" || run.state === "NEEDS_INPUT") {
        setError(
          `Extraction ${run.state.toLowerCase()} (${run.error_code ?? "ERROR"}): ${
            run.error_message ?? "Check backend LLM configuration and try again."
          }`
        );
      } else {
        setError(null);
      }
      void qc.invalidateQueries({ queryKey: ["meeting", id] });
      void qc.invalidateQueries({ queryKey: ["meeting-items", id] });
      void qc.invalidateQueries({ queryKey: ["meeting-drafts", id] });
      void qc.invalidateQueries({ queryKey: ["dashboard-summary"] });
    },
    onError: (err) => {
      setError(
        err instanceof ApiClientError
          ? `${err.body.message}${err.body.next_action ? ` — ${err.body.next_action}` : ""}`
          : "Extraction failed."
      );
    },
  });

  const purgeMutation = useMutation({
    mutationFn: () => api.purgeMeeting(id),
    onSuccess: () => {
      setPurgeOpen(false);
      setError(null);
      void qc.invalidateQueries({ queryKey: ["meeting", id] });
      void qc.invalidateQueries({ queryKey: ["meeting-drafts", id] });
      void qc.invalidateQueries({ queryKey: ["meeting-items", id] });
      void qc.invalidateQueries({ queryKey: ["meetings"] });
      void qc.invalidateQueries({ queryKey: ["dashboard-summary"] });
    },
    onError: (err) => {
      setPurgeOpen(false);
      setError(
        err instanceof ApiClientError
          ? `${err.body.message}${err.body.next_action ? ` — ${err.body.next_action}` : ""}`
          : "Could not purge meeting content. Please refresh and try again."
      );
    },
  });

  const speakerLabels = Array.from(
    new Set(
      (meetingQuery.data?.transcript?.turns ?? [])
        .map((t) => t.speaker_label)
        .filter((lbl): lbl is string => Boolean(lbl))
    )
  );

  const handleConfirmSpeaker = async (label: string, userId: string) => {
    await api.updateSpeakers(id, [{ speaker_label: label, resolved_user_id: userId || null, confirmed: true }]);
    setSpeakersDirty(true);
    void qc.invalidateQueries({ queryKey: ["meeting", id] });
    void qc.invalidateQueries({ queryKey: ["meeting-drafts", id] });
    void qc.invalidateQueries({ queryKey: ["meeting-items", id] });
    void qc.invalidateQueries({ queryKey: ["draft"] });
  };

  if (meetingQuery.isLoading) {
    return <div className="h-48 animate-pulse rounded-xl bg-[var(--bg-subtle)]" />;
  }
  const m = meetingQuery.data;
  if (!m) {
    return <div className="card-surface p-6 text-sm text-[var(--danger)]">Meeting not found or access denied.</div>;
  }

  const activeStep = m.latest_run_state === "COMPLETED" ? 5 : m.has_transcript ? 2 : 0;

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div>
          <div className="flex flex-wrap items-center gap-2">
            <h1 className="text-2xl font-semibold">{m.title}</h1>
            {m.is_demo && (
              <span className="rounded bg-[var(--amber-bg)] px-2 py-0.5 text-xs font-semibold text-[var(--amber)]">
                DEMO
              </span>
            )}
          </div>
          <p className="mt-1 text-sm text-[var(--ink-secondary)]">
            Project: <strong>{m.project_key}</strong> · Source: {m.source_type.replace(/_/g, " ")}
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <button
            type="button"
            className="btn-primary"
            disabled={
              !m.has_transcript ||
              processMutation.isPending ||
              !!m.purged_at ||
              (m.latest_run_state === "COMPLETED" && !speakersDirty)
            }
            title={
              m.latest_run_state === "COMPLETED" && !speakersDirty
                ? "Extraction already completed for this transcript. Edit transcript or speaker mapping to re-run."
                : "Run extraction and match Jira issues"
            }
            onClick={() => processMutation.mutate()}
          >
            {m.latest_run_state === "COMPLETED" && !speakersDirty ? (
              <>
                <CheckCircle2 className="h-4 w-4" aria-hidden="true" />
                Already Extracted
              </>
            ) : (
              <>
                <Play className="h-4 w-4" aria-hidden="true" />
                {processMutation.isPending ? "Running Pipeline..." : "Run Extraction & Match"}
              </>
            )}
          </button>
          {(user?.role === "team_lead" || user?.role === "project_admin") && (
            <button
              type="button"
              className="btn-danger"
              disabled={purgeMutation.isPending || !!m.purged_at}
              onClick={() => setPurgeOpen(true)}
            >
              <Trash2 className="h-4 w-4" aria-hidden="true" />
              Purge Content
            </button>
          )}
        </div>
      </div>

      {/* 6-step Progress Stepper */}
      <ol className="card-surface flex flex-wrap items-center gap-2 p-4" aria-label="Processing pipeline steps">
        {STEPS.map((step, idx) => {
          const done = idx < activeStep || m.latest_run_state === "COMPLETED";
          const current = idx === activeStep && m.latest_run_state !== "COMPLETED";
          return (
            <li
              key={step}
              className={`flex items-center gap-1.5 rounded-full px-3.5 py-1.5 text-xs font-semibold ${
                done
                  ? "bg-[#205A28] text-white"
                  : current
                  ? "border border-[#D1D5DB] bg-transparent text-[#205A28]"
                  : "border border-[#D1D5DB] bg-transparent text-[var(--ink-muted)]"
              }`}
            >
              {done && <CheckCircle2 className="h-3.5 w-3.5" aria-hidden="true" />}
              <span>
                {idx + 1}. {step}
              </span>
            </li>
          );
        })}
      </ol>

      {isRunActive && (
        <div role="status" className="rounded-lg border border-[#D1D5DB] bg-transparent p-3 text-xs font-medium text-[#205A28]">
          Processing meeting ({m.latest_run_state?.replace(/_/g, " ")})…
        </div>
      )}

      {error && (
        <div role="alert" className="rounded-lg border border-[var(--danger-border)] bg-[var(--danger-bg)] p-3 text-sm text-[var(--danger)]">
          {error}
        </div>
      )}

      {m.duplicate_meeting_ids.length > 0 && (
        <div className="flex items-center gap-2 rounded-lg border border-[#C72B32] bg-[#C72B32] p-3 text-xs font-medium text-white">
          <AlertTriangle className="h-4 w-4 shrink-0" aria-hidden="true" />
          Possible duplicate meeting content detected ({m.duplicate_meeting_ids.length} similar meeting(s) in {m.project_key}).
        </div>
      )}

      {m.transcript?.warnings && m.transcript.warnings.length > 0 && (
        <div className="rounded-lg border border-[#C72B32] bg-[#C72B32] p-3 text-xs font-medium text-white">
          <strong>Parser warnings:</strong> {m.transcript.warnings.join(", ")}
        </div>
      )}

      <div className="grid gap-6 lg:grid-cols-2">
        <section className="card-surface space-y-3 p-5">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h2 className="text-base font-semibold">Normalized Source Preview</h2>
            {m.transcript && !m.purged_at && (
              <TtsPlayer text={m.transcript.normalized_text.slice(0, 1000)} label="Play preview" />
            )}
          </div>
          {!m.transcript ? (
            <p className="text-sm text-[var(--ink-secondary)]">No parsed transcript available yet.</p>
          ) : (
            <div className="max-h-96 space-y-2 overflow-y-auto pr-1 text-xs">
              {m.transcript.turns.map((t) => (
                <div key={t.id} className="rounded-lg border border-[#D1D5DB] bg-transparent p-2.5">
                  <div className="mb-1 flex flex-wrap items-center gap-2 font-semibold text-[var(--ink-primary)]">
                    <span>{t.speaker_label ?? "Document excerpt"}</span>
                    {t.start_time_label && <span className="font-normal text-[var(--ink-muted)]">@{t.start_time_label}</span>}
                    {t.page_number && <span className="font-normal text-[var(--ink-muted)]">p.{t.page_number}</span>}
                    {t.table_ref && <span className="font-normal text-[var(--ink-muted)]">{t.table_ref}</span>}
                  </div>
                  <p className="text-[var(--ink-secondary)]">{t.text}</p>
                </div>
              ))}
            </div>
          )}
        </section>

        <div className="space-y-6">
          {speakerLabels.length > 0 && (
            <section
              id="speaker-identity"
              className={`card-surface space-y-3 p-5 transition-shadow ${
                highlightSpeakers ? "ring-2 ring-[#C72B32] ring-offset-2" : ""
              }`}
            >
              <h2 className="flex items-center gap-2 text-base font-semibold">
                <Users className="h-4 w-4 text-[var(--accent)]" aria-hidden="true" />
                Speaker Identity Confirmation
              </h2>
              <div className="space-y-2">
                {speakerLabels.map((lbl) => {
                  const mapped = m.speaker_maps.find((sm) => sm.speaker_label === lbl);
                  const isSuggested = Boolean(mapped?.resolved_user_id && !mapped?.confirmed);
                  return (
                    <div key={lbl} className="space-y-1 text-xs">
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <span className="font-medium">{lbl}</span>
                        <div className="flex flex-wrap items-center gap-1.5">
                          <select
                            className="input-field !w-52 max-w-full !py-1.5 !text-xs"
                            aria-label={`Map speaker ${lbl}`}
                            value={mapped?.resolved_user_id ?? ""}
                            onChange={(e) => void handleConfirmSpeaker(lbl, e.target.value)}
                          >
                            <option value="">Unresolved</option>
                            {(directoryQuery.data ?? []).map((u) => (
                              <option key={u.id} value={u.id}>
                                {u.display_name}
                              </option>
                            ))}
                          </select>
                          {isSuggested && mapped?.resolved_user_id && (
                            <button
                              type="button"
                              className="btn-secondary !px-2 !py-1 !text-[11px]"
                              onClick={() => void handleConfirmSpeaker(lbl, mapped.resolved_user_id!)}
                            >
                              Confirm
                            </button>
                          )}
                        </div>
                      </div>
                      {isSuggested && (
                        <p className="text-[11px] text-[#205A28]">
                          Suggested from transcript — confirm to apply.
                        </p>
                      )}
                    </div>
                  );
                })}
              </div>
            </section>
          )}

          <section className="card-surface space-y-3 p-5">
            <h2 className="text-base font-semibold">Generated Drafts ({draftsQuery.data?.length ?? 0})</h2>
            {(draftsQuery.data ?? []).length === 0 ? (
              <p className="text-sm text-[var(--ink-secondary)]">
                No drafts generated yet.
              </p>
            ) : (
              <div className="space-y-2">
                {(draftsQuery.data ?? []).map((d) => (
                  <Link
                    key={d.id}
                    to={`/drafts/${d.id}`}
                    className="flex items-center justify-between gap-2 rounded-lg border border-[var(--border-subtle)] p-3 hover:border-[var(--accent)]"
                  >
                    <div className="min-w-0">
                      <div className="truncate text-sm font-medium">
                        {d.jira_issue_key ?? "Unmatched issue"} — {d.evidence_item?.kind.replace(/_/g, " ") ?? "update"}
                      </div>
                      <div className="truncate text-xs text-[var(--ink-muted)]">
                        Owner: {d.work_owner_name ?? "Unresolved"} · Reviewer: {d.reviewer_name ?? "Unassigned"}
                      </div>
                    </div>
                    <div className="flex shrink-0 flex-wrap items-center gap-1.5">
                      <ConfidenceBadge band={d.evidence_item?.confidence_band} />
                      <StatusBadge status={d.status} />
                    </div>
                  </Link>
                ))}
              </div>
            )}
          </section>

          {(itemsQuery.data ?? []).length > 0 && (
            <section className="card-surface space-y-2 p-5 text-xs">
              <h2 className="text-sm font-semibold">Extracted Evidence Items ({itemsQuery.data?.length})</h2>
              <ul className="space-y-2">
                {(itemsQuery.data ?? []).map((it) => {
                  const linkedDraft = (draftsQuery.data ?? []).find((d) => d.item_id === it.id);
                  return (
                    <li key={it.id} className="rounded border border-[#D1D5DB] bg-transparent p-2.5">
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <div>
                          <span className="font-semibold uppercase text-[var(--accent)]">
                            {it.kind.replace(/_/g, " ")}
                          </span>{" "}
                          · <span>{it.source_text}</span>
                        </div>
                        {linkedDraft && (
                          <Link
                            to={`/drafts/${linkedDraft.id}`}
                            className="shrink-0 font-semibold text-[var(--accent)] underline"
                          >
                            Review &amp; Fix →
                          </Link>
                        )}
                      </div>
                      {it.uncertainty_flags.length > 0 && (
                        <div className="mt-1 flex flex-wrap gap-1.5">
                          {it.uncertainty_flags.map((f) => (
                            <span
                              key={f}
                              className="rounded bg-[var(--amber-bg)] px-1.5 py-0.5 text-[10px] font-medium text-[var(--amber)]"
                            >
                              {formatFlagLabel(f)}
                            </span>
                          ))}
                        </div>
                      )}
                    </li>
                  );
                })}
              </ul>
            </section>
          )}
        </div>
      </div>

      <ConfirmDialog
        open={purgeOpen}
        onOpenChange={setPurgeOpen}
        title="Purge Meeting Content?"
        description="This permanently removes uploaded files, transcript turns, and extracted evidence. Unposted drafts are permanently disabled from posting."
        confirmLabel="Purge Permanently"
        tone="danger"
        busy={purgeMutation.isPending}
        details={[
          { label: "Meeting", value: m.title },
          { label: "Project", value: m.project_key },
          { label: "Legal Hold", value: m.legal_hold ? "Active (will skip)" : "Off" },
        ]}
        onConfirm={() => purgeMutation.mutate()}
      />
    </div>
  );
}
