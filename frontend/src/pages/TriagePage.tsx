import { useQuery, useQueryClient } from "@tanstack/react-query";
import { AlertCircle, ArrowRight, RefreshCw } from "lucide-react";
import { Link } from "react-router-dom";
import { ConfidenceBadge } from "../components/ConfidenceBadge";
import { StatusBadge } from "../components/StatusBadge";
import { api } from "../services/api";

export function TriagePage() {
  const qc = useQueryClient();
  const { data, isLoading } = useQuery({
    queryKey: ["triage"],
    queryFn: api.listTriage,
  });

  const handleReconcile = async (draftId: string) => {
    await api.reconcileDraft(draftId);
    void qc.invalidateQueries({ queryKey: ["triage"] });
    void qc.invalidateQueries({ queryKey: ["dashboard-summary"] });
  };

  return (
    <div className="space-y-5">
      <div>
        <h1 className="text-2xl font-semibold">Triage Queue</h1>
        <p className="text-sm text-[var(--ink-secondary)]">
          Resolve unmatched tickets and posting errors.
        </p>
      </div>

      {isLoading ? (
        <div className="h-40 animate-pulse rounded-xl bg-[var(--bg-subtle)]" />
      ) : !data || data.length === 0 ? (
        <div className="card-surface p-8 text-center text-sm text-[var(--ink-secondary)]">
          No items requiring triage.
        </div>
      ) : (
        <div className="space-y-3">
          {data.map((d) => (
            <div key={d.id} className="card-surface flex flex-wrap items-center justify-between gap-4 p-4">
              <div className="min-w-0 flex-1 space-y-1">
                <div className="flex flex-wrap items-center gap-2">
                  <AlertCircle className="h-4 w-4 text-[var(--amber)]" aria-hidden="true" />
                  <span className="font-semibold">{d.jira_issue_key ?? "Needs Issue Selection"}</span>
                  <StatusBadge status={d.status} />
                  <ConfidenceBadge band={d.evidence_item?.confidence_band} />
                </div>
                <p className="text-xs text-[var(--ink-secondary)]">
                  {d.evidence_item?.source_text ?? d.current_revision?.body_text}
                </p>
                <div className="text-[11px] text-[var(--amber)]">
                  Flags: {d.blocking_flags.join(", ") || "Review required"}
                </div>
              </div>
              <div className="flex items-center gap-2">
                {d.status === "POST_UNCERTAIN" && (
                  <button
                    type="button"
                    className="btn-secondary !py-1.5 !text-xs"
                    onClick={() => void handleReconcile(d.id)}
                  >
                    <RefreshCw className="h-3.5 w-3.5" aria-hidden="true" />
                    Reconcile
                  </button>
                )}
                <Link to={`/drafts/${d.id}`} className="btn-primary !py-1.5 !text-xs">
                  Open Review
                  <ArrowRight className="h-3.5 w-3.5" aria-hidden="true" />
                </Link>
              </div>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
