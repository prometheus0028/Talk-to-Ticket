export const FLAG_DETAILS: Record<string, { label: string; help: string }> = {
  deadline_ambiguous: {
    label: "Ambiguous deadline",
    help: "Select an exact calendar date to confirm the deadline.",
  },
  owner_unresolved: {
    label: "Owner unresolved",
    help: "Assign a work owner for this update.",
  },
  owner_ambiguous: {
    label: "Ambiguous owner",
    help: "Multiple members match this name. Select the correct owner.",
  },
  kind_uncertain: {
    label: "Type uncertain",
    help: "Confirm or update the statement type.",
  },
  speaker_unconfirmed: {
    label: "Speaker unconfirmed",
    help: "Confirm the speaker identity in the meeting workspace.",
  },
  conflicting_issue_keys: {
    label: "Conflicting Jira keys",
    help: "Multiple Jira keys detected. Select the target ticket.",
  },
  issue_not_found: {
    label: "Issue not found",
    help: "Select or create a target Jira ticket.",
  },
  low_match_signal: {
    label: "Weak ticket match",
    help: "Verify the matched Jira ticket before approving.",
  },
  reviewer_unresolved: {
    label: "Reviewer unassigned",
    help: "Assign a reviewer for this draft.",
  },
  evidence_not_mappable: {
    label: "Evidence mismatch",
    help: "Verify the quote against the source transcript before approving.",
  },
  prompt_injection_detected: {
    label: "Flagged content",
    help: "Instruction-like text detected and isolated. Review carefully.",
  },
  transcription_low_confidence: {
    label: "Low transcript confidence",
    help: "Verify the wording against the source before approving.",
  },
};

export const KIND_OPTIONS: Array<{ value: string; label: string; help: string }> = [
  { value: "next_step", label: "Next Step", help: "Planned action item or follow-up." },
  { value: "blocker", label: "Blocker", help: "Issue blocking progress or awaiting dependency." },
  { value: "progress", label: "Progress", help: "Work started, underway, or completed." },
  { value: "decision", label: "Decision", help: "Agreement or choice made in the meeting." },
  { value: "risk", label: "Risk", help: "Potential future risk requiring tracking." },
  { value: "question", label: "Question", help: "Open question requiring clarification." },
  { value: "informational", label: "Informational", help: "Context with no action required." },
];

export function formatFlagLabel(flag: string): string {
  return FLAG_DETAILS[flag]?.label ?? flag.replace(/_/g, " ");
}
