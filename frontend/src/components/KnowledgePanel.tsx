import { useEffect, useState } from "react";
import { AnimatePresence, motion } from "framer-motion";
import { ArrowUpRight, Box, Check, Copy, GitFork, List, X } from "lucide-react";
import { EntityGraph3D } from "@/components/three/EntityGraph3D";
import { ScrollArea } from "@/components/ui/scroll-area";
import { Skeleton } from "@/components/ui/skeleton";
import { cn, formatIriShort, kindStyle, relationInfo } from "@/lib/utils";
import type { EntityDetail, IncomingTriple } from "@/types";

function groupIncoming(rows: IncomingTriple[]) {
  const groups = new Map<string, { predicate: string; kind: string; rows: IncomingTriple[] }>();
  for (const t of rows) {
    const key = `${t.predicate_label}|${t.subject_kind}`;
    const g = groups.get(key) ?? { predicate: t.predicate_label, kind: t.subject_kind, rows: [] };
    g.rows.push(t);
    groups.set(key, g);
  }
  return [...groups.values()].sort((a, b) => b.rows.length - a.rows.length);
}

interface KnowledgePanelProps {
  entity: EntityDetail | null;
  loading: boolean;
  error: string | null;
  hasResults?: boolean;
  onSelectEntity: (iri: string) => void;
  onClose?: () => void;
}

export function KnowledgePanel({
  entity,
  loading,
  error,
  hasResults = true,
  onSelectEntity,
  onClose,
}: KnowledgePanelProps) {
  const [view, setView] = useState<"props" | "graph">("props");
  const [copied, setCopied] = useState(false);
  const [openGroups, setOpenGroups] = useState<Set<string>>(new Set());

  useEffect(() => {
    setView("props");
    setOpenGroups(new Set());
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
    return hasResults ? (
      <div className="rounded-2xl border border-[var(--border-subtle)] bg-[var(--bg-elevated)] p-6 text-center text-[13px] text-[var(--text-faint)]">
        Select an entity
      </div>
    ) : null;
  }

  return (
    <AnimatePresence mode="wait">
      <motion.aside
        key={loading ? "loading" : entity?.iri ?? "error"}
        initial={{ opacity: 0 }}
        animate={{ opacity: 1 }}
        exit={{ opacity: 0 }}
        transition={{ duration: 0.14 }}
        className="sticky top-[116px] overflow-hidden rounded-2xl border border-[var(--border-subtle)] bg-[var(--bg-elevated)]"
      >
        {loading ? (
          <div className="p-5 space-y-3">
            <Skeleton className="h-6 w-2/3 bg-[var(--bg-muted)]" />
            <Skeleton className="h-3.5 w-full bg-[var(--bg-muted)]" />
            <Skeleton className="h-24 w-full bg-[var(--bg-muted)]" />
            <Skeleton className="h-4 w-3/4 bg-[var(--bg-muted)]" />
          </div>
        ) : error ? (
          <div className="p-5 text-[13px] text-[var(--danger-text)]">{error}</div>
        ) : entity ? (
          <div className="flex flex-col">
            <div className="border-b border-[var(--border-subtle)] p-5 pb-4">
              <div className="flex items-start justify-between gap-2">
                <div className="min-w-0">
                  <h2 className="text-[21px] leading-[1.25] font-semibold text-[var(--text)] break-words">
                    {entity.label}
                  </h2>
                  <div className="mt-1.5 flex flex-wrap items-center gap-2">
                    <span className={cn("inline-flex items-center rounded-full border px-2 py-0 text-[11px] font-medium", kindStyle(entity.kind).badge)}>
                      {entity.kind}
                    </span>
                    {entity.kg_label && (
                      <span className="inline-flex items-center gap-1 rounded-full border border-[var(--border-subtle)] bg-[var(--bg-subtle)] px-2 py-0 text-[10.5px] font-medium text-[var(--text-secondary)]">
                        <GitFork className="h-2.5 w-2.5 text-[var(--text-faint)]" />
                        {entity.kg_label}
                      </span>
                    )}
                    <button
                      type="button"
                      onClick={copyIri}
                      className="inline-flex min-w-0 items-center gap-1 rounded px-1 py-0.5 text-[11px] font-mono text-[var(--text-muted)] hover:bg-[var(--bg-hover)] hover:text-[var(--text)] cursor-pointer"
                      title={entity.iri}
                      aria-label="Copy full IRI"
                    >
                      <span className="truncate max-w-[180px]">{formatIriShort(entity.iri, 32)}</span>
                      {copied ? <Check className="h-3 w-3 shrink-0 text-[#1e8e3e] dark:text-[#81c995]" /> : <Copy className="h-3 w-3 shrink-0" />}
                    </button>
                  </div>
                </div>
                {onClose && (
                  <button
                    type="button"
                    onClick={onClose}
                    aria-label="Close panel"
                    className="rounded-full p-1 text-[var(--text-muted)] hover:bg-[var(--bg-hover)] cursor-pointer"
                  >
                    <X className="h-4 w-4" />
                  </button>
                )}
              </div>

              <div className="mt-4 flex items-center justify-between gap-2">
                <div className="inline-flex rounded-full bg-[var(--bg-muted)] p-0.5">
                  <button
                    type="button"
                    onClick={() => setView("props")}
                    className={cn(
                      "inline-flex items-center gap-1.5 rounded-full px-3 py-1 text-[12px] font-medium transition-colors cursor-pointer",
                      view === "props" ? "bg-[var(--bg-elevated)] text-[var(--text)] shadow-[0_1px_2px_rgba(0,0,0,0.12)]" : "text-[var(--text-muted)] hover:text-[var(--text)]",
                    )}
                  >
                    <List className="h-3.5 w-3.5" />
                    Properties
                  </button>
                  <button
                    type="button"
                    onClick={() => setView("graph")}
                    className={cn(
                      "inline-flex items-center gap-1.5 rounded-full px-3 py-1 text-[12px] font-medium transition-colors cursor-pointer",
                      view === "graph" ? "bg-[var(--bg-elevated)] text-[var(--text)] shadow-[0_1px_2px_rgba(0,0,0,0.12)]" : "text-[var(--text-muted)] hover:text-[var(--text)]",
                    )}
                  >
                    <Box className="h-3.5 w-3.5" />
                    Graph
                  </button>
                </div>

                <button
                  type="button"
                  onClick={() => onSelectEntity(entity.iri)}
                  className="inline-flex items-center gap-1 rounded-full px-2.5 py-1 text-[12px] font-medium text-[var(--accent)] hover:bg-[var(--accent-soft)] cursor-pointer"
                >
                  Open
                  <ArrowUpRight className="h-3.5 w-3.5" />
                </button>
              </div>
            </div>

            {view === "graph" ? (
              <div className="p-4">
                {entity.graph.nodes.length > 1 ? (
                  <EntityGraph3D
                    nodes={entity.graph.nodes}
                    edges={entity.graph.edges}
                    onSelectNode={onSelectEntity}
                  />
                ) : (
                  <div className="flex h-[200px] items-center justify-center rounded-lg border border-dashed border-[var(--border)] text-[13px] text-[var(--text-faint)]">
                    No links
                  </div>
                )}
              </div>
            ) : (
              <ScrollArea className="max-h-[420px]">
                <div className="p-5 space-y-5">
                  <dl className="divide-y divide-[var(--border-subtle)]">
                    {entity.outgoing.map((t, idx) => (
                      <div key={`${t.predicate}-${idx}`} className="grid grid-cols-[120px_1fr] gap-2 py-2 text-[13px]">
                        <dt className="truncate font-mono text-[11.5px] text-[var(--text-muted)]" title={t.predicate}>
                          {t.predicate_label}
                        </dt>
                        <dd className="min-w-0 break-words">
                          {t.is_literal ? (
                            <span className="text-[var(--text)]">{t.object}</span>
                          ) : (
                            <button
                              type="button"
                              onClick={() => onSelectEntity(t.object)}
                              className="text-left font-medium text-[var(--link)] hover:underline break-words cursor-pointer"
                              title={t.object}
                            >
                              {t.object_label}
                            </button>
                          )}
                        </dd>
                      </div>
                    ))}
                  </dl>

                  {entity.cross_kg_links && entity.cross_kg_links.length > 0 && (
                    <div>
                      <h3 className="mb-1.5 flex items-center gap-1 text-[11.5px] font-medium text-[var(--text-faint)]">
                        <GitFork className="h-3 w-3 text-[#1e8e3e] dark:text-[#81c995]" />
                        Cross-KG Links ({entity.cross_kg_links.length})
                      </h3>
                      <div className="divide-y divide-[var(--border-subtle)]">
                        {entity.cross_kg_links.slice(0, 4).map((lk) => (
                          <div key={lk.target_iri} className="flex items-center justify-between gap-2 py-2 text-[12.5px]">
                            <button
                              type="button"
                              onClick={() => onSelectEntity(lk.target_iri)}
                              className="min-w-0 flex-1 truncate text-left font-medium text-[var(--link)] hover:underline cursor-pointer"
                              title={`${lk.target_label} (${lk.target_kg_label} · ${lk.method})`}
                            >
                              {lk.target_label}
                            </button>
                            <span
                              className="shrink-0 truncate max-w-[150px] rounded-full border border-[var(--border-subtle)] bg-[var(--bg-subtle)] px-1.5 py-0 text-[10px] text-[var(--text-muted)]"
                              title={relationInfo(lk.relation).hint}
                            >
                              {relationInfo(lk.relation).label} · {lk.target_kg_label}
                            </span>
                          </div>
                        ))}
                      </div>
                    </div>
                  )}

                  {entity.incoming.length > 0 && (
                    <div>
                      <h3 className="mb-1.5 text-[11.5px] font-medium text-[var(--text-faint)]">
                        Referenced by ({entity.incoming.length})
                      </h3>
                      <div className="space-y-3">
                        {groupIncoming(entity.incoming).map((g) => {
                          const key = `${g.predicate}|${g.kind}`;
                          const open = openGroups.has(key);
                          const shown = open ? g.rows.slice(0, 50) : g.rows.slice(0, 3);
                          return (
                            <div key={key}>
                              <div className="flex items-baseline justify-between gap-2 text-[11.5px] text-[var(--text-muted)]">
                                <span className="font-mono">{g.predicate}</span>
                                <span>
                                  {g.rows.length} {g.kind}
                                  {g.rows.length === 1 ? "" : "s"}
                                </span>
                              </div>
                              <div className="divide-y divide-[var(--border-subtle)]">
                                {shown.map((t, idx) => (
                                  <button
                                    key={`${t.subject}-${idx}`}
                                    type="button"
                                    onClick={() => onSelectEntity(t.subject)}
                                    className="block w-full truncate py-1.5 text-left text-[13px] font-medium text-[var(--link)] hover:underline cursor-pointer"
                                    title={t.subject}
                                  >
                                    {t.subject_label}
                                  </button>
                                ))}
                              </div>
                              {g.rows.length > shown.length && (
                                <button
                                  type="button"
                                  onClick={() =>
                                    setOpenGroups((prev) => {
                                      const next = new Set(prev);
                                      next.add(key);
                                      return next;
                                    })
                                  }
                                  className="mt-0.5 text-[12px] text-[var(--text-muted)] hover:text-[var(--text)] cursor-pointer"
                                >
                                  Show {Math.min(50, g.rows.length) - shown.length} more
                                </button>
                              )}
                            </div>
                          );
                        })}
                      </div>
                    </div>
                  )}
                </div>
              </ScrollArea>
            )}

            {entity.source_file && (
              <div className="border-t border-[var(--border-subtle)] bg-[var(--bg-subtle)] px-5 py-2.5 font-mono text-[11px] text-[var(--text-faint)] truncate" title={entity.source_file}>
                {entity.source_file}
              </div>
            )}
          </div>
        ) : null}
      </motion.aside>
    </AnimatePresence>
  );
}
