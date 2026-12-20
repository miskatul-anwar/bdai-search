import { useEffect, useRef, useState } from "react";
import { ArrowLeft, ArrowUp, RotateCcw, Sparkles } from "lucide-react";
import { AnimatedSearchBar } from "@/components/aceternity/animated-search-bar";
import { AiMarkdown } from "@/components/AiMarkdown";
import { ThemeToggle } from "@/components/ThemeToggle";
import { Skeleton } from "@/components/ui/skeleton";
import { cn, formatIriShort, kindStyle } from "@/lib/utils";
import type { AiChatTurn, AiCitation, OllamaHealth } from "@/types";

interface AiModePageProps {
  turns: AiChatTurn[];
  searchQuery: string;
  onSearchQueryChange: (q: string) => void;
  onSearch: (q: string) => void;
  onGoHome: () => void;
  onBack: () => void;
  onOpenEntity: (iri: string) => void;
  onAskFollowUp: (question: string) => void;
  onNewThread: () => void;
  busy: boolean;
  model: string;
  ollamaHealth: OllamaHealth | null;
}

export function AiModePage({
  turns,
  searchQuery,
  onSearchQueryChange,
  onSearch,
  onGoHome,
  onBack,
  onOpenEntity,
  onAskFollowUp,
  onNewThread,
  busy,
  model,
  ollamaHealth,
}: AiModePageProps) {
  const [followUp, setFollowUp] = useState("");
  const endRef = useRef<HTMLDivElement>(null);
  const inputRef = useRef<HTMLInputElement>(null);
  const connected = ollamaHealth?.connected ?? false;

  const followUpCount = turns.filter((t) => t.role === "user").length;
  const lastTurnId = turns[turns.length - 1]?.id;

  useEffect(() => {
    if (followUpCount > 1) {
      endRef.current?.scrollIntoView({ behavior: "smooth", block: "nearest" });
    }
  }, [followUpCount, lastTurnId]);

  const activeSources: AiCitation[] = [];
  const seen = new Set<string>();
  for (let i = turns.length - 1; i >= 0; i--) {
    for (const c of turns[i].citations ?? []) {
      if (!seen.has(c.iri)) {
        seen.add(c.iri);
        activeSources.push(c);
      }
    }
  }

  const latestAssistant = [...turns].reverse().find((t) => t.role === "assistant" && !t.loading && !t.error);

  const submit = () => {
    const q = followUp.trim();
    if (!q || busy) return;
    setFollowUp("");
    onAskFollowUp(q);
  };

  return (
    <div className="min-h-screen bg-[var(--bg)] text-[var(--text)] flex flex-col">
      <header className="sticky top-0 z-30 border-b border-[var(--border-subtle)] bg-[var(--bg)]">
        <div className="mx-auto flex max-w-[1200px] items-center gap-3 sm:gap-5 px-4 sm:px-6 py-3">
          <button
            type="button"
            onClick={onGoHome}
            aria-label="Entity-Torch Home"
            className="flex shrink-0 items-center gap-2 transition-opacity hover:opacity-80 cursor-pointer"
          >
            <img src="/logo.png" alt="" className="h-6 w-auto object-contain select-none" />
            <span className="hidden sm:inline text-[17px] font-semibold tracking-[-0.03em] text-[var(--text)]">
              Entity-Torch
            </span>
          </button>

          <div className="flex-1 min-w-0 max-w-[540px]">
            <AnimatedSearchBar
              value={searchQuery}
              onChange={onSearchQueryChange}
              onSubmit={onSearch}
              onSelectEntity={onOpenEntity}
              model={model}
              aiEnabled={connected}
              size="compact"
            />
          </div>

          <div className="ml-auto flex items-center gap-2">
            {turns.length > 0 && (
              <button
                type="button"
                onClick={() => {
                  onNewThread();
                  inputRef.current?.focus();
                }}
                className="inline-flex items-center gap-1.5 rounded-full border border-[var(--border-subtle)] px-3 py-1 text-[12.5px] font-medium text-[var(--text-secondary)] hover:bg-[var(--bg-hover)] hover:text-[var(--text)] cursor-pointer"
              >
                <RotateCcw className="h-3.5 w-3.5" />
                <span className="hidden sm:inline">New</span>
              </button>
            )}
            <ThemeToggle />
          </div>
        </div>
      </header>

      <main className="mx-auto flex w-full max-w-[1200px] flex-1 gap-10 px-4 sm:px-6 pt-6 pb-36">
        <div className="min-w-0 flex-1 max-w-[740px]">
          <button
            type="button"
            onClick={onBack}
            className="mb-6 inline-flex items-center gap-1.5 text-[13px] font-medium text-[var(--text-muted)] hover:text-[var(--text)] cursor-pointer"
          >
            <ArrowLeft className="h-3.5 w-3.5" />
            Results
          </button>

          {turns.length === 0 ? (
            <div className="py-12">
              <div className="mb-3 flex items-center gap-2 text-[var(--accent)]">
                <Sparkles className="h-5 w-5" />
                <h1 className="text-[24px] font-semibold tracking-[-0.03em] text-[var(--text)]">
                  AI Mode
                </h1>
              </div>
              <div className="mt-5 flex flex-wrap gap-2">
                {[
                  "What administrative levels are in the graph?",
                  "Which datasets cover household electricity?",
                  "Compare ADM1 and ADM2 dimensions",
                ].map((q) => (
                  <button
                    key={q}
                    type="button"
                    onClick={() => onAskFollowUp(q)}
                    className="rounded-full border border-[var(--border-subtle)] bg-[var(--bg-elevated)] px-4 py-2 text-[13.5px] text-[var(--text-secondary)] hover:bg-[var(--bg-hover)] hover:border-[var(--border)] cursor-pointer"
                  >
                    {q}
                  </button>
                ))}
              </div>
            </div>
          ) : (
            <div className="space-y-9">
              {turns.map((turn) => {
                if (turn.role === "user") {
                  return (
                    <h2
                      key={turn.id}
                      className="text-[22px] sm:text-[24px] font-semibold leading-[1.3] tracking-[-0.025em] text-[var(--text)]"
                    >
                      {turn.content}
                    </h2>
                  );
                }

                return (
                  <div
                    key={turn.id}
                    className="space-y-4 border-b border-[var(--border-subtle)] pb-8 last:border-b-0"
                  >
                    <div className="flex items-center justify-between gap-2">
                      <div className="inline-flex items-center gap-1.5 rounded-full bg-[var(--accent-soft)] px-2.5 py-0.5 text-[12px] font-medium text-[var(--accent-text)]">
                        <Sparkles className="h-3 w-3 text-[var(--accent)]" />
                        <span>Entity-Torch</span>
                      </div>
                      {turn.duration_ms && !turn.loading && (
                        <span className="text-[11.5px] font-mono text-[var(--text-faint)]">
                          {(turn.duration_ms / 1000).toFixed(1)}s
                        </span>
                      )}
                    </div>

                    {turn.loading && (
                      <div className="space-y-2.5 py-1">
                        <Skeleton className="h-4 w-full bg-[var(--bg-muted)]" />
                        <Skeleton className="h-4 w-[90%] bg-[var(--bg-muted)]" />
                        <Skeleton className="h-4 w-[65%] bg-[var(--bg-muted)]" />
                      </div>
                    )}

                    {!turn.loading && turn.error && (
                      <div className="rounded-xl border border-[var(--danger-border)] bg-[var(--danger-bg)] px-4 py-3 text-[13.5px] text-[var(--danger-text)]">
                        {turn.error}
                      </div>
                    )}

                    {!turn.loading && !turn.error && <AiMarkdown text={turn.content} />}

                    {!turn.loading && !turn.error && turn.citations && turn.citations.length > 0 && (
                      <div className="flex flex-wrap gap-1.5 pt-2">
                        {turn.citations.slice(0, 6).map((c) => (
                          <button
                            key={c.iri}
                            type="button"
                            onClick={() => onOpenEntity(c.iri)}
                            className="rounded-full border border-[var(--border)] bg-[var(--bg-elevated)] px-2.5 py-1 text-[12px] font-medium text-[var(--text-secondary)] transition-colors hover:bg-[var(--bg-hover)] hover:text-[var(--text)] cursor-pointer"
                          >
                            {c.label}
                          </button>
                        ))}
                      </div>
                    )}
                  </div>
                );
              })}

              {!busy && latestAssistant?.follow_ups && latestAssistant.follow_ups.length > 0 && (
                <div className="flex flex-wrap gap-2 pt-1">
                  {latestAssistant.follow_ups.map((q) => (
                    <button
                      key={q}
                      type="button"
                      onClick={() => onAskFollowUp(q)}
                      className="inline-flex items-center gap-1.5 rounded-full border border-[var(--accent-border)] bg-[var(--accent-soft)] px-3.5 py-1.5 text-[13px] font-medium text-[var(--accent-text)] transition-opacity hover:opacity-85 cursor-pointer"
                    >
                      <Sparkles className="h-3 w-3 shrink-0 text-[var(--accent)]" />
                      <span>{q}</span>
                    </button>
                  ))}
                </div>
              )}

              <div ref={endRef} className="scroll-mb-36" />
            </div>
          )}
        </div>

        {activeSources.length > 0 && (
          <aside className="hidden lg:block w-[320px] shrink-0">
            <div className="sticky top-[88px] space-y-2.5">
              <h3 className="px-1 text-[12px] font-medium text-[var(--text-muted)]">
                Sources ({activeSources.length})
              </h3>
              {activeSources.slice(0, 8).map((src) => {
                const style = kindStyle(src.kind);
                return (
                  <button
                    key={src.iri}
                    type="button"
                    onClick={() => onOpenEntity(src.iri)}
                    className="block w-full rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-elevated)] p-3.5 text-left transition-colors hover:border-[var(--border)] hover:bg-[var(--bg-subtle)] cursor-pointer"
                  >
                    <div className="flex items-center gap-2">
                      <span className={cn("h-1.5 w-1.5 rounded-full shrink-0", style.dot)} aria-hidden="true" />
                      <span className="truncate text-[13.5px] font-medium text-[var(--link)]">
                        {src.label}
                      </span>
                    </div>
                    <div className="mt-1 truncate font-mono text-[11px] text-[var(--text-muted)]">
                      {formatIriShort(src.iri, 46)}
                    </div>
                  </button>
                );
              })}
            </div>
          </aside>
        )}
      </main>

      <div
        className="fixed bottom-0 left-0 right-0 z-20 pt-6 pb-5"
        style={{ background: "var(--bar-fade)" }}
      >
        <div className="mx-auto max-w-[760px] px-4 sm:px-6">
          <form
            onSubmit={(e) => {
              e.preventDefault();
              submit();
            }}
            className="flex items-center gap-2 rounded-full border border-[var(--border)] bg-[var(--bg-elevated)] px-5 py-2.5 shadow-[var(--search-shadow)] focus-within:border-[var(--accent)]"
          >
            <input
              ref={inputRef}
              type="text"
              value={followUp}
              onChange={(e) => setFollowUp(e.target.value)}
              placeholder="Ask a follow-up…"
              disabled={busy}
              className="flex-1 min-w-0 bg-transparent text-[15px] text-[var(--text)] outline-none placeholder:text-[var(--text-muted)] disabled:opacity-50"
            />
            <button
              type="submit"
              disabled={!followUp.trim() || busy}
              aria-label="Send follow-up"
              className="flex h-8 w-8 shrink-0 items-center justify-center rounded-full bg-[var(--accent)] text-white dark:text-[#18191c] transition-opacity hover:opacity-90 disabled:bg-[var(--bg-muted)] disabled:text-[var(--text-faint)] cursor-pointer"
            >
              <ArrowUp className="h-4 w-4" />
            </button>
          </form>
        </div>
      </div>
    </div>
  );
}
