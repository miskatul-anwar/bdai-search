import { useState } from "react";
import { ChevronDown, ChevronUp, RefreshCw, Sparkles } from "lucide-react";
import { ShimmerBorder } from "@/components/aceternity/shimmer-border";
import { SpotlightCard } from "@/components/aceternity/spotlight-card";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import type { AiOverviewResponse } from "@/types";

interface AiOverviewCardProps {
  overview: AiOverviewResponse | null;
  loading: boolean;
  error: string | null;
  model: string;
  onRetry: () => void;
  onSelectEntity: (iri: string) => void;
}

export function AiOverviewCard({
  overview,
  loading,
  error,
  model,
  onRetry,
  onSelectEntity,
}: AiOverviewCardProps) {
  const [expanded, setExpanded] = useState(true);

  return (
    <ShimmerBorder active={loading} className="mb-5">
      <SpotlightCard className="border-0 shadow-none">
        <div className="p-4 sm:p-5">
          <div className="flex items-center justify-between gap-2">
            <div className="flex items-center gap-2">
              <div className="flex h-6 w-6 items-center justify-center rounded-md bg-amber-50 text-amber-600 border border-amber-200/80">
                <Sparkles className="h-3.5 w-3.5" />
              </div>
              <h2 className="text-sm font-semibold text-slate-900">AI Overview</h2>
              <Badge variant="outline" className="font-mono text-[10px]">
                {overview?.model ?? model}
              </Badge>
              {overview?.total_duration_ms && !loading && (
                <span className="text-[11px] text-slate-400">
                  {(overview.total_duration_ms / 1000).toFixed(1)}s
                </span>
              )}
            </div>

            <div className="flex items-center gap-1">
              <Button variant="ghost" size="icon" onClick={onRetry} disabled={loading} title="Regenerate overview">
                <RefreshCw className={`h-3.5 w-3.5 ${loading ? "animate-spin" : ""}`} />
              </Button>
              <Button
                variant="ghost"
                size="icon"
                onClick={() => setExpanded((v) => !v)}
                title={expanded ? "Collapse" : "Expand"}
              >
                {expanded ? <ChevronUp className="h-4 w-4" /> : <ChevronDown className="h-4 w-4" />}
              </Button>
            </div>
          </div>

          {expanded && (
            <div className="mt-3">
              {loading && (
                <div className="space-y-2">
                  <Skeleton className="h-3.5 w-full" />
                  <Skeleton className="h-3.5 w-[92%]" />
                  <Skeleton className="h-3.5 w-[76%]" />
                </div>
              )}

              {!loading && error && (
                <div className="flex items-center justify-between gap-3 rounded-lg border border-rose-200 bg-rose-50/70 px-3 py-2 text-xs text-rose-800">
                  <span>{error}</span>
                  <Button variant="outline" size="xs" onClick={onRetry}>
                    Retry
                  </Button>
                </div>
              )}

              {!loading && !error && overview && (
                <>
                  <p className="text-[13.5px] leading-relaxed text-slate-700 whitespace-pre-line">
                    {overview.text}
                  </p>
                  {overview.citations.length > 0 && (
                    <div className="mt-3.5 flex flex-wrap items-center gap-1.5 border-t border-slate-100 pt-3">
                      <span className="text-[10px] font-semibold uppercase tracking-wider text-slate-400 mr-1">
                        Grounded IRIs
                      </span>
                      {overview.citations.slice(0, 6).map((c) => (
                        <button
                          key={c.iri}
                          type="button"
                          onClick={() => onSelectEntity(c.iri)}
                          className="inline-flex items-center gap-1 rounded-full border border-slate-200 bg-slate-50 px-2.5 py-0.5 text-[11px] font-medium text-slate-700 transition-colors hover:border-amber-300 hover:bg-amber-50 hover:text-amber-900 cursor-pointer"
                        >
                          <span>{c.label}</span>
                          <span className="text-[10px] text-slate-400">· {c.kind}</span>
                        </button>
                      ))}
                    </div>
                  )}
                </>
              )}
            </div>
          )}
        </div>
      </SpotlightCard>
    </ShimmerBorder>
  );
}
