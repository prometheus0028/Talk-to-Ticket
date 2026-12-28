import { useQueries, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  CheckCircle2,
  ExternalLink,
  FlaskConical,
  Globe2,
  KeyRound,
  Link2,
  RefreshCw,
  ShieldCheck,
  Trash2,
  XCircle,
} from "lucide-react";
import { useEffect, useState } from "react";
import { useNavigate } from "react-router-dom";
import { ConfirmDialog } from "../components/ConfirmDialog";
import { StatusBadge } from "../components/StatusBadge";
import { useAuth } from "../hooks/useAuth";
import { api, ApiClientError } from "../services/api";
import type { WebhookSecretResult } from "../services/types";

export function JiraConnectionsPage() {
  const { user, modes, logout, refresh } = useAuth();
  const navigate = useNavigate();
  const qc = useQueryClient();
  const isAdmin = user?.role === "project_admin";
  const [message, setMessage] = useState<{ kind: "ok" | "err"; text: string } | null>(null);
  const [selectedConnId, setSelectedConnId] = useState<string>("");
  const [selectedProjectsByConn, setSelectedProjectsByConn] = useState<Record<string, string[]>>({});
  const [webhookOnce, setWebhookOnce] = useState<WebhookSecretResult | null>(null);
  const [disconnectTarget, setDisconnectTarget] = useState<{ id: string; name: string } | null>(null);
  const [busyDisconnect, setBusyDisconnect] = useState(false);

  const connsQuery = useQuery({
    queryKey: ["jira-connections"],
    queryFn: api.listConnections,
  });

  const connectedConns = (connsQuery.data ?? []).filter((c) => c.state !== "DISCONNECTED");
  const mockConnected = connectedConns.some((c) => c.is_mock);

  const activeConn =
    connectedConns.find((c) => c.id === selectedConnId) ??
    connectedConns[0] ??
    null;

  const sitesQuery = useQuery({
    queryKey: ["jira-sites", activeConn?.id],
    queryFn: () => (activeConn ? api.listJiraSites(activeConn.id) : Promise.resolve([])),
    enabled: !!activeConn,
  });

  // Load discovered projects across ALL connected sites (e.g., both Mock Sandbox and live Atlassian OAuth).
  const projectQueries = useQueries({
    queries: connectedConns.map((conn) => ({
      queryKey: ["jira-projects", conn.id, conn.cloud_id],
      queryFn: () => api.listJiraProjects(conn.id),
      enabled: conn.state !== "DISCONNECTED",
    })),
  });

  // Load authorized issues across ALL readable connected sites.
  const issueQueries = useQueries({
    queries: connectedConns.map((conn) => ({
      queryKey: ["jira-issues", conn.id, conn.cloud_id],
      queryFn: () => api.searchJiraIssues(conn.id),
      enabled: conn.can_read_issues && conn.state !== "DISCONNECTED",
    })),
  });

  useEffect(() => {
    if (!connsQuery.data) return;
    setSelectedProjectsByConn((prev) => {
      const next = { ...prev };
      let changed = false;
      for (const conn of connsQuery.data) {
        if (next[conn.id] === undefined) {
          next[conn.id] = [...(conn.selected_project_keys ?? [])];
          changed = true;
        }
      }
      return changed ? next : prev;
    });
  }, [connsQuery.data]);

  const runAction = async (fn: () => Promise<unknown>, okText: string) => {
    setMessage(null);
    try {
      await fn();
      setMessage({ kind: "ok", text: okText });
      void qc.invalidateQueries({ queryKey: ["jira-connections"] });
      void qc.invalidateQueries({ queryKey: ["jira-sites"] });
      void qc.invalidateQueries({ queryKey: ["jira-projects"] });
      void qc.invalidateQueries({ queryKey: ["jira-issues"] });
      void qc.invalidateQueries({ queryKey: ["dashboard-summary"] });
      await refresh();
    } catch (err) {
      setMessage({
        kind: "err",
        text:
          err instanceof ApiClientError
            ? `${err.body.message}${err.body.next_action ? ` — ${err.body.next_action}` : ""}`
            : "Jira action failed.",
      });
    }
  };

  const toggleProject = (connId: string, key: string) => {
    setSelectedProjectsByConn((prev) => {
      const current = prev[connId] ?? [];
      const updated = current.includes(key)
        ? current.filter((k) => k !== key)
        : [...current, key].sort();
      return { ...prev, [connId]: updated };
    });
  };

  const handleEnableAllProjects = (connId: string, keys: string[]) => {
    setSelectedProjectsByConn((prev) => ({
      ...prev,
      [connId]: [...keys].sort(),
    }));
  };

  const handleValidateAndDiscover = async (connId: string, cloudId: string | null, label: string) => {
    setSelectedConnId(connId);
    setMessage(null);
    try {
      await api.validateConnection(connId);
      const discovered = await api.discoverJiraProjects(connId);
      qc.setQueryData(["jira-projects", connId, cloudId], discovered);
      setMessage({
        kind: "ok",
        text: `Validated ${label} and discovered ${discovered.length} accessible project(s).`,
      });
      void qc.invalidateQueries({ queryKey: ["jira-connections"] });
      void qc.invalidateQueries({ queryKey: ["jira-sites"] });
      void qc.invalidateQueries({ queryKey: ["jira-projects"] });
      void qc.invalidateQueries({ queryKey: ["jira-issues"] });
      void qc.invalidateQueries({ queryKey: ["dashboard-summary"] });
      await refresh();
      document.getElementById("jira-projects-section")?.scrollIntoView({ behavior: "smooth", block: "nearest" });
    } catch (err) {
      setMessage({
        kind: "err",
        text:
          err instanceof ApiClientError
            ? `${err.body.message}${err.body.next_action ? ` — ${err.body.next_action}` : ""}`
            : "Validation failed.",
      });
    }
  };

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-2xl font-semibold">Jira Connections &amp; Projects</h1>
        <p className="text-sm text-[var(--ink-secondary)]">
          Manage Jira Cloud sites, enabled projects, and webhooks.
        </p>
      </div>

      {message && (
        <div
          role={message.kind === "err" ? "alert" : "status"}
          className={`rounded-lg border border-[#D1D5DB] bg-transparent px-4 py-2.5 text-sm ${
            message.kind === "ok" ? "text-[#205A28]" : "text-[#C72B32]"
          }`}
        >
          {message.text}
        </div>
      )}

      {/* Guided Connection Options */}
      <div className="grid gap-4 md:grid-cols-2">
        <div className="card-surface space-y-3 p-5">
          <div className="flex items-center gap-2 font-semibold">
            <FlaskConical className="h-5 w-5 text-[#C72B32]" aria-hidden="true" />
            Sandbox Mode
          </div>
          <p className="text-xs text-[var(--ink-secondary)]">
            Explore workflows locally with sample issues and no Jira writes.
          </p>
          <button
            type="button"
            className={
              mockConnected
                ? "inline-flex cursor-default items-center justify-center gap-2 rounded-lg bg-[#205A28] px-4 py-2 text-sm font-semibold text-white"
                : "btn-secondary"
            }
            aria-disabled={mockConnected}
            onClick={() => {
              if (mockConnected) return;
              void runAction(() => api.connectMockJira(true, true), "Mock Jira sandbox connected.");
            }}
          >
            {mockConnected ? (
              <>
                <CheckCircle2 className="h-4 w-4" aria-hidden="true" />
                Connected
              </>
            ) : (
              "Connect Mock Sandbox"
            )}
          </button>
        </div>

        <div className="card-surface space-y-3 p-5">
          <div className="flex items-center gap-2 font-semibold">
            <Link2 className="h-5 w-5 text-[#205A28]" aria-hidden="true" />
            Atlassian Jira Cloud
          </div>
          <p className="text-xs leading-relaxed text-[var(--ink-secondary)]">
            {user?.is_demo
              ? "Use Sign in with Atlassian on the login page to log in and sync your workspace roles. Connect with Atlassian links an additional Jira Cloud site to an already signed-in account."
              : "Links a Jira Cloud site to this signed-in account. To log in and sync Jira roles automatically, use Sign in with Atlassian on the login page."}
          </p>
          <button
            type="button"
            className="btn-primary"
            disabled={!user?.is_demo && !modes?.oauth_configured}
            onClick={() => {
              if (user?.is_demo) {
                void logout().then(() => {
                  navigate("/login");
                });
                return;
              }
              void runAction(async () => {
                const res = await api.startOAuth("/jira");
                window.location.href = res.authorization_url;
              }, "Redirecting to Atlassian...");
            }}
          >
            <ExternalLink className="h-4 w-4" aria-hidden="true" />
            {user?.is_demo
              ? "Connect with Atlassian (Go to Login)"
              : modes?.oauth_configured
                ? "Connect with Atlassian"
                : "Atlassian OAuth Unavailable"}
          </button>
        </div>
      </div>

      {/* Active Connections */}
      <section className="card-surface space-y-4 p-5">
        <h2 className="text-base font-semibold">Configured Connections</h2>
        {connsQuery.isLoading ? (
          <div className="h-24 animate-pulse rounded bg-[var(--bg-subtle)]" />
        ) : !connsQuery.data || connsQuery.data.length === 0 ? (
          <p className="text-sm text-[var(--ink-secondary)]">No Jira connections yet. Choose an option above.</p>
        ) : (
          <div className="space-y-3">
            {connsQuery.data.map((c) => (
              <div
                key={c.id}
                className="flex flex-wrap items-center justify-between gap-4 rounded-xl border border-[#D1D5DB] bg-transparent p-4"
              >
                <div className="min-w-0 flex-1 space-y-1">
                  <div className="flex flex-wrap items-center gap-2">
                    <button
                      type="button"
                      className="text-left font-semibold hover:text-[#205A28]"
                      onClick={() => setSelectedConnId(c.id)}
                    >
                      {c.site_name ?? "Unselected Site"}
                    </button>
                    <StatusBadge status={c.state} />
                    <span className="rounded border border-[#D1D5DB] bg-transparent px-2 py-0.5 text-[10px] font-semibold uppercase text-[#205A28]">
                      {(c.scope ?? "personal") === "workspace" ? "Shared Workspace" : "Personal"}
                    </span>
                    {c.is_mock && (
                      <span className="rounded border border-[#D1D5DB] bg-transparent px-2 py-0.5 text-[10px] font-semibold text-[#C72B32]">
                        MOCK MODE
                      </span>
                    )}
                  </div>
                  <div className="text-xs text-[var(--ink-secondary)]">
                    Mode: {c.mode} · Account: {c.account_display_name ?? "—"} · Projects:{" "}
                    {c.selected_project_keys.join(", ") || "None"}
                  </div>
                  <div className="flex flex-wrap items-center gap-3 text-xs">
                    <span className="inline-flex items-center gap-1">
                      {c.can_read_issues ? (
                        <CheckCircle2 className="h-3.5 w-3.5 text-[#205A28]" />
                      ) : (
                        <XCircle className="h-3.5 w-3.5 text-[#C72B32]" />
                      )}
                      Read issues
                    </span>
                    <span className="inline-flex items-center gap-1">
                      {c.can_create_comments ? (
                        <CheckCircle2 className="h-3.5 w-3.5 text-[#205A28]" />
                      ) : (
                        <XCircle className="h-3.5 w-3.5 text-[#C72B32]" />
                      )}
                      Create comments
                    </span>
                    <span className="inline-flex items-center gap-1 text-[var(--ink-muted)]">
                      <KeyRound className="h-3.5 w-3.5" aria-hidden="true" />
                      Webhook: {c.has_webhook_secret ? "Configured" : "Not configured"}
                    </span>
                  </div>
                </div>
                <div className="flex flex-wrap items-center gap-2">
                  {c.state !== "DISCONNECTED" && (
                    <>
                      {isAdmin && c.mode === "oauth_3lo" && (
                        <button
                          type="button"
                          className="btn-secondary !py-1.5 !text-xs"
                          onClick={() => {
                            const nextScope = (c.scope ?? "personal") === "workspace" ? "personal" : "workspace";
                            void runAction(
                              () => api.updateJiraConnectionScope(c.id, nextScope),
                              `Connection scope updated to ${nextScope}.`
                            );
                          }}
                        >
                          {(c.scope ?? "personal") === "workspace" ? "Make Personal" : "Share with Team"}
                        </button>
                      )}
                      <button
                        type="button"
                        className="btn-secondary !py-1.5 !text-xs"
                        onClick={() =>
                          void handleValidateAndDiscover(c.id, c.cloud_id, c.site_name ?? "connection")
                        }
                      >
                        <RefreshCw className="h-3.5 w-3.5" aria-hidden="true" />
                        Validate
                      </button>
                      {((c.scope ?? "personal") !== "workspace" || isAdmin) && (
                        <button
                          type="button"
                          className="btn-danger !py-1.5 !text-xs"
                          onClick={() => setDisconnectTarget({ id: c.id, name: c.site_name ?? "Jira connection" })}
                        >
                          <Trash2 className="h-3.5 w-3.5" aria-hidden="true" />
                          Disconnect
                        </button>
                      )}
                    </>
                  )}
                </div>
              </div>
            ))}
          </div>
        )}
      </section>

      {/* Multi-Site Switcher & Multi-Project Discovery / Enablement (ALL Connected Sites) */}
      {connectedConns.length > 0 && (
        <section id="jira-projects-section" className="card-surface space-y-5 p-5">
          <div className="flex flex-wrap items-start justify-between gap-3">
            <div>
              <h2 className="flex items-center gap-2 text-base font-semibold">
                <Globe2 className="h-4 w-4 text-[#205A28]" aria-hidden="true" />
                Jira Sites &amp; Enabled Projects
              </h2>
              <p className="mt-1 text-xs text-[var(--ink-secondary)]">
                Enable Jira projects across connected sites.
              </p>
            </div>
            <button
              type="button"
              className="btn-secondary !py-1.5 !text-xs"
              onClick={() =>
                void runAction(async () => {
                  const results = await Promise.all(
                    connectedConns.map(async (c) => {
                      const list = await api.discoverJiraProjects(c.id);
                      qc.setQueryData(["jira-projects", c.id, c.cloud_id], list);
                      return list.length;
                    })
                  );
                  return results.reduce((a, b) => a + b, 0);
                }, "Refreshed accessible Jira projects across all connected sites.")
              }
            >
              <RefreshCw className="h-3.5 w-3.5" aria-hidden="true" />
              Discover All Projects
            </button>
          </div>

          {activeConn && (sitesQuery.data ?? []).length > 1 && (
            <label className="flex max-w-md flex-col gap-1.5 text-xs">
              <span className="font-semibold text-[var(--ink-primary)]">
                Active Jira Cloud Site ({activeConn.site_name ?? "Selected connection"})
              </span>
              <select
                className="input-field !py-2 !text-xs"
                value={activeConn.cloud_id ?? ""}
                disabled={(activeConn.scope ?? "personal") === "workspace" && !isAdmin}
                onChange={(e) =>
                  void runAction(
                    () => api.switchJiraSite(activeConn.id, e.target.value),
                    "Switched active Jira Cloud site."
                  )
                }
              >
                {(sitesQuery.data ?? []).map((site) => (
                  <option key={site.cloud_id} value={site.cloud_id}>
                    {site.name} ({site.url})
                  </option>
                ))}
              </select>
            </label>
          )}

          <div className="space-y-5">
            {connectedConns.map((conn, idx) => {
              const pQuery = projectQueries[idx];
              const projects = pQuery?.data ?? [];
              const draftKeys = selectedProjectsByConn[conn.id] ?? conn.selected_project_keys ?? [];
              const canEditConn = (conn.scope ?? "personal") !== "workspace" || isAdmin;

              return (
                <div
                  key={conn.id}
                  className="space-y-3 rounded-xl border border-[#D1D5DB] bg-transparent p-4"
                >
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="flex flex-wrap items-center gap-2 text-xs">
                      <span className="text-sm font-semibold text-[var(--ink-primary)]">
                        {conn.site_name ?? "Jira Connection"}
                      </span>
                      <span className="rounded border border-[#D1D5DB] bg-transparent px-2 py-0.5 text-[10px] font-semibold uppercase text-[#205A28]">
                        {(conn.scope ?? "personal") === "workspace" ? "Shared Workspace" : "Personal"}
                      </span>
                      {conn.is_mock && (
                        <span className="rounded border border-[#D1D5DB] bg-transparent px-2 py-0.5 text-[10px] font-semibold text-[#C72B32]">
                          MOCK MODE
                        </span>
                      )}
                    </div>
                    <div className="flex flex-wrap gap-2">
                      <button
                        type="button"
                        className="btn-secondary !py-1 !text-xs"
                        onClick={() =>
                          void runAction(async () => {
                            const discovered = await api.discoverJiraProjects(conn.id);
                            qc.setQueryData(["jira-projects", conn.id, conn.cloud_id], discovered);
                          }, `Refreshed accessible projects for ${conn.site_name ?? "connection"}.`)
                        }
                      >
                        <RefreshCw className="h-3 w-3" aria-hidden="true" />
                        Discover Projects
                      </button>
                      {isAdmin && projects.length > 0 && (
                        <button
                          type="button"
                          className="btn-secondary !py-1 !text-xs"
                          onClick={() => handleEnableAllProjects(conn.id, projects.map((p) => p.key))}
                        >
                          Select All
                        </button>
                      )}
                    </div>
                  </div>

                  {pQuery?.isLoading ? (
                    <div className="h-16 animate-pulse rounded bg-[var(--bg-subtle)]" />
                  ) : pQuery?.isError ? (
                    <p className="text-xs text-[#C72B32]">
                      Could not load projects for this connection. Click Validate to check permissions.
                    </p>
                  ) : projects.length === 0 ? (
                    <p className="text-xs text-[var(--ink-muted)]">No accessible Jira projects found on this connection.</p>
                  ) : (
                    <div className="grid gap-2.5 sm:grid-cols-2 lg:grid-cols-3">
                      {projects.map((p) => {
                        const checked = draftKeys.includes(p.key);
                        const checkboxId = `proj-toggle-${conn.id}-${p.key}`;
                        return (
                          <div
                            key={`${conn.id}-${p.key}`}
                            className={`flex items-start gap-2.5 rounded-lg border p-3 text-xs ${
                              checked ? "border-[#205A28]" : "border-[#D1D5DB]"
                            } bg-transparent`}
                          >
                            <input
                              id={checkboxId}
                              type="checkbox"
                              className="mt-0.5 h-4 w-4 accent-[#205A28]"
                              checked={checked}
                              disabled={!isAdmin && !p.authorized_in_app}
                              onChange={() => toggleProject(conn.id, p.key)}
                            />
                            <label htmlFor={checkboxId} className="min-w-0 flex-1 cursor-pointer">
                              <div className="flex flex-wrap items-center gap-1.5">
                                <span className="font-mono font-bold text-[#205A28]">{p.key}</span>
                                {p.authorized_in_app && (
                                  <span className="rounded border border-[#D1D5DB] px-1.5 py-0.5 text-[10px] font-medium text-[#205A28]">
                                    Enabled
                                  </span>
                                )}
                              </div>
                              <div className="mt-0.5 truncate text-[var(--ink-primary)]">{p.name}</div>
                            </label>
                          </div>
                        );
                      })}
                    </div>
                  )}

                  {projects.length > 0 && canEditConn && (
                    <div className="flex flex-wrap items-center justify-between gap-3 border-t border-[#D1D5DB] pt-3">
                      <span className="text-xs text-[var(--ink-muted)]">
                        Selected: <strong>{draftKeys.join(", ") || "None"}</strong>
                      </span>
                      <button
                        type="button"
                        className="btn-primary !py-1.5 !text-xs"
                        disabled={draftKeys.length === 0}
                        onClick={() =>
                          void runAction(async () => {
                            await api.updateJiraProjects(conn.id, draftKeys, isAdmin);
                            setSelectedProjectsByConn((prev) => ({ ...prev, [conn.id]: [...draftKeys] }));
                          }, `Saved ${draftKeys.length} enabled project(s) for ${conn.site_name ?? "connection"}.`)
                        }
                      >
                        Save Enabled Projects
                      </button>
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        </section>
      )}

      {/* Real-Time Incoming Webhook Setup */}
      {activeConn && isAdmin && (
        <section className="card-surface space-y-3 p-5">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div>
              <h2 className="flex items-center gap-2 text-base font-semibold">
                <KeyRound className="h-4 w-4 text-[#205A28]" aria-hidden="true" />
                Real-Time Jira Webhook
              </h2>
              <p className="mt-1 text-xs text-[var(--ink-secondary)]">
                Sync ticket updates and deletions from Jira in real time.
              </p>
            </div>
            <button
              type="button"
              className="btn-secondary !py-1.5 !text-xs"
              onClick={() =>
                void (async () => {
                  setMessage(null);
                  try {
                    const res = await api.rotateWebhookSecret(activeConn.id);
                    setWebhookOnce(res);
                    void qc.invalidateQueries({ queryKey: ["jira-connections"] });
                  } catch (err) {
                    setMessage({
                      kind: "err",
                      text: err instanceof ApiClientError ? err.body.message : "Could not generate webhook secret.",
                    });
                  }
                })()
              }
            >
              {activeConn.has_webhook_secret ? "Rotate Webhook Secret" : "Generate Webhook Secret"}
            </button>
          </div>
          {webhookOnce && (
            <div className="space-y-2 rounded-lg border border-[#D1D5DB] bg-transparent p-3.5 text-xs">
              <div className="font-semibold text-[#C72B32]">
                Copy this HMAC secret now — it will not be shown again:
              </div>
              <div className="break-all">
                <strong>Webhook URL:</strong> <code>{webhookOnce.webhook_url}</code>
              </div>
              <div className="break-all">
                <strong>HMAC-SHA256 Secret:</strong> <code>{webhookOnce.secret_once}</code>
              </div>
            </div>
          )}
        </section>
      )}

      {/* Authorized Issues Snapshot (ALL Connected Sites) */}
      {connectedConns.length > 0 && (
        <section className="card-surface space-y-3 p-5">
          <div className="flex items-center gap-2">
            <ShieldCheck className="h-4 w-4 text-[#205A28]" aria-hidden="true" />
            <h2 className="text-base font-semibold">Authorized Issues Visible to Your Account</h2>
          </div>
          <p className="text-xs text-[var(--ink-muted)]">
            Issues accessible to your account.
          </p>
          <div className="grid gap-3 md:grid-cols-2">
            {connectedConns.flatMap((conn, idx) =>
              (issueQueries[idx]?.data ?? []).map((iss) => (
                <div
                  key={`${conn.id}-${iss.issue_key}`}
                  className="rounded-lg border border-[#D1D5DB] bg-transparent p-3 text-xs"
                >
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="flex items-center gap-2">
                      <span className="font-mono font-semibold text-[#205A28]">{iss.issue_key}</span>
                      {iss.is_mock && (
                        <span className="rounded border border-[#D1D5DB] px-1.5 py-0.5 text-[10px] font-semibold text-[#C72B32]">
                          MOCK
                        </span>
                      )}
                    </div>
                    <span className="rounded border border-[#D1D5DB] bg-transparent px-1.5 py-0.5">
                      {iss.status_name}
                    </span>
                  </div>
                  <div className="mt-1 font-medium">{iss.summary}</div>
                  <div className="mt-1 text-[var(--ink-muted)]">
                    Jira Assignee: {iss.assignee_display_name ?? "Unassigned"} · Site: {conn.site_name ?? "Jira"}
                  </div>
                </div>
              ))
            )}
          </div>
        </section>
      )}

      <ConfirmDialog
        open={disconnectTarget !== null}
        onOpenChange={(open) => !open && setDisconnectTarget(null)}
        title="Disconnect Jira Site?"
        description="Encrypted OAuth access and refresh tokens will be immediately wiped from the database. You can reconnect anytime."
        confirmLabel="Disconnect Jira"
        tone="danger"
        busy={busyDisconnect}
        details={[{ label: "Site", value: disconnectTarget?.name ?? "—" }]}
        onConfirm={() => {
          if (!disconnectTarget) return;
          setBusyDisconnect(true);
          void runAction(async () => {
            await api.disconnectJira(disconnectTarget.id);
            setDisconnectTarget(null);
          }, "Disconnected and cleared stored tokens.").finally(() => setBusyDisconnect(false));
        }}
      />
    </div>
  );
}
