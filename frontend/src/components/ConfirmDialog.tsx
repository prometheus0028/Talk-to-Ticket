import * as Dialog from "@radix-ui/react-dialog";
import { AlertTriangle, ShieldCheck, X } from "lucide-react";
import type { ReactNode } from "react";

export interface ConfirmDialogDetail {
  label: string;
  value: string;
}

interface ConfirmDialogProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  title: string;
  description: string;
  confirmLabel: string;
  cancelLabel?: string;
  tone?: "primary" | "danger";
  details?: ConfirmDialogDetail[];
  busy?: boolean;
  onConfirm: () => void;
  children?: ReactNode;
}

/**
 * Accessible Radix confirmation modal styled in Green (#205A28), Red (#C72B32), and White (#FFFFFF).
 * Replaces native browser window.confirm() for posting, approving, rejecting, purging, and disconnecting.
 */
export function ConfirmDialog({
  open,
  onOpenChange,
  title,
  description,
  confirmLabel,
  cancelLabel = "Cancel",
  tone = "primary",
  details = [],
  busy = false,
  onConfirm,
  children,
}: ConfirmDialogProps) {
  const isDanger = tone === "danger";
  const Icon = isDanger ? AlertTriangle : ShieldCheck;

  return (
    <Dialog.Root open={open} onOpenChange={onOpenChange}>
      <Dialog.Portal>
        <Dialog.Overlay className="fixed inset-0 z-50 bg-black/40 backdrop-blur-[1px]" />
        <Dialog.Content
          className="fixed top-1/2 left-1/2 z-50 w-[calc(100vw-2rem)] max-w-md -translate-x-1/2 -translate-y-1/2 rounded-2xl border border-[var(--border-subtle)] bg-white p-6 shadow-2xl focus:outline-none"
          style={{ maxHeight: "calc(100vh - 3rem)", overflowY: "auto" }}
        >
          <div className="flex items-start justify-between gap-3">
            <div className="flex items-start gap-3 min-w-0">
              <div
                className={`flex h-10 w-10 shrink-0 items-center justify-center rounded-xl border border-[#D1D5DB] bg-transparent ${
                  isDanger ? "text-[#C72B32]" : "text-[#205A28]"
                }`}
              >
                <Icon className="h-5 w-5" aria-hidden="true" />
              </div>
              <div className="min-w-0">
                <Dialog.Title className="text-base font-semibold leading-snug text-[var(--ink-primary)]">
                  {title}
                </Dialog.Title>
                <Dialog.Description className="mt-1.5 text-sm leading-relaxed text-[var(--ink-secondary)]">
                  {description}
                </Dialog.Description>
              </div>
            </div>
            <Dialog.Close
              aria-label="Close dialog"
              className="shrink-0 rounded-lg p-1.5 text-[var(--ink-muted)] hover:bg-[var(--bg-subtle)] hover:text-[var(--ink-primary)]"
            >
              <X className="h-4 w-4" aria-hidden="true" />
            </Dialog.Close>
          </div>

          {details.length > 0 && (
            <dl className="mt-4 space-y-2 rounded-xl border border-[#D1D5DB] bg-transparent p-3.5 text-xs">
              {details.map((d) => (
                <div key={d.label} className="flex items-start justify-between gap-3">
                  <dt className="shrink-0 font-medium text-[var(--ink-muted)]">{d.label}</dt>
                  <dd className="min-w-0 break-all text-right font-semibold text-[var(--ink-primary)]">{d.value}</dd>
                </div>
              ))}
            </dl>
          )}

          {children && <div className="mt-4">{children}</div>}

          <div className="mt-6 flex flex-wrap items-center justify-end gap-2.5 border-t border-[var(--border-subtle)] pt-4">
            <Dialog.Close asChild>
              <button type="button" className="btn-secondary" disabled={busy}>
                {cancelLabel}
              </button>
            </Dialog.Close>
            <button
              type="button"
              className={isDanger ? "btn-danger !bg-[#C72B32] !text-white !border-[#C72B32] hover:!bg-[#A32026]" : "btn-primary"}
              disabled={busy}
              onClick={onConfirm}
            >
              {busy ? "Working..." : confirmLabel}
            </button>
          </div>
        </Dialog.Content>
      </Dialog.Portal>
    </Dialog.Root>
  );
}
