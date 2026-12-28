import { useQuery } from "@tanstack/react-query";
import {
  ArrowDown,
  ArrowUp,
  FileUp,
  Mic,
  RefreshCw,
  Type,
  UploadCloud,
  X,
} from "lucide-react";
import { useCallback, useState, type DragEvent, type FormEvent } from "react";
import { useNavigate } from "react-router-dom";
import { useAuth } from "../hooks/useAuth";
import { useSpeechRecognition } from "../hooks/useSpeechRecognition";
import { api, ApiClientError } from "../services/api";

type InputMode = "mom_upload" | "transcript_upload" | "transcript_paste";

export function NewMeetingPage() {
  const { user, modes } = useAuth();
  const navigate = useNavigate();
  const projects = user?.authorized_project_keys ?? ["DEMO"];

  const [title, setTitle] = useState("");
  const [projectKey, setProjectKey] = useState(projects[0] ?? "DEMO");
  const [inputMode, setInputMode] = useState<InputMode>("mom_upload");
  const [selectedFiles, setSelectedFiles] = useState<File[]>([]);
  const [isDragging, setIsDragging] = useState(false);
  const [pastedText, setPastedText] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [syncBusy, setSyncBusy] = useState<string | null>(null);
  const [syncMsg, setSyncMsg] = useState<{ kind: "ok" | "err"; text: string } | null>(null);

  const appendDictated = useCallback((chunk: string) => {
    setPastedText((prev) => (prev.trim() ? `${prev.trimEnd()}\n${chunk}` : chunk));
  }, []);
  const dictation = useSpeechRecognition(appendDictated);

  const addFiles = (incoming: FileList | File[] | null) => {
    if (!incoming) return;
    const list = Array.from(incoming);
    if (list.length === 0) return;
    setSelectedFiles((prev) => {
      const seen = new Set(prev.map((f) => `${f.name}:${f.size}:${f.lastModified}`));
      const next = [...prev];
      for (const f of list) {
        const key = `${f.name}:${f.size}:${f.lastModified}`;
        if (!seen.has(key)) {
          seen.add(key);
          next.push(f);
        }
      }
      return next;
    });
  };

  const moveFile = (index: number, delta: -1 | 1) => {
    setSelectedFiles((prev) => {
      const target = index + delta;
      if (target < 0 || target >= prev.length) return prev;
      const copy = [...prev];
      const [item] = copy.splice(index, 1);
      copy.splice(target, 0, item);
      return copy;
    });
  };

  const removeFile = (index: number) => {
    setSelectedFiles((prev) => prev.filter((_, i) => i !== index));
  };

  const handleDrop = (e: DragEvent<HTMLLabelElement>) => {
    e.preventDefault();
    setIsDragging(false);
    addFiles(e.dataTransfer.files);
  };

  const canAutoSync = user && ["team_lead", "project_admin"].includes(user.role);
  const captureStatusQuery = useQuery({
    queryKey: ["meeting-capture-status"],
    queryFn: api.getMeetingCaptureStatus,
  });

  const handleSyncProvider = async (provider: "teams" | "zoom" | "google_meet") => {
    setSyncBusy(provider);
    setSyncMsg(null);
    try {
      const res = await api.syncExternalMeetings({
        provider,
        project_key: projectKey,
        lookback_days: 7,
        limit: 10,
      });
      setSyncMsg({
        kind: "ok",
        text: `Synced ${res.imported} new meeting(s) from ${provider.replace("_", " ")} (${res.skipped_duplicates} already imported).`,
      });
      if (res.meetings.length === 1) {
        navigate(`/meetings/${res.meetings[0].id}`);
      }
    } catch (err) {
      setSyncMsg({
        kind: "err",
        text: err instanceof ApiClientError ? err.body.message : "Failed to sync external meetings.",
      });
    } finally {
      setSyncBusy(null);
    }
  };

  const handleSubmit = async (e: FormEvent) => {
    e.preventDefault();
    setError(null);
    if (!title.trim()) {
      setError("Enter a meeting title.");
      return;
    }
    setBusy(true);
    try {
      const meeting = await api.createMeeting({
        title: title.trim(),
        project_key: projectKey,
        source_type: inputMode,
        timezone: Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC",
      });
      if (inputMode === "mom_upload" || inputMode === "transcript_upload") {
        if (selectedFiles.length > 0) {
          const kind = inputMode === "mom_upload" ? "mom" : "transcript";
          for (const file of selectedFiles) {
            await api.uploadMeetingFile(meeting.id, file, kind);
          }
          await api.parseMeetingFiles(meeting.id);
        }
      } else if (inputMode === "transcript_paste" && pastedText.trim()) {
        await api.updateTranscript(meeting.id, pastedText.trim(), "paste");
      }
      navigate(`/meetings/${meeting.id}`);
    } catch (err) {
      setError(err instanceof ApiClientError ? `${err.body.message}${err.body.next_action ? ` (${err.body.next_action})` : ""}` : "Failed to create meeting.");
    } finally {
      setBusy(false);
    }
  };

  const modeCards: Array<{ id: InputMode; title: string; desc: string; icon: typeof FileUp }> = [
    { id: "mom_upload", title: "Upload MoM", desc: "DOCX, text PDF, or TXT with tables", icon: FileUp },
    { id: "transcript_upload", title: "Upload Transcript", desc: "TXT, DOCX, PDF, VTT, or SRT", icon: UploadCloud },
    { id: "transcript_paste", title: "Paste Text", desc: "Speaker-labeled notes or raw transcript", icon: Type },
  ];

  return (
    <form onSubmit={handleSubmit} className="mx-auto max-w-4xl space-y-6">
      <div>
        <h1 className="text-2xl font-semibold">New Meeting</h1>
        <p className="text-sm text-[var(--ink-secondary)]">
          Upload a document or paste meeting notes to extract Jira updates.
        </p>
      </div>

      {error && (
        <div role="alert" className="rounded-lg border border-[var(--danger-border)] bg-[var(--danger-bg)] p-3 text-sm text-[var(--danger)]">
          {error}
        </div>
      )}

      <div className="card-surface grid gap-4 p-5 sm:grid-cols-3">
        <label className="sm:col-span-2">
          <span className="mb-1 block text-xs font-medium text-[var(--ink-secondary)]">Meeting title</span>
          <input
            className="input-field"
            placeholder="e.g., Weekly Platform & Release Sync"
            value={title}
            onChange={(e) => setTitle(e.target.value)}
            required
          />
        </label>
        <label>
          <span className="mb-1 block text-xs font-medium text-[var(--ink-secondary)]">Target Jira project</span>
          <select className="input-field" value={projectKey} onChange={(e) => setProjectKey(e.target.value)}>
            {projects.map((p) => (
              <option key={p} value={p}>
                {p}
              </option>
            ))}
          </select>
        </label>
      </div>

      <fieldset className="space-y-3">
        <legend className="text-sm font-semibold">Choose input source</legend>
        <div className="grid gap-3 sm:grid-cols-3">
          {modeCards.map((c) => {
            const Icon = c.icon;
            const active = inputMode === c.id;
            return (
              <button
                key={c.id}
                type="button"
                onClick={() => {
                  setInputMode(c.id);
                  setSelectedFiles([]);
                }}
                className={`card-surface flex flex-col items-start gap-2 p-4 text-left transition-colors ${
                  active ? "border-[#205A28] bg-transparent ring-1 ring-[#205A28]" : "hover:border-[#205A28]"
                }`}
              >
                <Icon className={`h-5 w-5 ${active ? "text-[var(--accent)]" : "text-[var(--ink-secondary)]"}`} aria-hidden="true" />
                <span className="text-sm font-semibold">{c.title}</span>
                <span className="text-xs text-[var(--ink-secondary)]">{c.desc}</span>
              </button>
            );
          })}
        </div>
      </fieldset>

      <div className="card-surface p-5">
        {(inputMode === "mom_upload" || inputMode === "transcript_upload") && (
          <div className="space-y-3">
            <label
              onDragOver={(e) => {
                e.preventDefault();
                setIsDragging(true);
              }}
              onDragLeave={() => setIsDragging(false)}
              onDrop={handleDrop}
              className={`flex cursor-pointer flex-col items-center justify-center rounded-xl border-2 border-dashed px-6 py-10 text-center transition-colors ${
                isDragging
                  ? "border-[#205A28] bg-transparent ring-2 ring-[#205A28]/30"
                  : "border-[#D1D5DB] bg-transparent hover:border-[#205A28]"
              }`}
            >
              <FileUp className="mb-2 h-8 w-8 text-[var(--accent)]" aria-hidden="true" />
              <span className="text-sm font-semibold">
                {selectedFiles.length > 0
                  ? `${selectedFiles.length} file(s) selected — drop or click to add more`
                  : `Drag & drop or click to select ${inputMode === "mom_upload" ? "MoM document(s)" : "transcript file(s)"}`}
              </span>
              <span className="mt-1 text-xs text-[var(--ink-muted)]">
                .docx, .pdf, .txt, .md, .vtt, .srt · Max {modes?.max_upload_mb ?? 25} MB per file
              </span>
              <input
                type="file"
                multiple
                className="sr-only"
                accept=".docx,.pdf,.txt,.md,.vtt,.srt"
                onChange={(e) => {
                  addFiles(e.target.files);
                  e.target.value = "";
                }}
              />
            </label>

            {selectedFiles.length > 0 && (
              <ul className="space-y-2" aria-label="Selected files in upload order">
                {selectedFiles.map((file, idx) => (
                  <li
                    key={`${file.name}:${file.size}:${file.lastModified}`}
                    className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-[#D1D5DB] bg-transparent px-3.5 py-2 text-xs"
                  >
                    <div className="min-w-0 flex-1">
                      <span className="mr-2 font-mono text-[11px] font-semibold text-[#205A28]">
                        #{idx + 1}
                      </span>
                      <span className="font-medium text-[var(--ink-primary)]">{file.name}</span>
                      <span className="ml-2 text-[var(--ink-muted)]">
                        ({(file.size / 1024).toFixed(1)} KB)
                      </span>
                    </div>
                    <div className="flex shrink-0 items-center gap-1">
                      <button
                        type="button"
                        aria-label={`Move ${file.name} up`}
                        disabled={idx === 0}
                        className="rounded border border-[#D1D5DB] p-1 hover:border-[#205A28] disabled:opacity-30"
                        onClick={() => moveFile(idx, -1)}
                      >
                        <ArrowUp className="h-3 w-3" aria-hidden="true" />
                      </button>
                      <button
                        type="button"
                        aria-label={`Move ${file.name} down`}
                        disabled={idx === selectedFiles.length - 1}
                        className="rounded border border-[#D1D5DB] p-1 hover:border-[#205A28] disabled:opacity-30"
                        onClick={() => moveFile(idx, 1)}
                      >
                        <ArrowDown className="h-3 w-3" aria-hidden="true" />
                      </button>
                      <button
                        type="button"
                        aria-label={`Remove ${file.name}`}
                        className="rounded border border-[#D1D5DB] p-1 text-[#C72B32] hover:bg-[#C72B32] hover:text-white"
                        onClick={() => removeFile(idx)}
                      >
                        <X className="h-3 w-3" aria-hidden="true" />
                      </button>
                    </div>
                  </li>
                ))}
              </ul>
            )}
          </div>
        )}

        {inputMode === "transcript_paste" && (
          <div className="space-y-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <label htmlFor="transcript-paste-box" className="text-sm font-semibold">
                Paste meeting transcript or notes
              </label>
              <div className="flex items-center gap-2">
                {dictation.supported ? (
                  <button
                    type="button"
                    onClick={() => (dictation.listening ? dictation.stop() : dictation.start())}
                    className={dictation.listening ? "btn-danger !py-1.5 !text-xs" : "btn-secondary !py-1.5 !text-xs"}
                  >
                    <Mic className={`h-3.5 w-3.5 ${dictation.listening ? "animate-pulse" : ""}`} aria-hidden="true" />
                    {dictation.listening ? "Stop Dictation" : "Live Dictation"}
                  </button>
                ) : (
                  <span className="text-[11px] text-[var(--ink-muted)]">
                    Live dictation unavailable in this browser
                  </span>
                )}
              </div>
            </div>
            {dictation.error && (
              <div role="alert" className="rounded-lg border border-[#D1D5DB] px-3 py-2 text-xs text-[#C72B32]">
                {dictation.error}
              </div>
            )}
            {dictation.listening && (
              <div
                role="status"
                className="rounded-lg border border-[#D1D5DB] px-3 py-2 text-xs text-[#205A28]"
              >
                <strong>Listening...</strong>{" "}
                <span className="italic text-[var(--ink-secondary)]">
                  {dictation.interimText || "Speak clearly to append text below."}
                </span>
              </div>
            )}
            <textarea
              id="transcript-paste-box"
              className="input-field min-h-[220px] font-mono text-xs"
              placeholder={"Priya Nair (00:01:05): I will fix PROJ-101 invoice export timeout by tomorrow.\nAnkit Verma (00:02:18): PROJ-102 is blocked waiting on staging approval."}
              value={pastedText}
              onChange={(e) => setPastedText(e.target.value)}
            />
          </div>
        )}
      </div>

      <div className="flex justify-end gap-3">
        <button type="button" onClick={() => navigate("/meetings")} className="btn-secondary">
          Cancel
        </button>
        <button type="submit" disabled={busy} className="btn-primary">
          {busy ? "Creating & Parsing..." : "Create Meeting & Preview"}
        </button>
      </div>

      {/* Optional Auto-Capture Integrations (Teams / Zoom / Google Meet) */}
      <section className="card-surface space-y-3 p-5">
        <div>
          <h2 className="text-sm font-semibold">Import from Teams, Zoom, or Google Meet</h2>
          <p className="mt-0.5 text-xs text-[var(--ink-secondary)]">
            Import transcripts directly from connected meeting providers.
          </p>
        </div>
        {syncMsg && (
          <div
            role={syncMsg.kind === "err" ? "alert" : "status"}
            className={`rounded-lg border border-[#D1D5DB] bg-transparent px-3 py-2 text-xs font-medium ${
              syncMsg.kind === "ok" ? "text-[#205A28]" : "text-[#C72B32]"
            }`}
          >
            {syncMsg.text}
          </div>
        )}
        <div className="grid gap-3 sm:grid-cols-3">
          {(captureStatusQuery.data?.providers ?? []).map((p) => (
            <div
              key={p.provider}
              className="flex flex-col justify-between gap-3 rounded-lg border border-[#D1D5DB] bg-transparent p-3.5"
            >
              <div className="space-y-1">
                <div className="flex items-center justify-between gap-2">
                  <span className="text-xs font-semibold">{p.display_name}</span>
                  <span
                    className={`rounded-full border border-[#D1D5DB] bg-transparent px-2 py-0.5 text-[10px] font-semibold ${
                      p.configured ? "text-[#205A28]" : "text-[var(--ink-muted)]"
                    }`}
                  >
                    {p.configured ? "Ready" : "Not configured"}
                  </span>
                </div>
                <p className="text-[11px] leading-relaxed text-[var(--ink-secondary)]">{p.setup_hint}</p>
              </div>
              <button
                type="button"
                className="btn-secondary !py-1.5 !text-xs"
                disabled={!p.configured || !canAutoSync || syncBusy !== null}
                onClick={() => void handleSyncProvider(p.provider)}
              >
                <RefreshCw className={`h-3 w-3 ${syncBusy === p.provider ? "animate-spin" : ""}`} aria-hidden="true" />
                {syncBusy === p.provider ? "Syncing..." : canAutoSync ? "Sync Now" : "Lead/Admin Only"}
              </button>
            </div>
          ))}
        </div>
      </section>
    </form>
  );
}
