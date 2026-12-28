import { useQuery } from "@tanstack/react-query";
import {
  AlertCircle,
  ClipboardCheck,
  FileText,
  Home,
  Link2,
  LogOut,
  Menu,
  MessageSquarePlus,
  ShieldCheck,
  X,
} from "lucide-react";
import { useState, type ReactNode } from "react";
import { Link, NavLink, useNavigate } from "react-router-dom";
import { useAuth } from "../hooks/useAuth";
import { useLiveEvents } from "../hooks/useLiveEvents";
import { api } from "../services/api";
import { ModeBanner } from "./ModeBanner";

export function AppShell({ children }: { children: ReactNode }) {
  const { user, modes, logout } = useAuth();
  const navigate = useNavigate();
  const [mobileOpen, setMobileOpen] = useState(false);
  useLiveEvents(Boolean(user));

  const summaryQuery = useQuery({
    queryKey: ["dashboard-summary"],
    queryFn: api.getDashboard,
    refetchInterval: 30_000,
    enabled: !!user,
  });

  const reviewCount = summaryQuery.data?.drafts_awaiting_review ?? 0;
  const triageCount =
    (summaryQuery.data?.needs_issue_triage ?? 0) + (summaryQuery.data?.failed_or_uncertain_posts ?? 0);

  const navItems = [
    { to: "/", label: "Overview", icon: Home, badge: 0, danger: false },
    { to: "/meetings", label: "Meetings", icon: FileText, badge: 0, danger: false },
    { to: "/review", label: "Review Queue", icon: ClipboardCheck, badge: reviewCount, danger: false },
    { to: "/triage", label: "Triage", icon: AlertCircle, badge: triageCount, danger: true },
    { to: "/jira", label: "Jira Connections", icon: Link2, badge: 0, danger: false },
    { to: "/audit", label: "Audit & Settings", icon: ShieldCheck, badge: 0, danger: false },
  ];

  const handleLogout = async () => {
    await logout();
    navigate("/login");
  };

  return (
    <div className="flex min-h-screen bg-white text-[var(--ink-primary)]">
      {/* Desktop Sidebar — fixed to viewport height so navigation and Sign out never scroll away */}
      <aside className="hidden w-64 shrink-0 flex-col border-r border-[var(--border-subtle)] bg-white md:sticky md:top-0 md:flex md:h-screen">
        <div className="flex items-center gap-3 border-b border-[var(--border-subtle)] px-5 py-4">
          <div className="flex h-10 w-10 shrink-0 items-center justify-center rounded-lg bg-[#205A28] text-sm font-bold text-white">
            TT
          </div>
          <div className="min-w-0">
            <div className="truncate text-sm font-semibold leading-tight text-[var(--ink-primary)]">
              Talk to Ticket
            </div>
            <div className="truncate text-[11px] text-[var(--ink-muted)]">Evidence-backed Jira drafts</div>
          </div>
        </div>

        <div className="p-4">
          <Link to="/meetings/new" className="btn-primary w-full">
            <MessageSquarePlus className="h-4 w-4 shrink-0" aria-hidden="true" />
            New Meeting
          </Link>
        </div>

        <nav className="flex-1 space-y-1.5 overflow-y-auto px-3 py-2" aria-label="Main navigation">
          {navItems.map((item) => {
            const Icon = item.icon;
            return (
              <NavLink
                key={item.to}
                to={item.to}
                end={item.to === "/"}
                className={({ isActive }) =>
                  `flex items-center justify-between gap-2 rounded-lg px-3.5 py-2.5 text-sm font-medium transition-colors ${
                    isActive
                      ? "bg-[#205A28] text-white"
                      : "text-[var(--ink-secondary)] hover:bg-[#205A28] hover:text-white"
                  }`
                }
              >
                {({ isActive }) => (
                  <>
                    <span className="flex min-w-0 items-center gap-2.5">
                      <Icon className="h-4 w-4 shrink-0" aria-hidden="true" />
                      <span className="truncate">{item.label}</span>
                    </span>
                    {item.badge > 0 && (
                      <span
                        className={`shrink-0 rounded-full px-2 py-0.5 text-[11px] font-bold ${
                          isActive
                            ? "bg-white text-[#205A28]"
                            : item.danger
                            ? "border border-[#D1D5DB] bg-transparent text-[#C72B32]"
                            : "border border-[#D1D5DB] bg-transparent text-[#205A28]"
                        }`}
                      >
                        {item.badge}
                      </span>
                    )}
                  </>
                )}
              </NavLink>
            );
          })}
        </nav>

        <div className="space-y-3 border-t border-[var(--border-subtle)] p-4">
          <div className="min-w-0 text-xs">
            <div className="truncate font-semibold text-[var(--ink-primary)]">{user?.display_name}</div>
            <div className="truncate text-[var(--ink-muted)]">
              {user?.role.replace(/_/g, " ")} · {user?.authorized_project_keys.join(", ") || "No projects"}
            </div>
          </div>
          <button type="button" onClick={handleLogout} className="btn-secondary w-full !py-2 !text-xs">
            <LogOut className="h-3.5 w-3.5 shrink-0" aria-hidden="true" />
            Sign out
          </button>
        </div>
      </aside>

      {/* Mobile Drawer */}
      {mobileOpen && (
        <div className="fixed inset-0 z-50 flex md:hidden" role="dialog" aria-modal="true" aria-label="Navigation menu">
          <div className="fixed inset-0 bg-black/35" onClick={() => setMobileOpen(false)} aria-hidden="true" />
          <div className="relative z-10 flex h-full w-72 flex-col bg-white p-5 shadow-xl">
            <div className="mb-5 flex items-center justify-between">
              <span className="font-semibold text-[#205A28]">Talk to Ticket</span>
              <button
                type="button"
                onClick={() => setMobileOpen(false)}
                aria-label="Close navigation menu"
                className="rounded-lg p-1.5 text-[var(--ink-primary)] hover:bg-[#205A28] hover:text-white"
              >
                <X className="h-5 w-5" />
              </button>
            </div>
            <Link to="/meetings/new" onClick={() => setMobileOpen(false)} className="btn-primary mb-4 w-full">
              <MessageSquarePlus className="h-4 w-4 shrink-0" aria-hidden="true" />
              New Meeting
            </Link>
            <nav className="flex-1 space-y-1.5 overflow-y-auto">
              {navItems.map((item) => {
                const Icon = item.icon;
                return (
                  <NavLink
                    key={item.to}
                    to={item.to}
                    end={item.to === "/"}
                    onClick={() => setMobileOpen(false)}
                    className={({ isActive }) =>
                      `flex items-center justify-between gap-2 rounded-lg px-3.5 py-2.5 text-sm font-medium ${
                        isActive ? "bg-[#205A28] text-white" : "text-[var(--ink-secondary)] hover:bg-[#205A28] hover:text-white"
                      }`
                    }
                  >
                    <span className="flex items-center gap-2.5">
                      <Icon className="h-4 w-4 shrink-0" aria-hidden="true" />
                      {item.label}
                    </span>
                    {item.badge > 0 && (
                      <span className="rounded-full border border-[#D1D5DB] bg-transparent px-2 py-0.5 text-[11px] font-bold text-[#C72B32]">
                        {item.badge}
                      </span>
                    )}
                  </NavLink>
                );
              })}
            </nav>
            <div className="mt-4 space-y-3 border-t border-[var(--border-subtle)] pt-4">
              <div className="min-w-0 text-xs">
                <div className="truncate font-semibold text-[var(--ink-primary)]">{user?.display_name}</div>
                <div className="truncate text-[var(--ink-muted)]">
                  {user?.role.replace(/_/g, " ")} · {user?.authorized_project_keys.join(", ") || "No projects"}
                </div>
              </div>
              <button
                type="button"
                onClick={() => {
                  setMobileOpen(false);
                  void handleLogout();
                }}
                className="btn-secondary w-full !py-2 !text-xs"
              >
                <LogOut className="h-3.5 w-3.5 shrink-0" aria-hidden="true" />
                Sign out
              </button>
            </div>
          </div>
        </div>
      )}

      {/* Main Content */}
      <div className="flex min-w-0 flex-1 flex-col bg-[var(--bg-subtle)]">
        <ModeBanner modes={modes} />
        <header className="sticky top-0 z-30 flex flex-wrap items-center justify-between gap-3 border-b border-[var(--border-subtle)] bg-white px-5 py-3.5 md:px-8">
          <div className="flex min-w-0 items-center gap-3">
            <button
              type="button"
              onClick={() => setMobileOpen(true)}
              aria-label="Open navigation menu"
              className="rounded-lg border border-[var(--border-subtle)] p-1.5 text-[#205A28] md:hidden"
            >
              <Menu className="h-5 w-5" />
            </button>
            <span className="truncate text-xs font-medium text-[var(--ink-secondary)]">
              Human approval required before posting to Jira
            </span>
          </div>
          <Link
            to="/jira"
            className={`inline-flex shrink-0 items-center gap-2 rounded-full border px-3.5 py-1.5 text-xs font-semibold whitespace-nowrap text-white ${
              summaryQuery.data?.jira_connected
                ? "border-[#205A28] bg-[#205A28]"
                : "border-[#C72B32] bg-[#C72B32]"
            }`}
          >
            <span className="h-2 w-2 rounded-full bg-white" aria-hidden="true" />
            {summaryQuery.data?.jira_connected
              ? summaryQuery.data.jira_is_mock
                ? "Jira: Mock Connected"
                : "Jira: Connected"
              : "Jira: Not Connected"}
          </Link>
        </header>
        <main className="mx-auto w-full max-w-[1440px] flex-1 p-5 md:p-8">{children}</main>
      </div>
    </div>
  );
}
