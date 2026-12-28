import { keepPreviousData, useQuery, useQueryClient } from "@tanstack/react-query";
import { AlertTriangle, Download, RefreshCw, ShieldCheck, Trash2, Users } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { ConfirmDialog } from "../components/ConfirmDialog";
import { useAuth } from "../hooks/useAuth";
import { api, ApiClientError } from "../services/api";
import type { DirectoryUser } from "../services/types";

export function AuditSettingsPage() {
  const { user } = useAuth();
  const qc = useQueryClient();
  const [aliasUserId, setAliasUserId] = useState("");
  const [aliasText, setAliasText] = useState("");
  const [memberMsg, setMemberMsg] = useState<{ kind: "ok" | "err"; text: string } | null>(null);
  const [memberBusy, setMemberBusy] = useState(false);
  const [deactivateTarget, setDeactivateTarget] = useState<DirectoryUser | null>(null);
  const [exportBusy, setExportBusy] = useState(false);
  const [exportMsg, setExportMsg] = useState<{ kind: "ok" | "err"; text: string } | null>(null);
  const [auditPage, setAuditPage] = useState(0);
  const AUDIT_PAGE_SIZE = 25;
  const [govMsg, setGovMsg] = useState<{ kind: "ok" | "err"; text: string } | null>(null);
  const [govBusy, setGovBusy] = useState(false);
  const [pendingGovChange, setPendingGovChange] = useState<{
    field: "allow_self_approval" | "route_fallback_to_jira_assignee";
    nextValue: boolean;
  } | null>(null);
  const autoSyncedRef = useRef(false);

  const canReadAudit = user && ["auditor", "team_lead", "project_admin"].includes(user.role);
  const canManageAliases = user && ["team_lead", "project_admin"].includes(user.role);
  const isAdmin = user?.role === "project_admin";

  const auditQuery = useQuery({
    queryKey: ["audit-events", auditPage],
    queryFn: ({ signal }) =>
      api.listAudit({
        offset: auditPage * AUDIT_PAGE_SIZE,
        limit: AUDIT_PAGE_SIZE,
        signal,
      }),
    enabled: !!canReadAudit,
    placeholderData: keepPreviousData,
  });

  const directoryQuery = useQuery({
    queryKey: ["directory"],
    queryFn: api.listDirectory,
  });

  const aliasesQuery = useQuery({
    queryKey: ["aliases"],
    queryFn: api.listAliases,
  });

  const usageQuery = useQuery({
    queryKey: ["usage-summary"],
    queryFn: api.getUsageSummary,
    enabled: !!canReadAudit,
  });

  const govQuery = useQuery({
    queryKey: ["governance-settings"],
    queryFn: api.getGovernanceSettings,
  });

  const handleConfirmGovChange = async () => {
    if (!pendingGovChange) return;
    setGovBusy(true);
    setGovMsg(null);
    try {
      const updated = await api.updateGovernanceSettings({
        [pendingGovChange.field]: pendingGovChange.nextValue,
      });
      setGovMsg({
        kind: "ok",
        text:
          pendingGovChange.field === "allow_self_approval"
            ? `Owner self-approval is now ${updated.allow_self_approval ? "ENABLED" : "DISABLED"}. Change recorded in audit log.`
            : `Jira assignee reviewer fallback is now ${updated.route_fallback_to_jira_assignee ? "ENABLED" : "DISABLED"}.`,
      });
      setPendingGovChange(null);
      void qc.invalidateQueries({ queryKey: ["governance-settings"] });
      void qc.invalidateQueries({ queryKey: ["audit-events"] });
    } catch (err) {
      setGovMsg({
        kind: "err",
        text: err instanceof ApiClientError ? err.body.message : "Could not update workspace policy.",
      });
      setPendingGovChange(null);
    } finally {
      setGovBusy(false);
    }
  };

  const aliasCounts = new Map<string, number>();
  for (const a of aliasesQuery.data ?? []) {
    const k = a.alias_text.trim().toLowerCase();
    aliasCounts.set(k, (aliasCounts.get(k) ?? 0) + 1);
  }

  const handleSyncFromJira = async (silent = false) => {
    setMemberBusy(true);
    if (!silent) setMemberMsg(null);
    try {
      const res = await api.syncDirectoryFromJira();
      if (!silent || res.added > 0) {
        const srcLabel =
          res.source === "jira"
            ? "live Jira"
            : res.source === "mock_jira"
              ? "Mock Jira sandbox"
              : "workspace";
        setMemberMsg({
          kind: "ok",
          text:
            res.added > 0
              ? `Synced ${res.added} new team member(s) from ${srcLabel} (${res.existing} already linked).`
              : `Team directory is up to date with ${srcLabel} (${res.existing} member(s) linked).`,
        });
      }
      void qc.invalidateQueries({ queryKey: ["directory"] });
      void qc.invalidateQueries({ queryKey: ["jira-assignable-users"] });
    } catch (err) {
      if (!silent) {
        setMemberMsg({
          kind: "err",
          text: err instanceof ApiClientError ? err.body.message : "Could not sync team members from Jira.",
        });
      }
    } finally {
      setMemberBusy(false);
    }
  };

  useEffect(() => {
    if (autoSyncedRef.current || !user) return;
    autoSyncedRef.current = true;
    void handleSyncFromJira(true);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [user]);

  const handleAddAlias = async () => {
    if (!aliasUserId || !aliasText.trim()) return;
    await api.createAlias(aliasUserId, aliasText.trim());
    setAliasText("");
    void qc.invalidateQueries({ queryKey: ["aliases"] });
  };

  const handleExportMyData = async () => {
    setExportBusy(true);
    setExportMsg(null);
    try {
      const blob = await api.exportMyData();
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = "talk-to-ticket-export.json";
      document.body.appendChild(a);
      a.click();
      a.remove();
      URL.revokeObjectURL(url);
      setExportMsg({ kind: "ok", text: "Personal data export downloaded as talk-to-ticket-export.json." });
    } catch {
      setExportMsg({ kind: "err", text: "Could not export your data. Please try again." });
    } finally {
      setExportBusy(false);
    }
  };

  const handleConfirmDeactivate = async () => {
    if (!deactivateTarget) return;
    setMemberBusy(true);
    setMemberMsg(null);
    try {
      await api.deactivateDirectoryUser(deactivateTarget.id);
      setMemberMsg({ kind: "ok", text: `Deactivated ${deactivateTarget.display_name}.` });
      setDeactivateTarget(null);
      void qc.invalidateQueries({ queryKey: ["directory"] });
      void qc.invalidateQueries({ queryKey: ["jira-assignable-users"] });
    } catch (err) {
      setMemberMsg({
        kind: "err",
        text: err instanceof ApiClientError ? err.body.message : "Could not deactivate member.",
      });
      setDeactivateTarget(null);
    } finally {
      setMemberBusy(false);
    }
  };

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-2xl font-semibold">Audit &amp; Settings</h1>
        <p className="text-sm text-[var(--ink-secondary)]">
          Team directory, speaker aliases, usage limits, and audit history.
        </p>
      </div>

      {/* Workspace Approval Policy (Option B: Admin-toggleable with audit trail) */}
      <section className="card-surface space-y-4 p-5">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <h2 className="flex items-center gap-2 text-base font-semibold">
              <ShieldCheck className="h-4 w-4 text-[#205A28]" aria-hidden="true" />
              Workspace Approval Policy
            </h2>
            <p className="mt-1 text-xs leading-relaxed text-[var(--ink-secondary)]">
              Manage approval and reviewer assignment rules.
            </p>
          </div>
          {govQuery.data && (
            <span className="rounded-full border border-[#D1D5DB] bg-transparent px-2.5 py-0.5 text-[11px] font-semibold uppercase text-[var(--ink-secondary)]">
              Env: {govQuery.data.app_env}
            </span>
          )}
        </div>

        {govMsg && (
          <div
            role={govMsg.kind === "err" ? "alert" : "status"}
            className={`rounded-lg border border-[#D1D5DB] bg-transparent px-3.5 py-2.5 text-xs font-medium ${
              govMsg.kind === "ok" ? "text-[#205A28]" : "text-[#C72B32]"
            }`}
          >
            {govMsg.text}
          </div>
        )}

        <div className="grid gap-3 md:grid-cols-2">
          <div className="flex items-start justify-between gap-3 rounded-lg border border-[#D1D5DB] bg-transparent p-3.5">
            <div className="space-y-1">
              <div className="text-sm font-semibold">Owner Self-Approval</div>
              <p className="text-xs leading-relaxed text-[var(--ink-secondary)]">
                Allow work owners to approve their own drafts before posting.
              </p>
              <div className="pt-1 text-[11px] font-semibold">
                Status:{" "}
                <span className={govQuery.data?.allow_self_approval ? "text-[#205A28]" : "text-[var(--ink-primary)]"}>
                  {govQuery.data?.allow_self_approval ? "Enabled (Owner Self-Approval)" : "Disabled (4-Eyes Review)"}
                </span>
              </div>
            </div>
            {isAdmin && govQuery.data && (
              <button
                type="button"
                className="btn-secondary shrink-0 !py-1.5 !text-xs"
                disabled={govBusy}
                onClick={() =>
                  setPendingGovChange({
                    field: "allow_self_approval",
                    nextValue: !govQuery.data.allow_self_approval,
                  })
                }
              >
                {govQuery.data.allow_self_approval ? "Disable" : "Enable"}
              </button>
            )}
          </div>

          <div className="flex items-start justify-between gap-3 rounded-lg border border-[#D1D5DB] bg-transparent p-3.5">
            <div className="space-y-1">
              <div className="text-sm font-semibold">Jira Assignee Reviewer Fallback</div>
              <p className="text-xs leading-relaxed text-[var(--ink-secondary)]">
                Assign the Jira ticket assignee as reviewer when no project lead is set.
              </p>
              <div className="pt-1 text-[11px] font-semibold">
                Status:{" "}
                <span className="text-[var(--ink-primary)]">
                  {govQuery.data?.route_fallback_to_jira_assignee ? "Enabled" : "Disabled"}
                </span>
              </div>
            </div>
            {isAdmin && govQuery.data && (
              <button
                type="button"
                className="btn-secondary shrink-0 !py-1.5 !text-xs"
                disabled={govBusy}
                onClick={() =>
                  setPendingGovChange({
                    field: "route_fallback_to_jira_assignee",
                    nextValue: !govQuery.data.route_fallback_to_jira_assignee,
                  })
                }
              >
                {govQuery.data.route_fallback_to_jira_assignee ? "Disable" : "Enable"}
              </button>
            )}
          </div>
        </div>
        {!isAdmin && (
          <p className="text-[11px] text-[var(--ink-muted)]">
            Only Project Admins can modify workspace approval policy.
          </p>
        )}
      </section>

      {/* Team Members Directory (Synced from Jira — no manual Add Team Member form) */}
      <section className="card-surface space-y-4 p-5">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="min-w-0">
            <h2 className="flex items-center gap-2 text-base font-semibold">
              <Users className="h-4 w-4 text-[#205A28]" aria-hidden="true" />
              Team Members Directory
            </h2>
            <p className="mt-1 break-words text-xs leading-relaxed text-[var(--ink-secondary)]">
              Synced from your connected Jira projects.
            </p>
          </div>
          <button
            type="button"
            className="btn-secondary !py-2 !text-xs"
            disabled={memberBusy}
            onClick={() => void handleSyncFromJira(false)}
          >
            <RefreshCw className={`h-3.5 w-3.5 ${memberBusy ? "animate-spin" : ""}`} aria-hidden="true" />
            {memberBusy ? "Syncing..." : "Sync from Jira"}
          </button>
        </div>

        {memberMsg && (
          <div
            role={memberMsg.kind === "err" ? "alert" : "status"}
            className={`rounded-lg border border-[#D1D5DB] bg-transparent px-3.5 py-2.5 text-xs font-medium ${
              memberMsg.kind === "ok" ? "text-[#205A28]" : "text-[#C72B32]"
            }`}
          >
            {memberMsg.text}
          </div>
        )}

        <div className="grid gap-2.5 sm:grid-cols-2 lg:grid-cols-3">
          {(directoryQuery.data ?? []).map((m) => {
            const isJiraSynced = m.email.endsWith("@jira-synced.local");
            return (
              <div
                key={m.id}
                className="flex items-start justify-between gap-2 rounded-lg border border-[#D1D5DB] bg-transparent p-3 text-xs"
              >
                <div className="min-w-0 space-y-0.5">
                  <div className="truncate font-semibold text-[var(--ink-primary)]">{m.display_name}</div>
                  <div className="truncate text-[11px] text-[var(--ink-secondary)]">
                    {isJiraSynced ? "Email hidden by Atlassian" : m.email}
                  </div>
                  <div className="flex flex-wrap items-center gap-1.5 pt-1">
                    <span className="rounded border border-[#D1D5DB] bg-transparent px-1.5 py-0.5 text-[10px] font-semibold uppercase text-[#205A28]">
                      {m.role.replace(/_/g, " ")}
                    </span>
                    {(m.project_keys ?? []).map((pk) => (
                      <span
                        key={pk}
                        className="rounded border border-[#D1D5DB] bg-transparent px-1.5 py-0.5 font-mono text-[10px] text-[var(--ink-secondary)]"
                      >
                        {pk}
                      </span>
                    ))}
                  </div>
                </div>
                {isAdmin && m.id !== user?.id && (
                  <button
                    type="button"
                    aria-label={`Deactivate ${m.display_name}`}
                    className="shrink-0 rounded p-1 text-[#C72B32] hover:bg-[#C72B32] hover:text-white"
                    onClick={() => setDeactivateTarget(m)}
                  >
                    <Trash2 className="h-3.5 w-3.5" aria-hidden="true" />
                  </button>
                )}
              </div>
            );
          })}
        </div>
      </section>

      {/* Speaker Alias Directory */}
      <section className="card-surface space-y-4 p-5">
        <h2 className="flex items-center gap-2 text-base font-semibold">
          <Users className="h-4 w-4 text-[#205A28]" aria-hidden="true" />
          Speaker Alias Directory
        </h2>
        <p className="break-words text-xs leading-relaxed text-[var(--ink-secondary)]">
          Map spoken names to workspace members.
        </p>
        <div className="grid gap-2 sm:grid-cols-2 lg:grid-cols-3">
          {(aliasesQuery.data ?? []).map((a) => {
            const isDup = (aliasCounts.get(a.alias_text.trim().toLowerCase()) ?? 0) > 1;
            return (
              <div
                key={a.id}
                className="flex items-center justify-between rounded-lg border border-[#D1D5DB] bg-transparent px-3 py-2 text-xs"
              >
                <div>
                  <span className="font-semibold">“{a.alias_text}”</span> → {a.user_display_name}
                </div>
                {isDup && (
                  <span className="inline-flex items-center gap-1 rounded border border-[#D1D5DB] bg-transparent px-1.5 py-0.5 text-[10px] font-medium text-[#C72B32]">
                    <AlertTriangle className="h-3 w-3" aria-hidden="true" />
                    Ambiguous
                  </span>
                )}
              </div>
            );
          })}
        </div>
        {canManageAliases && (
          <div className="flex flex-wrap gap-2 pt-2">
            <select
              className="input-field !w-52 !py-1.5 !text-xs"
              aria-label="Select team member for alias"
              value={aliasUserId}
              onChange={(e) => setAliasUserId(e.target.value)}
            >
              <option value="">Select user...</option>
              {(directoryQuery.data ?? []).map((u) => (
                <option key={u.id} value={u.id}>
                  {u.display_name}
                </option>
              ))}
            </select>
            <input
              className="input-field !w-48 !py-1.5 !text-xs"
              placeholder="Alias (e.g., Priya)"
              aria-label="Alias text"
              value={aliasText}
              onChange={(e) => setAliasText(e.target.value)}
            />
            <button type="button" className="btn-secondary !py-1.5 !text-xs" onClick={() => void handleAddAlias()}>
              Add Alias
            </button>
          </div>
        )}
      </section>

      {/* Daily Provider Usage & Shared Rate-Limit Status */}
      {canReadAudit && (
        <section className="card-surface space-y-3 p-5">
          <h2 className="text-base font-semibold">Provider Usage &amp; Rate Limits</h2>
          <p className="text-xs text-[var(--ink-secondary)]">
            Daily API usage and active limits.
          </p>
          {(usageQuery.data?.items ?? []).length === 0 ? (
            <p className="text-xs text-[var(--ink-muted)]">No provider usage recorded yet today.</p>
          ) : (
            <div className="overflow-x-auto">
              <table className="w-full text-left text-xs">
                <thead className="border-b border-[#D1D5DB] text-[var(--ink-muted)]">
                  <tr>
                    <th className="py-2 pr-3">Date (UTC)</th>
                    <th className="py-2 pr-3">Provider</th>
                    <th className="py-2 pr-3">Requests</th>
                    <th className="py-2 pr-3">Rate Limited (429)</th>
                    <th className="py-2 pr-3">Backoff Remaining</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-[#D1D5DB]">
                  {(usageQuery.data?.items ?? []).map((row) => (
                    <tr key={`${row.usage_date}-${row.provider}`}>
                      <td className="py-2 pr-3 font-mono">{row.usage_date}</td>
                      <td className="py-2 pr-3 uppercase">{row.provider}</td>
                      <td className="py-2 pr-3">{row.request_count}</td>
                      <td className="py-2 pr-3">{row.rate_limited_count}</td>
                      <td className="py-2 pr-3">
                        {row.backoff_seconds_remaining > 0 ? `${row.backoff_seconds_remaining}s` : "None"}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </section>
      )}

      {/* Privacy & Self-Service GDPR Data Export */}
      <section className="card-surface space-y-3 p-5">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="min-w-0">
            <h2 className="text-base font-semibold">Privacy &amp; Personal Data Export</h2>
            <p className="mt-1 text-xs leading-relaxed text-[var(--ink-secondary)]">
              Download a JSON copy of your account data and activity.
            </p>
          </div>
          <button
            type="button"
            className="btn-secondary shrink-0 !py-2 !text-xs"
            disabled={exportBusy}
            onClick={() => void handleExportMyData()}
          >
            <Download className="h-3.5 w-3.5" aria-hidden="true" />
            {exportBusy ? "Exporting..." : "Export My Data (JSON)"}
          </button>
        </div>
        {exportMsg && (
          <div
            role={exportMsg.kind === "err" ? "alert" : "status"}
            className={`rounded-lg border border-[#D1D5DB] bg-transparent px-3.5 py-2 text-xs font-medium ${
              exportMsg.kind === "ok" ? "text-[#205A28]" : "text-[#C72B32]"
            }`}
          >
            {exportMsg.text}
          </div>
        )}
      </section>

      {/* Append-Only Audit Log */}
      <section className="card-surface space-y-3 p-5">
        <h2 className="flex items-center gap-2 text-base font-semibold">
          <ShieldCheck className="h-4 w-4 text-[#205A28]" aria-hidden="true" />
          Audit Log
        </h2>
        {!canReadAudit ? (
          <p className="text-sm text-[var(--ink-secondary)]">
            Audit explorer requires auditor, team lead, or project admin role.
          </p>
        ) : auditQuery.isLoading ? (
          <div className="h-32 animate-pulse rounded bg-[var(--bg-subtle)]" />
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-left text-xs">
              <thead className="border-b border-[var(--border-subtle)] text-[var(--ink-muted)]">
                <tr>
                  <th className="py-2 pr-3">Action</th>
                  <th className="py-2 pr-3">Entity</th>
                  <th className="py-2 pr-3">Project</th>
                  <th className="py-2 pr-3">Outcome</th>
                  <th className="py-2 pr-3">Correlation ID</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-[var(--border-subtle)]">
                {(auditQuery.data ?? []).map((ev) => (
                  <tr key={ev.id}>
                    <td className="py-2 pr-3 font-mono font-medium">{ev.action}</td>
                    <td className="py-2 pr-3">
                      {ev.entity_type}:{ev.entity_id.slice(0, 8)}
                    </td>
                    <td className="py-2 pr-3">{ev.project_key ?? "—"}</td>
                    <td className="py-2 pr-3">{ev.outcome}</td>
                    <td className="py-2 pr-3 font-mono text-[var(--ink-muted)]">{ev.correlation_id.slice(0, 12)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
        {canReadAudit && (auditPage > 0 || (auditQuery.data?.length ?? 0) === AUDIT_PAGE_SIZE) && (
          <div className="flex items-center justify-between gap-3 border-t border-[var(--border-subtle)] pt-3 text-xs">
            <span className="text-[var(--ink-muted)]">Page {auditPage + 1}</span>
            <div className="flex items-center gap-2">
              <button
                type="button"
                className="btn-secondary !px-3 !py-1.5 !text-xs"
                disabled={auditPage === 0}
                onClick={() => setAuditPage((p) => Math.max(0, p - 1))}
              >
                Previous
              </button>
              <button
                type="button"
                className="btn-secondary !px-3 !py-1.5 !text-xs"
                disabled={(auditQuery.data?.length ?? 0) < AUDIT_PAGE_SIZE}
                onClick={() => setAuditPage((p) => p + 1)}
              >
                Next
              </button>
            </div>
          </div>
        )}
      </section>

      <ConfirmDialog
        open={pendingGovChange !== null}
        onOpenChange={(open) => !open && setPendingGovChange(null)}
        title={
          pendingGovChange?.field === "allow_self_approval"
            ? pendingGovChange.nextValue
              ? "Enable Owner Self-Approval?"
              : "Disable Owner Self-Approval?"
            : "Update Reviewer Fallback Policy?"
        }
        description={
          pendingGovChange?.field === "allow_self_approval"
            ? pendingGovChange.nextValue
              ? "Work owners with project approval rights will be able to approve their own drafts before posting to Jira (relaxes 4-eyes separation of duties). This change is logged permanently in the audit trail."
              : "Disabling self-approval enforces 4-eyes review: a different team lead or project admin must approve each draft before posting. This change is logged permanently in the audit trail."
            : "Confirm updating the workspace approval policy. This change takes effect immediately and is logged in the audit trail."
        }
        confirmLabel={
          pendingGovChange?.field === "allow_self_approval"
            ? pendingGovChange.nextValue
              ? "Enable Self-Approval"
              : "Disable Self-Approval"
            : "Confirm Policy Change"
        }
        tone="primary"
        busy={govBusy}
        details={
          pendingGovChange
            ? [
                {
                  label: "Setting",
                  value:
                    pendingGovChange.field === "allow_self_approval"
                      ? "Owner Self-Approval"
                      : "Jira Assignee Reviewer Fallback",
                },
                { label: "New Value", value: pendingGovChange.nextValue ? "Enabled" : "Disabled" },
                { label: "Environment", value: govQuery.data?.app_env ?? "development" },
              ]
            : []
        }
        onConfirm={() => void handleConfirmGovChange()}
      />

      <ConfirmDialog
        open={deactivateTarget !== null}
        onOpenChange={(open) => !open && setDeactivateTarget(null)}
        title="Deactivate Team Member?"
        description="This removes the member from active dropdowns and prevents new sign-ins while preserving all historical audit records."
        confirmLabel="Deactivate Member"
        tone="danger"
        busy={memberBusy}
        details={
          deactivateTarget
            ? [
                { label: "Name", value: deactivateTarget.display_name },
                { label: "Email", value: deactivateTarget.email },
                { label: "Role", value: deactivateTarget.role },
              ]
            : []
        }
        onConfirm={() => void handleConfirmDeactivate()}
      />
    </div>
  );
}
