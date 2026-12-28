import { useCallback, useEffect, useRef, useState } from "react";

interface SpeechRecognitionResultEventLike {
  resultIndex: number;
  results: ArrayLike<{
    isFinal: boolean;
    0: { transcript: string };
  }>;
}

interface SpeechRecognitionErrorEventLike {
  error: string;
}

interface SpeechRecognitionLike {
  continuous: boolean;
  interimResults: boolean;
  lang: string;
  onresult: ((ev: SpeechRecognitionResultEventLike) => void) | null;
  onerror: ((ev: SpeechRecognitionErrorEventLike) => void) | null;
  onend: (() => void) | null;
  start: () => void;
  stop: () => void;
}

type SpeechRecognitionCtor = new () => SpeechRecognitionLike;

function getSpeechRecognitionCtor(): SpeechRecognitionCtor | null {
  if (typeof window === "undefined") return null;
  const win = window as unknown as {
    SpeechRecognition?: SpeechRecognitionCtor;
    webkitSpeechRecognition?: SpeechRecognitionCtor;
  };
  return win.SpeechRecognition ?? win.webkitSpeechRecognition ?? null;
}

export function useSpeechRecognition(onFinalText: (text: string) => void) {
  const ctor = getSpeechRecognitionCtor();
  const supported = ctor !== null;
  const recRef = useRef<SpeechRecognitionLike | null>(null);
  const onFinalRef = useRef(onFinalText);
  const [listening, setListening] = useState(false);
  const [interimText, setInterimText] = useState("");
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    onFinalRef.current = onFinalText;
  }, [onFinalText]);

  const stop = useCallback(() => {
    try {
      recRef.current?.stop();
    } catch {
      // Ignore already-stopped instance.
    }
    recRef.current = null;
    setListening(false);
    setInterimText("");
  }, []);

  const start = useCallback(() => {
    setError(null);
    const Ctor = getSpeechRecognitionCtor();
    if (!Ctor) {
      setError("Live browser dictation is unavailable in this browser. Paste or upload a transcript instead.");
      return;
    }
    try {
      const rec = new Ctor();
      rec.continuous = true;
      rec.interimResults = true;
      rec.lang = navigator.language || "en-US";
      rec.onresult = (ev) => {
        let interim = "";
        let finalized = "";
        for (let i = ev.resultIndex; i < ev.results.length; i += 1) {
          const res = ev.results[i];
          const text = res[0]?.transcript ?? "";
          if (res.isFinal) {
            finalized += `${text.trim()} `;
          } else {
            interim += text;
          }
        }
        setInterimText(interim.trim());
        if (finalized.trim()) {
          onFinalRef.current(finalized.trim());
        }
      };
      rec.onerror = (ev) => {
        setError(
          ev.error === "not-allowed"
            ? "Microphone permission was denied for dictation."
            : `Dictation error: ${ev.error}.`
        );
        setListening(false);
        setInterimText("");
      };
      rec.onend = () => {
        setListening(false);
        setInterimText("");
      };
      recRef.current = rec;
      rec.start();
      setListening(true);
    } catch {
      setError("Could not start live dictation. Try pasting or uploading a transcript instead.");
      setListening(false);
    }
  }, []);

  useEffect(() => () => stop(), [stop]);

  return { supported, listening, interimText, error, start, stop };
}
