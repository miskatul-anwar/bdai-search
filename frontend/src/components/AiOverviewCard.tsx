import { useState } from "react";
import { ArrowRight, ArrowUp, ChevronDown, ChevronUp, RefreshCw, Sparkles } from "lucide-react";
import { AiMarkdown } from "@/components/AiMarkdown";
import { Skeleton } from "@/components/ui/skeleton";
import type { AiOverviewResponse } from "@/types";

interface AiOverviewCardProps {
  overview: AiOverviewResponse | null;
  loading: boolean;
  error: string | null;
  model: string;
  onRetry: () => void;
  onSelectEntity: (iri: string) => void;
  onFollowUp: (question: string) => void;
  onOpenAiMode: () => void;
}

export function AiOverviewCard({
  overview,
  loading,
  error,
  model,
  onRetry,
  onSelectEntity,
  onFollowUp,
  onOpenAiMode,
}: AiOverviewCardProps) {
  const [expanded, setExpanded] = useState(true);
  const [draft, setDraft] = useState("");
  const metaTitle = [
    overview?.model ?? model,
    overview?.total_duration_ms ? `${(overview.total_duration_ms / 1000).toFixed(1)}s` : null,
  ]
    .filter(Boolean)
    .join(" · ");

  const submitDraft = () => {
    const q = draft.trim();
    if (!q) return;
    setDraft("");
    onFollowUp(q);
  };

  return (
    <section
      aria-label="AI Overview"
      className="mb-7 rounded-2xl border border-[var(--border-subtle)] bg-[var(--bg-ai)] px-5 py-4"
    >
      <div className="flex items-center justify-between gap-2">
        <div className="flex items-center gap-2" title={metaTitle}>
          <Sparkles className="h-4 w-4 text-[var(--accent)]" />
          <h2 className="text-[14px] font-semibold text-[var(--text)]">AI Overview</h2>
        </div>

        <div className="flex items-center gap-0.5">
          <button
            type="button"
            onClick={onRetry}
            disabled={loading}
            title="Regenerate"
            aria-label="Regenerate overview"
            className="rounded-full p-1.5 text-[var(--text-muted)] hover:bg-[var(--bg-hover)] hover:text-[var(--text)] disabled:opacity-40 cursor-pointer"
          >
            <RefreshCw className={`h-3.5 w-3.5 ${loading ? "animate-spin" : ""}`} />
          </button>
          <button
            type="button"
            onClick={() => setExpanded((v) => !v)}
            title={expanded ? "Collapse" : "Expand"}
            aria-label={expanded ? "Collapse overview" : "Expand overview"}
            className="rounded-full p-1.5 text-[var(--text-muted)] hover:bg-[var(--bg-hover)] hover:text-[var(--text)] cursor-pointer"
          >
            {expanded ? <ChevronUp className="h-4 w-4" /> : <ChevronDown className="h-4 w-4" />}
          </button>
        </div>
      </div>

      {expanded && (
        <div className="mt-2.5">
          {loading && (
            <div className="space-y-2 py-1">
              <Skeleton className="h-3.5 w-full bg-[var(--code-border)]" />
              <Skeleton className="h-3.5 w-[92%] bg-[var(--code-border)]" />
              <Skeleton className="h-3.5 w-[70%] bg-[var(--code-border)]" />
            </div>
          )}

          {!loading && error && (
            <div className="flex items-center justify-between gap-3 rounded-lg border border-[var(--danger-border)] bg-[var(--danger-bg)] px-3.5 py-2.5 text-[13px] text-[var(--danger-text)]">
              <span>{error}</span>
              <button
                type="button"
                onClick={onRetry}
                className="shrink-0 rounded-full border border-[var(--border)] bg-[var(--bg-elevated)] px-3 py-1 text-[12px] font-medium text-[var(--text)] hover:bg-[var(--bg-hover)] cursor-pointer"
              >
                Retry
              </button>
            </div>
          )}

          {!loading && !error && overview && (
            <>
              <AiMarkdown text={overview.text} compact />

              {overview.citations.length > 0 && (
                <div className="mt-3.5 flex flex-wrap items-center gap-1.5 pt-1">
                  {overview.citations.slice(0, 6).map((c) => (
                    <button
                      key={c.iri}
                      type="button"
                      onClick={() => onSelectEntity(c.iri)}
                      className="inline-flex items-center rounded-full border border-[var(--border)] bg-[var(--bg-elevated)] px-2.5 py-1 text-[12px] font-medium text-[var(--text)] transition-colors hover:bg-[var(--bg-hover)] cursor-pointer"
                    >
                      {c.label}
                    </button>
                  ))}
                </div>
              )}

              {overview.follow_ups && overview.follow_ups.length > 0 && (
                <div className="mt-3.5 flex flex-wrap items-center gap-1.5 border-t border-[var(--border-subtle)] pt-3">
                  {overview.follow_ups.map((q) => (
                    <button
                      key={q}
                      type="button"
                      onClick={() => onFollowUp(q)}
                      className="inline-flex items-center gap-1.5 rounded-full border border-[var(--accent-border)] bg-[var(--accent-soft)] px-3 py-1 text-[12.5px] font-medium text-[var(--accent-text)] transition-opacity hover:opacity-85 cursor-pointer"
                    >
                      <Sparkles className="h-3 w-3 shrink-0 text-[var(--accent)]" />
                      <span>{q}</span>
                    </button>
                  ))}
                </div>
              )}

              <div className="mt-3 flex flex-wrap items-center gap-2 pt-1">
                <form
                  onSubmit={(e) => {
                    e.preventDefault();
                    submitDraft();
                  }}
                  className="flex flex-1 min-w-[220px] items-center gap-2 rounded-full border border-[var(--border)] bg-[var(--bg-elevated)] px-3.5 py-1.5 focus-within:border-[var(--accent)]"
                >
                  <input
                    type="text"
                    value={draft}
                    onChange={(e) => setDraft(e.target.value)}
                    placeholder="Ask a follow-up…"
                    className="flex-1 min-w-0 bg-transparent text-[13.5px] text-[var(--text)] outline-none placeholder:text-[var(--text-muted)]"
                  />
                  <button
                    type="submit"
                    disabled={!draft.trim()}
                    aria-label="Ask follow-up"
                    className="flex h-6 w-6 shrink-0 items-center justify-center rounded-full bg-[var(--accent)] text-white dark:text-[#18191c] hover:opacity-90 disabled:bg-[var(--bg-muted)] disabled:text-[var(--text-faint)] cursor-pointer"
                  >
                    <ArrowUp className="h-3.5 w-3.5" />
                  </button>
                </form>

                <button
                  type="button"
                  onClick={onOpenAiMode}
                  className="inline-flex h-9 shrink-0 items-center gap-1 rounded-full px-3 text-[12.5px] font-medium text-[var(--accent)] hover:bg-[var(--accent-soft)] cursor-pointer"
                >
                  AI Mode
                  <ArrowRight className="h-3.5 w-3.5" />
                </button>
              </div>
            </>
          )}
        </div>
      )}
    </section>
  );
}
