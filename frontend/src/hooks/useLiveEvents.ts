import { useQueryClient } from "@tanstack/react-query";
import { useEffect } from "react";

/**
 * Subscribes to tenant- and project-scoped Server-Sent Events (/api/v1/events/stream)
 * so every open browser tab refreshes automatically when teammates or Jira webhooks act.
 */
export function useLiveEvents(enabled: boolean) {
  const qc = useQueryClient();

  useEffect(() => {
    if (!enabled || typeof EventSource === "undefined") return;
    let source: EventSource | null = null;
    try {
      source = new EventSource("/api/v1/events/stream", { withCredentials: true });
    } catch {
      return;
    }

    const onDraftChange = () => {
      void qc.invalidateQueries({ queryKey: ["draft"] });
      void qc.invalidateQueries({ queryKey: ["drafts"] });
      void qc.invalidateQueries({ queryKey: ["dashboard-summary"] });
      void qc.invalidateQueries({ queryKey: ["triage"] });
      void qc.invalidateQueries({ queryKey: ["meeting-drafts"] });
    };

    const onRunChange = () => {
      void qc.invalidateQueries({ queryKey: ["meeting"] });
      void qc.invalidateQueries({ queryKey: ["meetings"] });
      void qc.invalidateQueries({ queryKey: ["meeting-items"] });
      void qc.invalidateQueries({ queryKey: ["meeting-drafts"] });
      void qc.invalidateQueries({ queryKey: ["dashboard-summary"] });
    };

    const onDirectoryChange = () => {
      void qc.invalidateQueries({ queryKey: ["directory"] });
      void qc.invalidateQueries({ queryKey: ["jira-assignable-users"] });
    };

    const onJiraIssueUpdated = () => {
      void qc.invalidateQueries({ queryKey: ["jira-issues"] });
      void qc.invalidateQueries({ queryKey: ["draft"] });
      void qc.invalidateQueries({ queryKey: ["dashboard-summary"] });
    };

    const onPresenceUpdated = () => {
      void qc.invalidateQueries({ queryKey: ["draft-presence"] });
    };

    source.addEventListener("draft.updated", onDraftChange);
    source.addEventListener("draft.approved", onDraftChange);
    source.addEventListener("draft.posted", onDraftChange);
    source.addEventListener("meeting.run_status", onRunChange);
    source.addEventListener("directory.synced", onDirectoryChange);
    source.addEventListener("jira.issue_updated", onJiraIssueUpdated);
    source.addEventListener("presence.updated", onPresenceUpdated);

    return () => {
      source?.close();
    };
  }, [enabled, qc]);
}
