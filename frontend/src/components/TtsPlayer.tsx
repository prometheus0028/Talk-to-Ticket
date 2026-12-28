import { Pause, Play, Square, Volume2, VolumeX } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { useOptionalAuth } from "../hooks/useAuth";
import { useSpeechSynthesis } from "../hooks/useSpeechSynthesis";

function readCsrfCookie(): string | null {
  const match = document.cookie.match(/(?:^|; )ttt_csrf=([^;]*)/);
  return match ? decodeURIComponent(match[1]) : null;
}

/**
 * Read-only text-to-speech playback widget.
 * Uses Azure AI Speech Neural TTS when configured on the backend; falls back seamlessly to
 * built-in browser SpeechSynthesis. Never autoplays and never approves/posts to Jira.
 */
export function TtsPlayer({ text, label = "Read aloud" }: { text: string; label?: string }) {
  const auth = useOptionalAuth();
  const useAzure = auth?.modes?.tts_provider === "azure_speech";
  const tts = useSpeechSynthesis();

  const audioRef = useRef<HTMLAudioElement | null>(null);
  const blobUrlRef = useRef<string | null>(null);
  const [azureBusy, setAzureBusy] = useState(false);
  const [azurePlaying, setAzurePlaying] = useState(false);
  const [azurePaused, setAzurePaused] = useState(false);
  const [azureRate, setAzureRate] = useState(1);
  const [azureError, setAzureError] = useState<string | null>(null);

  useEffect(() => {
    return () => {
      audioRef.current?.pause();
      if (blobUrlRef.current) URL.revokeObjectURL(blobUrlRef.current);
    };
  }, []);

  useEffect(() => {
    if (audioRef.current) audioRef.current.playbackRate = azureRate;
  }, [azureRate]);

  const stopAzure = () => {
    if (audioRef.current) {
      audioRef.current.pause();
      audioRef.current.currentTime = 0;
    }
    setAzurePlaying(false);
    setAzurePaused(false);
  };

  const playAzure = async () => {
    if (!text.trim()) return;
    setAzureError(null);
    setAzureBusy(true);
    try {
      const headers: Record<string, string> = { "Content-Type": "application/json" };
      const csrf = readCsrfCookie();
      if (csrf) headers["X-CSRF-Token"] = csrf;
      const resp = await fetch("/api/v1/speech/tts", {
        method: "POST",
        credentials: "include",
        headers,
        body: JSON.stringify({ text: text.slice(0, 4000) }),
      });
      if (!resp.ok) {
        setAzureError("Speech service unavailable — using browser playback.");
        tts.speak(text);
        return;
      }
      const blob = await resp.blob();
      if (blobUrlRef.current) URL.revokeObjectURL(blobUrlRef.current);
      const url = URL.createObjectURL(blob);
      blobUrlRef.current = url;
      const audio = new Audio(url);
      audio.playbackRate = azureRate;
      audio.onended = () => {
        setAzurePlaying(false);
        setAzurePaused(false);
      };
      audioRef.current = audio;
      await audio.play();
      setAzurePlaying(true);
      setAzurePaused(false);
    } catch {
      setAzureError("Speech playback unavailable — please try again.");
    } finally {
      setAzureBusy(false);
    }
  };

  if (!useAzure && !tts.supported) {
    return (
      <div className="inline-flex max-w-full items-center gap-2 rounded-lg border border-[#D1D5DB] bg-transparent px-3 py-1.5 text-xs text-[var(--ink-secondary)]">
        <VolumeX className="h-3.5 w-3.5 shrink-0" aria-hidden="true" />
        <span className="break-words">Speech playback unavailable in this browser; full text remains readable.</span>
      </div>
    );
  }

  const isPlaying = useAzure ? azurePlaying : tts.speaking;
  const isPaused = useAzure ? azurePaused : tts.paused;
  const activeRate = useAzure ? azureRate : tts.rate;

  return (
    <div
      className="flex w-full flex-wrap items-center gap-2 rounded-lg border border-[#D1D5DB] bg-transparent px-3 py-2 text-xs"
      aria-label="Audio playback controls (read-only)"
    >
      <div className="flex items-center gap-1.5 text-[#205A28]">
        <Volume2 className="h-4 w-4 shrink-0" aria-hidden="true" />
        <span className="font-semibold text-[var(--ink-primary)] whitespace-nowrap">{label}</span>
      </div>

      {!isPlaying ? (
        <button
          type="button"
          className="btn-secondary !px-2.5 !py-1 !text-xs"
          onClick={() => (useAzure ? void playAzure() : tts.speak(text))}
          disabled={!text.trim() || azureBusy}
          aria-label={`${label}: play`}
        >
          <Play className="h-3 w-3" aria-hidden="true" />
          {azureBusy ? "Loading..." : "Play"}
        </button>
      ) : (
        <>
          <button
            type="button"
            className="btn-secondary !px-2.5 !py-1 !text-xs"
            onClick={() => {
              if (useAzure) {
                if (!audioRef.current) return;
                if (azurePaused) {
                  void audioRef.current.play();
                  setAzurePaused(false);
                } else {
                  audioRef.current.pause();
                  setAzurePaused(true);
                }
              } else if (tts.paused) {
                tts.resume();
              } else {
                tts.pause();
              }
            }}
            aria-label={isPaused ? "Resume playback" : "Pause playback"}
          >
            {isPaused ? <Play className="h-3 w-3" aria-hidden="true" /> : <Pause className="h-3 w-3" aria-hidden="true" />}
            {isPaused ? "Resume" : "Pause"}
          </button>
          <button
            type="button"
            className="btn-danger !px-2.5 !py-1 !text-xs"
            onClick={() => (useAzure ? stopAzure() : tts.stop())}
            aria-label="Stop playback"
          >
            <Square className="h-3 w-3" aria-hidden="true" />
            Stop
          </button>
        </>
      )}

      <label className="inline-flex items-center gap-1">
        <span className="sr-only">Playback speed</span>
        <select
          className="rounded-md border border-[var(--border-strong)] bg-white px-2 py-1 text-xs text-[var(--ink-primary)]"
          value={activeRate}
          onChange={(e) => {
            const val = Number(e.target.value);
            if (useAzure) setAzureRate(val);
            else tts.setRate(val);
          }}
          aria-label="Playback speed"
        >
          <option value={0.75}>0.75x</option>
          <option value={1}>1.0x</option>
          <option value={1.25}>1.25x</option>
          <option value={1.5}>1.5x</option>
        </select>
      </label>

      {!useAzure && tts.voices.length > 0 && (
        <label className="min-w-0 flex-1">
          <span className="sr-only">Voice</span>
          <select
            className="w-full min-w-[120px] max-w-full truncate rounded-md border border-[var(--border-strong)] bg-white px-2 py-1 text-xs text-[var(--ink-primary)]"
            value={tts.selectedVoiceURI}
            onChange={(e) => tts.setSelectedVoiceURI(e.target.value)}
            aria-label="Speech voice"
          >
            {tts.voices.map((v) => (
              <option key={v.voiceURI} value={v.voiceURI}>
                {v.name} ({v.lang})
              </option>
            ))}
          </select>
        </label>
      )}

      {azureError && <span className="w-full text-[11px] text-[#C72B32]">{azureError}</span>}
    </div>
  );
}
