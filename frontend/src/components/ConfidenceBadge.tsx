import { AlertTriangle, CheckCircle2, HelpCircle } from "lucide-react";

const BAND_CONFIG: Record<string, { label: string; colorClass: string; icon: typeof CheckCircle2 }> = {
  high: {
    label: "High confidence",
    colorClass: "text-[#205A28]",
    icon: CheckCircle2,
  },
  medium: {
    label: "Medium confidence",
    colorClass: "text-[var(--ink-primary)]",
    icon: HelpCircle,
  },
  low: {
    label: "Low confidence",
    colorClass: "text-[#C72B32]",
    icon: AlertTriangle,
  },
  uncalibrated: {
    label: "No match signal",
    colorClass: "text-[#C72B32]",
    icon: AlertTriangle,
  },
};

export function ConfidenceBadge({
  band,
  score,
}: {
  band: string | null | undefined;
  score?: number | null;
}) {
  if (!band) return null;
  const key = band.toLowerCase();
  const cfg = BAND_CONFIG[key] ?? {
    label: band.replace(/_/g, " "),
    colorClass: "text-[var(--ink-secondary)]",
    icon: HelpCircle,
  };
  const Icon = cfg.icon;
  const formattedScore =
    typeof score === "number" && Number.isFinite(score)
      ? ` · ${Number.isInteger(score) ? score : score.toFixed(1)}`
      : "";

  return (
    <span
      className={`inline-flex shrink-0 items-center gap-1 rounded-full border border-[#D1D5DB] bg-transparent px-2 py-0.5 text-[11px] font-semibold whitespace-nowrap ${cfg.colorClass}`}
      title="Issue match confidence derived from exact-key, BM25, label, and component signals"
    >
      <Icon className="h-3 w-3 shrink-0" aria-hidden="true" />
      <span>
        {cfg.label}
        {formattedScore}
      </span>
    </span>
  );
}
