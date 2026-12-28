import {
  AlertTriangle,
  CheckCircle2,
  Clock,
  Eye,
  HelpCircle,
  Loader2,
  ShieldAlert,
  Trash2,
  XCircle,
} from "lucide-react";

interface BadgeConfig {
  label: string;
  bg: string;
  color: string;
  border: string;
  icon: typeof CheckCircle2;
}

const GREEN_SOLID: Pick<BadgeConfig, "bg" | "color" | "border"> = {
  bg: "#205A28",
  color: "#FFFFFF",
  border: "#205A28",
};
const RED_SOLID: Pick<BadgeConfig, "bg" | "color" | "border"> = {
  bg: "#C72B32",
  color: "#FFFFFF",
  border: "#C72B32",
};
const GREEN_OUTLINE: Pick<BadgeConfig, "bg" | "color" | "border"> = {
  bg: "transparent",
  color: "#205A28",
  border: "#D1D5DB",
};
const RED_OUTLINE: Pick<BadgeConfig, "bg" | "color" | "border"> = {
  bg: "transparent",
  color: "#C72B32",
  border: "#D1D5DB",
};
const WHITE_OUTLINE: Pick<BadgeConfig, "bg" | "color" | "border"> = {
  bg: "transparent",
  color: "#205A28",
  border: "#D1D5DB",
};

const STATUS_MAP: Record<string, BadgeConfig> = {
  CONNECTED: { label: "Connected", ...GREEN_SOLID, icon: CheckCircle2 },
  DISCONNECTED: { label: "Disconnected", ...RED_SOLID, icon: XCircle },
  INSUFFICIENT_PERMISSION: { label: "Limited Permission", ...RED_OUTLINE, icon: ShieldAlert },
  TOKEN_EXPIRED: { label: "Token Expired", ...RED_OUTLINE, icon: AlertTriangle },
  REAUTH_REQUIRED: { label: "Re-auth Required", ...RED_OUTLINE, icon: AlertTriangle },
  RATE_LIMITED: { label: "Rate Limited", ...RED_OUTLINE, icon: Clock },
  NEEDS_ISSUE: { label: "Needs Issue", ...RED_OUTLINE, icon: HelpCircle },
  PENDING_REVIEW: { label: "Pending Review", ...WHITE_OUTLINE, icon: Eye },
  APPROVED: { label: "Approved", ...GREEN_OUTLINE, icon: CheckCircle2 },
  POSTING: { label: "Posting", ...GREEN_OUTLINE, icon: Loader2 },
  POSTED: { label: "Posted to Jira", ...GREEN_SOLID, icon: CheckCircle2 },
  POST_FAILED: { label: "Post Failed", ...RED_OUTLINE, icon: XCircle },
  POST_UNCERTAIN: { label: "Post Uncertain", ...RED_OUTLINE, icon: AlertTriangle },
  MANUAL_REVIEW: { label: "Manual Review", ...RED_OUTLINE, icon: ShieldAlert },
  REJECTED: { label: "Rejected", ...RED_OUTLINE, icon: XCircle },
  WITHDRAWN: { label: "Withdrawn", ...WHITE_OUTLINE, icon: Clock },
  DRY_RUN_DONE: { label: "Dry Run Done", ...WHITE_OUTLINE, icon: CheckCircle2 },
  CONTENT_PURGED: { label: "Content Purged", ...WHITE_OUTLINE, icon: Trash2 },
  COMPLETED: { label: "Completed", ...GREEN_OUTLINE, icon: CheckCircle2 },
  FAILED: { label: "Failed", ...RED_OUTLINE, icon: XCircle },
};

export function StatusBadge({ status }: { status: string }) {
  const cfg = STATUS_MAP[status] ?? {
    label: status.replace(/_/g, " "),
    ...WHITE_OUTLINE,
    icon: Clock,
  };
  const Icon = cfg.icon;
  return (
    <span
      className="inline-flex shrink-0 items-center gap-1.5 rounded-full px-2.5 py-1 text-xs font-semibold whitespace-nowrap"
      style={{ background: cfg.bg, color: cfg.color, border: `1px solid ${cfg.border}` }}
    >
      <Icon className={`h-3.5 w-3.5 shrink-0 ${status === "POSTING" ? "animate-spin" : ""}`} aria-hidden="true" />
      <span>{cfg.label}</span>
    </span>
  );
}
