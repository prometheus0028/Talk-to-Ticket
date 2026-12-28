import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { AlertTriangle, ArrowRight, FileText, MessageSquarePlus, Search } from "lucide-react";
import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { StatusBadge } from "../components/StatusBadge";
import { api } from "../services/api";

const PAGE_SIZE = 20;

export function MeetingsPage() {
  const [search, setSearch] = useState("");
  const [debouncedSearch, setDebouncedSearch] = useState("");
  const [page, setPage] = useState(0);

  useEffect(() => {
    const timer = window.setTimeout(() => {
      setDebouncedSearch(search.trim());
      setPage(0);
    }, 250);
    return () => window.clearTimeout(timer);
  }, [search]);

  const { data, isLoading } = useQuery({
    queryKey: ["meetings", debouncedSearch, page],
    queryFn: ({ signal }) =>
      api.listMeetings(debouncedSearch || undefined, {
        offset: page * PAGE_SIZE,
        limit: PAGE_SIZE,
        signal,
      }),
    placeholderData: keepPreviousData,
  });

  const hasPrev = page > 0;
  const hasNext = (data?.length ?? 0) === PAGE_SIZE;

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div>
          <h1 className="text-2xl font-semibold">Meetings</h1>
          <p className="text-sm text-[var(--ink-secondary)]">
            Meetings across your authorized Jira projects.
          </p>
        </div>
        <Link to="/meetings/new" className="btn-primary">
          <MessageSquarePlus className="h-4 w-4" aria-hidden="true" />
          New Meeting
        </Link>
      </div>

      <div className="relative max-w-md">
        <Search
          className="pointer-events-none absolute top-1/2 left-3.5 h-4 w-4 -translate-y-1/2 text-[var(--ink-muted)]"
          aria-hidden="true"
        />
        <input
          type="search"
          className="input-field pl-10 pr-3.5"
          placeholder="Search meetings..."
          aria-label="Search meetings"
          value={search}
          onChange={(e) => setSearch(e.target.value)}
        />
      </div>

      {isLoading ? (
        <div className="space-y-2">
          {Array.from({ length: 3 }).map((_, idx) => (
            <div key={idx} className="h-16 animate-pulse rounded-xl bg-[var(--bg-subtle)]" />
          ))}
        </div>
      ) : !data || data.length === 0 ? (
        <div className="card-surface p-8 text-center text-sm text-[var(--ink-secondary)]">
          No matching meetings found.
        </div>
      ) : (
        <div className="space-y-3">
          {data.map((m) => (
            <Link
              key={m.id}
              to={`/meetings/${m.id}`}
              className="card-surface flex flex-wrap items-center justify-between gap-3 p-4 transition-colors hover:border-[var(--accent)]"
            >
              <div className="flex items-start gap-3">
                <div className="rounded-lg border border-[#D1D5DB] bg-transparent p-2 text-[var(--accent)]">
                  <FileText className="h-5 w-5" aria-hidden="true" />
                </div>
                <div>
                  <div className="flex flex-wrap items-center gap-2 font-semibold">
                    <span>{m.title}</span>
                    {m.is_demo && (
                      <span className="rounded border border-[#D1D5DB] bg-transparent px-1.5 py-0.5 text-[10px] font-semibold text-[#C72B32]">
                        DEMO
                      </span>
                    )}
                    {m.duplicate_meeting_ids.length > 0 && (
                      <span className="inline-flex items-center gap-1 rounded border border-[#D1D5DB] bg-transparent px-1.5 py-0.5 text-[10px] font-medium text-[#C72B32]">
                        <AlertTriangle className="h-3 w-3" aria-hidden="true" />
                        Possible duplicate
                      </span>
                    )}
                  </div>
                  <div className="mt-0.5 text-xs text-[var(--ink-muted)]">
                    Project: {m.project_key} · {m.source_type.replace(/_/g, " ")} · {m.file_count} file(s)
                  </div>
                </div>
              </div>
              <div className="flex items-center gap-3">
                {m.latest_run_state && <StatusBadge status={m.latest_run_state} />}
                <ArrowRight className="h-4 w-4 text-[var(--ink-muted)]" aria-hidden="true" />
              </div>
            </Link>
          ))}
        </div>
      )}

      {(hasPrev || hasNext) && (
        <div className="flex items-center justify-between gap-3 pt-1 text-xs">
          <span className="text-[var(--ink-muted)]">Page {page + 1}</span>
          <div className="flex items-center gap-2">
            <button
              type="button"
              className="btn-secondary !px-3 !py-1.5 !text-xs"
              disabled={!hasPrev}
              onClick={() => setPage((p) => Math.max(0, p - 1))}
            >
              Previous
            </button>
            <button
              type="button"
              className="btn-secondary !px-3 !py-1.5 !text-xs"
              disabled={!hasNext}
              onClick={() => setPage((p) => p + 1)}
            >
              Next
            </button>
          </div>
        </div>
      )}
    </div>
  );
}
