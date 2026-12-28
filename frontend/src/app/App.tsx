import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MotionConfig } from "framer-motion";
import { BrowserRouter, Navigate, Route, Routes } from "react-router-dom";
import { AppShell } from "../components/AppShell";
import { AuthProvider, useAuth } from "../hooks/useAuth";
import { AuditSettingsPage } from "../pages/AuditSettingsPage";
import { DraftReviewPage } from "../pages/DraftReviewPage";
import { JiraConnectionsPage } from "../pages/JiraConnectionsPage";
import { LoginPage } from "../pages/LoginPage";
import { MeetingsPage } from "../pages/MeetingsPage";
import { MeetingWorkspacePage } from "../pages/MeetingWorkspacePage";
import { NewMeetingPage } from "../pages/NewMeetingPage";
import { OverviewPage } from "../pages/OverviewPage";
import { ReviewQueuePage } from "../pages/ReviewQueuePage";
import { TriagePage } from "../pages/TriagePage";

const queryClient = new QueryClient({
  defaultOptions: {
    queries: {
      staleTime: 10_000,
      retry: 1,
    },
  },
});

function ProtectedRoutes() {
  const { user, loading } = useAuth();
  if (loading) {
    return (
      <div className="flex min-h-screen items-center justify-center bg-[var(--bg-canvas)] text-sm text-[var(--ink-secondary)]">
        Loading Talk to Ticket...
      </div>
    );
  }
  if (!user) {
    return <Navigate to="/login" replace />;
  }
  return (
    <AppShell>
      <Routes>
        <Route path="/" element={<OverviewPage />} />
        <Route path="/meetings" element={<MeetingsPage />} />
        <Route path="/meetings/new" element={<NewMeetingPage />} />
        <Route path="/meetings/:id" element={<MeetingWorkspacePage />} />
        <Route path="/review" element={<ReviewQueuePage />} />
        <Route path="/drafts/:id" element={<DraftReviewPage />} />
        <Route path="/triage" element={<TriagePage />} />
        <Route path="/jira" element={<JiraConnectionsPage />} />
        <Route path="/audit" element={<AuditSettingsPage />} />
        <Route path="*" element={<Navigate to="/" replace />} />
      </Routes>
    </AppShell>
  );
}

export function App() {
  return (
    <MotionConfig reducedMotion="user">
      <QueryClientProvider client={queryClient}>
        <AuthProvider>
          <BrowserRouter>
            <Routes>
              <Route path="/login" element={<LoginPage />} />
              <Route path="/*" element={<ProtectedRoutes />} />
            </Routes>
          </BrowserRouter>
        </AuthProvider>
      </QueryClientProvider>
    </MotionConfig>
  );
}
