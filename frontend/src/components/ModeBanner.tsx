import { FlaskConical, Info } from "lucide-react";
import type { ModeStatus } from "../services/types";

export function ModeBanner({ modes }: { modes: ModeStatus | null }) {
  if (!modes) return null;
  const mockParts: string[] = [];
  if (modes.jira_is_mock) mockParts.push("Jira (MOCK Sandbox)");
  if (modes.llm_is_mock) mockParts.push("AI Extraction (MOCK Rule Engine)");
  if (mockParts.length === 0) return null;

  return (
    <div
      role="status"
      aria-live="polite"
      className="flex flex-wrap items-center justify-between gap-3 border-b border-[#C72B32] bg-[#C72B32] px-5 py-2.5 text-xs text-white"
    >
      <div className="flex min-w-0 items-center gap-2">
        <FlaskConical className="h-4 w-4 shrink-0" aria-hidden="true" />
        <span className="break-words">
          <strong>Preview / Mock Mode:</strong> Running {mockParts.join(" · ")}. Jira writes are simulated until a
          live Jira connection is configured.
        </span>
      </div>
      <span className="inline-flex shrink-0 items-center gap-1 font-semibold whitespace-nowrap">
        <Info className="h-3.5 w-3.5" aria-hidden="true" />
        DB: {modes.database_dialect.toUpperCase()}
      </span>
    </div>
  );
}
