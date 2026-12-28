import { FlaskConical } from "lucide-react";
import { useEffect, useState } from "react";
import { useNavigate, useSearchParams } from "react-router-dom";
import { useAuth } from "../hooks/useAuth";
import { api, ApiClientError } from "../services/api";

export function LoginPage() {
  const { enterDemo, modes } = useAuth();
  const navigate = useNavigate();
  const [searchParams] = useSearchParams();
  const [error, setError] = useState<string | null>(null);
  const [busyProvider, setBusyProvider] = useState<"atlassian" | "google" | "demo" | null>(null);

  useEffect(() => {
    const ssoError = searchParams.get("sso_error");
    if (ssoError) {
      setError(`Sign-in could not be completed (${ssoError}). Please try again.`);
    }
  }, [searchParams]);

  const busy = busyProvider !== null;

  const handleAtlassian = () => {
    setError(null);
    setBusyProvider("atlassian");
    void api
      .startAtlassianSso()
      .then((res) => {
        window.location.href = res.authorization_url;
      })
      .catch((err: unknown) => {
        setError(err instanceof ApiClientError ? err.body.message : "Could not start Atlassian sign-in.");
        setBusyProvider(null);
      });
  };

  const handleGoogle = () => {
    setError(null);
    setBusyProvider("google");
    void api
      .startGoogleSso()
      .then((res) => {
        window.location.href = res.authorization_url;
      })
      .catch((err: unknown) => {
        setError(err instanceof ApiClientError ? err.body.message : "Could not start Google sign-in.");
        setBusyProvider(null);
      });
  };

  const handleDemo = () => {
    setError(null);
    setBusyProvider("demo");
    void enterDemo()
      .then(() => {
        navigate("/");
      })
      .catch((err: unknown) => {
        setError(err instanceof ApiClientError ? err.body.message : "Could not enter demo mode.");
        setBusyProvider(null);
      });
  };

  return (
    <main className="flex min-h-screen items-center justify-center bg-[var(--bg-canvas)] p-4">
      <div className="w-full max-w-md">
        <div className="card-surface space-y-6 p-7">
          <div className="flex items-center gap-3">
            <div className="flex h-11 w-11 shrink-0 items-center justify-center rounded-xl bg-[#205A28] text-base font-bold text-white">
              TT
            </div>
            <div>
              <h1 className="text-xl font-semibold text-[var(--ink-primary)]">Talk to Ticket</h1>
              <p className="text-xs text-[var(--ink-secondary)]">
                Evidence-backed meeting updates for Jira
              </p>
            </div>
          </div>

          {error && (
            <div
              role="alert"
              className="rounded-lg border border-[#D1D5DB] bg-transparent px-3.5 py-2.5 text-xs font-medium text-[#C72B32]"
            >
              {error}
            </div>
          )}

          <div className="space-y-3">
            <button
              type="button"
              className="btn-secondary w-full !py-2.5 !text-sm"
              disabled={!modes?.oauth_configured || busy}
              onClick={handleAtlassian}
            >
              <span className="inline-flex h-4 w-4 shrink-0 items-center justify-center rounded-[3px] bg-white p-[1px]">
                <svg viewBox="0 0 24 24" className="h-3.5 w-3.5" aria-hidden="true" focusable="false">
                  <defs>
                    <linearGradient id="atlassian-sso-grad" x1="99.7%" y1="15.8%" x2="39.8%" y2="97.4%">
                      <stop offset="0%" stopColor="#0052CC" />
                      <stop offset="92.3%" stopColor="#2684FF" />
                    </linearGradient>
                  </defs>
                  <path
                    d="M7.12 11.084a.683.683 0 0 0-1.16.126L.075 22.974a.703.703 0 0 0 .63 1.018h8.19a.678.678 0 0 0 .63-.39c1.767-3.65.696-9.203-2.406-12.52z"
                    fill="url(#atlassian-sso-grad)"
                  />
                  <path
                    d="M11.434.386a15.515 15.515 0 0 0-.906 15.317l3.95 7.9a.703.703 0 0 0 .628.388h8.19a.703.703 0 0 0 .63-1.017L12.63.38a.664.664 0 0 0-1.196.006z"
                    fill="#2684FF"
                  />
                </svg>
              </span>
              <span>
                {busyProvider === "atlassian"
                  ? "Redirecting to Atlassian..."
                  : modes?.oauth_configured
                    ? "Sign in with Atlassian"
                    : "Sign in with Atlassian (Unavailable)"}
              </span>
            </button>

            <button
              type="button"
              className="btn-secondary w-full !py-2.5 !text-sm"
              disabled={!modes?.google_oauth_configured || busy}
              onClick={handleGoogle}
              title={
                modes?.google_oauth_configured
                  ? "Sign in with your verified Google account"
                  : "Set GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET on the server to enable Google sign-in"
              }
            >
              <span className="inline-flex h-4 w-4 shrink-0 items-center justify-center rounded-[3px] bg-white p-[1px]">
                <svg viewBox="0 0 24 24" className="h-3.5 w-3.5" aria-hidden="true" focusable="false">
                  <path
                    fill="#4285F4"
                    d="M23.52 12.273c0-.85-.076-1.668-.218-2.455H12v4.642h6.458a5.52 5.52 0 0 1-2.394 3.622v3.01h3.878c2.268-2.088 3.578-5.164 3.578-8.819z"
                  />
                  <path
                    fill="#34A853"
                    d="M12 24c3.24 0 5.956-1.074 7.942-2.908l-3.878-3.01c-1.074.72-2.449 1.145-4.064 1.145-3.125 0-5.771-2.111-6.715-4.948H1.276v3.109A11.997 11.997 0 0 0 12 24z"
                  />
                  <path
                    fill="#FBBC05"
                    d="M5.285 14.279A7.196 7.196 0 0 1 4.91 12c0-.79.136-1.559.375-2.279V6.612H1.276A11.997 11.997 0 0 0 0 12c0 1.936.464 3.768 1.276 5.388l4.009-3.109z"
                  />
                  <path
                    fill="#EA4335"
                    d="M12 4.773c1.762 0 3.344.605 4.587 1.794l3.442-3.442C17.951 1.19 15.235 0 12 0A11.997 11.997 0 0 0 1.276 6.612l4.009 3.109C6.229 6.884 8.875 4.773 12 4.773z"
                  />
                </svg>
              </span>
              <span>
                {busyProvider === "google"
                  ? "Redirecting to Google..."
                  : modes?.google_oauth_configured
                    ? "Sign in with Google"
                    : "Sign in with Google (Not configured)"}
              </span>
            </button>

            {modes?.demo_login_enabled && (
              <div className="border-t border-[#D1D5DB] pt-3">
                <button
                  type="button"
                  disabled={busy}
                  className="btn-secondary w-full !py-2.5 !text-sm"
                  onClick={handleDemo}
                >
                  <FlaskConical className="h-4 w-4 shrink-0 text-[#C72B32]" aria-hidden="true" />
                  <span>{busyProvider === "demo" ? "Loading demo workspace..." : "Enter Mock / Demo Mode"}</span>
                </button>
              </div>
            )}
          </div>
        </div>
      </div>
    </main>
  );
}
