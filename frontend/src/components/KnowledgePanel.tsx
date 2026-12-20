import { useEffect, useState } from "react";
import { AnimatePresence, motion } from "framer-motion";
import { Box, Check, Copy, ExternalLink, FileCode2, Globe, List, X } from "lucide-react";
import { SpotlightCard } from "@/components/aceternity/spotlight-card";
import { EntityGraph3D } from "@/components/three/EntityGraph3D";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { ScrollArea } from "@/components/ui/scroll-area";
import { Separator } from "@/components/ui/separator";
import { Skeleton } from "@/components/ui/skeleton";
import { cn, formatIriShort, kindStyle } from "@/lib/utils";
import type { EntityDetail } from "@/types";

interface KnowledgePanelProps {
  entity: EntityDetail | null;
  loading: boolean;
  error: string | null;
  hasResults?: boolean;
  onSelectEntity: (iri: string) => void;
  onClose?: () => void;
}

export function KnowledgePanel({ entity, loading, error, hasResults = true, onSelectEntity, onClose }: KnowledgePanelProps) {
  const [view, setView] = useState<"props" | "graph">("props");
  const [copied, setCopied] = useState(false);

  useEffect(() => {
    setView("props");
  }, [entity?.iri]);

  const copyIri = async () => {
    if (!entity) return;
    try {
      await navigator.clipboard.writeText(entity.iri);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1500);
    } catch {
      // clipboard blocked
    }
  };

  if (!loading && !entity && !error) {
    return (
      <div className="rounded-xl border border-dashed border-slate-200 bg-slate-50/50 p-6 text-center text-xs text-slate-400">
        {hasResults
          ? "Select any entity or IRI to inspect its properties, 3D neighborhood graph, and Wikidata context."
          : "No entity to inspect for this query."}
      </div>
    );
  }

  return (
    <AnimatePresence mode="wait">
      <motion.aside
        key={loading ? "loading" : entity?.iri ?? "error"}
        initial={{ opacity: 0, y: 8 }}
        animate={{ opacity: 1, y: 0 }}
        exit={{ opacity: 0, y: -4 }}
        transition={{ duration: 0.22 }}
        className="sticky top-[106px]"
      >
        <SpotlightCard spotlightColor="rgba(15, 23, 42, 0.04)">
          {loading ? (
            <div className="p-5 space-y-3">
              <Skeleton className="h-5 w-2/3" />
              <Skeleton className="h-3.5 w-full" />
              <Skeleton className="h-24 w-full" />
              <Skeleton className="h-4 w-3/4" />
              <Skeleton className="h-4 w-1/2" />
            </div>
          ) : error ? (
            <div className="p-5 text-xs text-rose-700">{error}</div>
          ) : entity ? (
            <div className="flex flex-col">
              {/* Header */}
              <div className="p-5 pb-3.5">
                <div className="flex items-start justify-between gap-2">
                  <div className="min-w-0">
                    <div className="flex flex-wrap items-center gap-2">
                      <h2 className="text-lg font-semibold tracking-tight text-slate-900 break-words">
                        {entity.label}
                      </h2>
                      <span
                        className={cn(
                          "rounded-full border px-2 py-0.5 text-[10px] font-medium",
                          kindStyle(entity.kind).badge,
                        )}
                      >
                        {entity.kind}
                      </span>
                    </div>
                    <div className="mt-1.5 flex items-center gap-1.5">
                      <code
                        className="truncate text-[11px] text-slate-500 max-w-[290px]"
                        title={entity.iri}
                      >
                        {formatIriShort(entity.iri, 54)}
                      </code>
                      <button
                        type="button"
                        onClick={copyIri}
                        className="rounded p-1 text-slate-400 hover:bg-slate-100 hover:text-slate-700 cursor-pointer"
                        title="Copy full IRI"
                      >
                        {copied ? <Check className="h-3 w-3 text-emerald-600" /> : <Copy className="h-3 w-3" />}
                      </button>
                    </div>
                  </div>
                  {onClose && (
                    <Button variant="ghost" size="icon" onClick={onClose} className="shrink-0 h-7 w-7">
                      <X className="h-4 w-4" />
                    </Button>
                  )}
                </div>

                {entity.source_file && (
                  <div className="mt-2 flex items-center gap-1.5 text-[11px] text-slate-400">
                    <FileCode2 className="h-3 w-3 shrink-0" />
                    <span className="truncate">{entity.source_file}</span>
                  </div>
                )}

                {/* Properties / 3D Graph switcher */}
                <div className="mt-3.5">
                  <div className="inline-flex rounded-lg border border-slate-200 bg-slate-50 p-0.5">
                    <button
                      type="button"
                      onClick={() => setView("props")}
                      className={cn(
                        "inline-flex items-center gap-1.5 rounded-md px-2.5 py-1 text-xs font-medium transition-colors cursor-pointer",
                        view === "props" ? "bg-white text-slate-900 shadow-xs" : "text-slate-500 hover:text-slate-800",
                      )}
                    >
                      <List className="h-3.5 w-3.5" />
                      Properties
                    </button>
                    <button
                      type="button"
                      onClick={() => setView("graph")}
                      className={cn(
                        "inline-flex items-center gap-1.5 rounded-md px-2.5 py-1 text-xs font-medium transition-colors cursor-pointer",
                        view === "graph" ? "bg-white text-slate-900 shadow-xs" : "text-slate-500 hover:text-slate-800",
                      )}
                    >
                      <Box className="h-3.5 w-3.5" />
                      3D Graph ({entity.graph.nodes.length})
                    </button>
                  </div>
                </div>
              </div>

              <Separator />

              {/* Body */}
              {view === "graph" ? (
                <div className="p-4">
                  {entity.graph.nodes.length > 1 ? (
                    <EntityGraph3D
                      nodes={entity.graph.nodes}
                      edges={entity.graph.edges}
                      onSelectNode={onSelectEntity}
                    />
                  ) : (
                    <div className="flex h-[200px] items-center justify-center rounded-lg border border-dashed border-slate-200 text-xs text-slate-400">
                      No linked neighbor entities to plot.
                    </div>
                  )}
                </div>
              ) : (
                <ScrollArea className="max-h-[420px]">
                  <div className="p-5 space-y-4">
                    {/* Outgoing properties */}
                    <div>
                      <h3 className="mb-2 text-[11px] font-semibold uppercase tracking-wider text-slate-400">
                        Outgoing Properties ({entity.outgoing.length})
                      </h3>
                      <div className="divide-y divide-slate-100 rounded-lg border border-slate-100">
                        {entity.outgoing.map((t, idx) => (
                          <div key={`${t.predicate}-${idx}`} className="grid grid-cols-[120px_1fr] gap-2 px-3 py-2 text-xs">
                            <span className="truncate font-mono text-[11px] text-slate-500" title={t.predicate}>
                              {t.predicate_label}
                            </span>
                            {t.is_literal ? (
                              <span className="text-slate-900 break-words">{t.object}</span>
                            ) : (
                              <button
                                type="button"
                                onClick={() => onSelectEntity(t.object)}
                                className="text-left font-medium text-amber-700 hover:underline break-words cursor-pointer"
                                title={t.object}
                              >
                                {t.object_label}
                              </button>
                            )}
                          </div>
                        ))}
                      </div>
                    </div>

                    {/* Incoming links */}
                    {entity.incoming.length > 0 && (
                      <div>
                        <h3 className="mb-2 text-[11px] font-semibold uppercase tracking-wider text-slate-400">
                          Incoming Links ({entity.incoming.length})
                        </h3>
                        <div className="divide-y divide-slate-100 rounded-lg border border-slate-100">
                          {entity.incoming.slice(0, 20).map((t, idx) => (
                            <div key={`${t.subject}-${t.predicate}-${idx}`} className="grid grid-cols-[1fr_115px] gap-2 px-3 py-2 text-xs">
                              <button
                                type="button"
                                onClick={() => onSelectEntity(t.subject)}
                                className="truncate text-left font-medium text-sky-700 hover:underline cursor-pointer"
                                title={t.subject}
                              >
                                {t.subject_label}
                              </button>
                              <span className="truncate text-right font-mono text-[10px] text-slate-400" title={t.predicate}>
                                {t.predicate_label}
                              </span>
                            </div>
                          ))}
                        </div>
                      </div>
                    )}
                  </div>
                </ScrollArea>
              )}

              {/* Wikidata Enrichment Block */}
              {entity.wikidata && (
                <>
                  <Separator />
                  <div className="bg-slate-50/70 p-4">
                    <div className="flex items-start gap-3">
                      {entity.wikidata.image_url && (
                        <img
                          src={entity.wikidata.image_url}
                          alt={entity.wikidata.label}
                          referrerPolicy="no-referrer"
                          onError={(e) => {
                            e.currentTarget.style.display = "none";
                          }}
                          className="h-16 w-16 shrink-0 rounded-lg border border-slate-200 object-cover bg-white"
                          loading="lazy"
                        />
                      )}
                      <div className="min-w-0 flex-1">
                        <div className="flex items-center gap-1.5">
                          <Globe className="h-3.5 w-3.5 text-emerald-600" />
                          <span className="text-xs font-semibold text-slate-800">{entity.wikidata.label}</span>
                          <Badge variant="outline" className="font-mono text-[10px] py-0">
                            {entity.wikidata.id}
                          </Badge>
                        </div>
                        {entity.wikidata.description && (
                          <p className="mt-1 text-xs text-slate-600">{entity.wikidata.description}</p>
                        )}
                        <div className="mt-2 flex flex-wrap items-center gap-3 text-[11px]">
                          <a
                            href={entity.wikidata.url}
                            target="_blank"
                            rel="noreferrer"
                            className="inline-flex items-center gap-1 font-medium text-emerald-700 hover:underline"
                          >
                            Wikidata <ExternalLink className="h-3 w-3" />
                          </a>
                          {entity.wikidata.wikipedia_url && (
                            <a
                              href={entity.wikidata.wikipedia_url}
                              target="_blank"
                              rel="noreferrer"
                              className="inline-flex items-center gap-1 font-medium text-slate-600 hover:underline"
                            >
                              Wikipedia <ExternalLink className="h-3 w-3" />
                            </a>
                          )}
                        </div>
                      </div>
                    </div>
                  </div>
                </>
              )}
            </div>
          ) : null}
        </SpotlightCard>
      </motion.aside>
    </AnimatePresence>
  );
}
