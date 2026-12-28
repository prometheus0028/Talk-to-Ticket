import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { ConfidenceBadge } from "../components/ConfidenceBadge";
import { ConfirmDialog } from "../components/ConfirmDialog";
import { ModeBanner } from "../components/ModeBanner";
import { StatusBadge } from "../components/StatusBadge";
import { TtsPlayer } from "../components/TtsPlayer";

describe("Talk to Ticket UI safety invariants", () => {
  it("renders status badges with explicit readable text (never color-only)", () => {
    render(<StatusBadge status="POST_UNCERTAIN" />);
    expect(screen.getByText("Post Uncertain")).toBeInTheDocument();
  });

  it("displays explicit mock-mode transparency banner", () => {
    render(
      <ModeBanner
        modes={{
          jira_mode: "mock",
          jira_is_mock: true,
          llm_provider: "mock",
          llm_is_mock: true,
          transcription_provider: "mock",
          transcription_is_mock: true,
          worker_mode: "durable_db",
          database_dialect: "sqlite",
          ocr_enabled: false,
          oauth_configured: false,
          service_account_configured: false,
          max_upload_mb: 25,
          max_pdf_pages: 100,
          max_audio_seconds: 3600,
          allow_self_approval: false,
          free_plan_notes: [],
        }}
      />
    );
    expect(screen.getByRole("status")).toHaveTextContent(/Mock/i);
    expect(screen.getByRole("status")).toHaveTextContent(/MOCK Sandbox/i);
  });

  it("renders graceful unavailable fallback when SpeechSynthesis is missing", () => {
    render(<TtsPlayer text="Sensitive meeting summary" />);
    expect(
      screen.getByText(/Speech playback unavailable in this browser/i)
    ).toBeInTheDocument();
  });

  it("renders accessible confirmation dialog and triggers confirm/cancel handlers", () => {
    const onConfirm = vi.fn();
    const onOpenChange = vi.fn();
    render(
      <ConfirmDialog
        open
        onOpenChange={onOpenChange}
        title="Post Approved Comment to Jira?"
        description="Confirm live comment write."
        confirmLabel="Post to Jira Now"
        details={[{ label: "Target Ticket", value: "TTT-1" }]}
        onConfirm={onConfirm}
      />
    );
    expect(screen.getByRole("dialog")).toBeInTheDocument();
    expect(screen.getByText("TTT-1")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Post to Jira Now" }));
    expect(onConfirm).toHaveBeenCalledTimes(1);
    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
    expect(onOpenChange).toHaveBeenCalledWith(false);
  });

  it("renders confidence band and optional score clearly", () => {
    render(<ConfidenceBadge band="high" score={95.5} />);
    expect(screen.getByText(/High confidence · 95\.5/)).toBeInTheDocument();
  });
});
