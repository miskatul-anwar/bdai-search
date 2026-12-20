import { useEffect, useMemo, useState } from "react";
import { ArrowLeft, Box, Check, Code2, Copy, GitFork, List, Sparkles } from "lucide-react";
import { fetchEntity } from "@/api";
import { AnimatedSearchBar } from "@/components/aceternity/animated-search-bar";
import { ThemeToggle } from "@/components/ThemeToggle";
import { EntityGraph3D } from "@/components/three/EntityGraph3D";
import { Skeleton } from "@/components/ui/skeleton";
import { cn, formatEvidence, formatIriShort, kindStyle, relationInfo } from "@/lib/utils";
import type { EntityDetail, OllamaHealth } from "@/types";

interface EntityPageProps {
  iri: string;
  searchQuery: string;
  onSearchQueryChange: (q: string) => void;
  onSearch: (q: string) => void;
  onGoHome: () => void;
  onBack: () => void;
  onOpenEntity: (iri: string) => void;
  onAskAi: (question: string, entityIri: string) => void;
  model: string;
  ollamaHealth: OllamaHealth | null;
}

function buildTurtle(entity: EntityDetail): string {
  if (entity.outgoing.length === 0) {
    return `<${entity.iri}> .`;
  }
  const lines = entity.outgoing.map((t, idx) => {
    const end = idx === entity.outgoing.length - 1 ? " ." : " ;";
    const obj = t.is_literal
      ? `"${t.object.replace(/\\/g, "\\\\").replace(/"/g, '\\"').replace(/\n/g, "\\n")}"`
      : `<${t.object}>`;
    return `  <${t.predicate}> ${obj}${end}`;
  });
  return `<${entity.iri}>\n${lines.join("\n")}`;
}

export function EntityPage({
  iri,
  searchQuery,
  onSearchQueryChange,
  onSearch,
  onGoHome,
  onBack,
  onOpenEntity,
  onAskAi,
  model,
  ollamaHealth,
}: EntityPageProps) {
  const [entity, setEntity] = useState<EntityDetail | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [tab, setTab] = useState<"props" | "graph" | "turtle">("props");
  const [filterText, setFilterText] = useState("");
  const [copiedIri, setCopiedIri] = useState(false);
  const [copiedTtl, setCopiedTtl] = useState(false);

  const connected = ollamaHealth?.connected ?? false;

  useEffect(() => {
    const ac = new AbortController();
    setLoading(true);
    setError(null);
    setTab("props");
    setFilterText("");
    fetchEntity(iri, ac.signal, 250)
      .then((detail) => {
        setEntity(detail);
        document.title = `${detail.label} — Entity-Torch`;
      })
      .catch((err) => {
        if ((err as Error).name !== "AbortError") {
          setError((err as Error).message || "Entity not found");
          setEntity(null);
        }
      })
      .finally(() => {
        if (!ac.signal.aborted) setLoading(false);
      });
    return () => ac.abort();
  }, [iri]);

  const filteredOutgoing = useMemo(() => {
    if (!entity) return [];
    const q = filterText.trim().toLowerCase();
    if (!q) return entity.outgoing;
    return entity.outgoing.filter(
      (t) =>
        t.predicate_label.toLowerCase().includes(q) ||
        t.object_label.toLowerCase().includes(q) ||
        t.object.toLowerCase().includes(q),
    );
  }, [entity, filterText]);

  const filteredIncoming = useMemo(() => {
    if (!entity) return [];
    const q = filterText.trim().toLowerCase();
    if (!q) return entity.incoming;
    return entity.incoming.filter(
      (t) =>
        t.subject_label.toLowerCase().includes(q) ||
        t.predicate_label.toLowerCase().includes(q),
    );
  }, [entity, filterText]);

  const filteredCrossKg = useMemo(() => {
    const links = entity?.cross_kg_links ?? [];
    const q = filterText.trim().toLowerCase();
    if (!q) return links;
    return links.filter(
      (lk) =>
        lk.target_label.toLowerCase().includes(q) ||
        lk.target_kg_label.toLowerCase().includes(q) ||
        lk.relation.toLowerCase().includes(q) ||
        lk.method.toLowerCase().includes(q),
    );
  }, [entity, filterText]);

  const turtleText = useMemo(() => (entity ? buildTurtle(entity) : ""), [entity]);

  const copyText = async (text: string, which: "iri" | "ttl") => {
    try {
      await navigator.clipboard.writeText(text);
      if (which === "iri") {
        setCopiedIri(true);
        window.setTimeout(() => setCopiedIri(false), 1500);
      } else {
        setCopiedTtl(true);
        window.setTimeout(() => setCopiedTtl(false), 1500);
      }
    } catch {
      // clipboard unavailable
    }
  };

  return (
    <div className="min-h-screen bg-[var(--bg)] text-[var(--text)]">
      <header className="sticky top-0 z-30 border-b border-[var(--border-subtle)] bg-[var(--bg)]">
        <div className="mx-auto flex max-w-[1160px] items-center gap-3 sm:gap-5 px-4 sm:px-6 py-3">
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

          <div className="flex-1 min-w-0 max-w-[600px]">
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

          <div className="ml-auto flex items-center">
            <ThemeToggle />
          </div>
        </div>
      </header>

      <main className="mx-auto max-w-[1000px] px-4 sm:px-6 py-6 sm:py-8">
        <button
          type="button"
          onClick={onBack}
          className="mb-5 inline-flex items-center gap-1.5 text-[13px] font-medium text-[var(--text-muted)] hover:text-[var(--text)] cursor-pointer"
        >
          <ArrowLeft className="h-3.5 w-3.5" />
          Back
        </button>

        {loading && (
          <div className="space-y-4">
            <Skeleton className="h-9 w-2/5 bg-[var(--bg-muted)]" />
            <Skeleton className="h-4 w-3/4 bg-[var(--bg-muted)]" />
            <Skeleton className="h-10 w-64 mt-4 bg-[var(--bg-muted)]" />
            <Skeleton className="h-64 w-full mt-4 rounded-2xl bg-[var(--bg-muted)]" />
          </div>
        )}

        {!loading && error && (
          <div className="rounded-2xl border border-[var(--danger-border)] bg-[var(--danger-bg)] p-6 text-[14px] text-[var(--danger-text)]">
            {error}
          </div>
        )}

        {!loading && entity && (
          <div>
            <div className="flex flex-col sm:flex-row sm:items-start sm:justify-between gap-4 pb-6 border-b border-[var(--border-subtle)]">
              <div className="min-w-0">
                <div className="flex flex-wrap items-center gap-2.5">
                  <h1 className="text-[28px] sm:text-[32px] font-semibold tracking-[-0.03em] text-[var(--text)] leading-tight break-words">
                    {entity.label}
                  </h1>
                  <span
                    className={cn(
                      "rounded-full border px-2.5 py-0.5 text-[11.5px] font-medium",
                      kindStyle(entity.kind).badge,
                    )}
                  >
                    {entity.kind}
                  </span>
                  {entity.kg_label && (
                    <span className="inline-flex items-center gap-1 rounded-full border border-[var(--border-subtle)] bg-[var(--bg-subtle)] px-2.5 py-0.5 text-[11.5px] font-medium text-[var(--text-secondary)]">
                      <GitFork className="h-3 w-3 text-[var(--text-faint)]" />
                      {entity.kg_label}
                    </span>
                  )}
                </div>

                <button
                  type="button"
                  onClick={() => void copyText(entity.iri, "iri")}
                  title="Copy IRI"
                  className="mt-2 inline-flex max-w-full items-center gap-1.5 rounded-md py-0.5 text-left font-mono text-[12px] text-[var(--text-muted)] hover:text-[var(--text)] cursor-pointer"
                >
                  <span className="truncate">{entity.iri}</span>
                  {copiedIri ? (
                    <Check className="h-3.5 w-3.5 shrink-0 text-[#1e8e3e] dark:text-[#81c995]" />
                  ) : (
                    <Copy className="h-3.5 w-3.5 shrink-0 text-[var(--text-faint)]" />
                  )}
                </button>

                {entity.types.length > 0 && (
                  <div className="mt-3 flex flex-wrap items-center gap-1.5">
                    {entity.types.map((tp) => (
                      <button
                        key={tp.iri}
                        type="button"
                        onClick={() => onOpenEntity(tp.iri)}
                        className="rounded-full border border-[var(--border-subtle)] bg-[var(--bg-subtle)] px-2.5 py-0.5 text-[11.5px] text-[var(--text-secondary)] hover:border-[var(--border)] hover:bg-[var(--bg-hover)] cursor-pointer"
                      >
                        {tp.label}
                      </button>
                    ))}
                  </div>
                )}
              </div>

              <button
                type="button"
                onClick={() => onAskAi(`Tell me about ${entity.label}`, entity.iri)}
                className="inline-flex h-9 shrink-0 items-center gap-1.5 rounded-full border border-[var(--accent-border)] bg-[var(--accent-soft)] px-4 text-[13px] font-medium text-[var(--accent-text)] transition-opacity hover:opacity-85 cursor-pointer self-start"
              >
                <Sparkles className="h-3.5 w-3.5 text-[var(--accent)]" />
                Ask AI
              </button>
            </div>

            <div className="flex flex-wrap items-center justify-between gap-3 py-4">
              <div className="inline-flex rounded-full bg-[var(--bg-muted)] p-0.5">
                {[
                  { id: "props" as const, label: "Properties", icon: List },
                  { id: "graph" as const, label: "Graph", icon: Box },
                  { id: "turtle" as const, label: "Turtle", icon: Code2 },
                ].map((item) => {
                  const Icon = item.icon;
                  const active = tab === item.id;
                  return (
                    <button
                      key={item.id}
                      type="button"
                      onClick={() => setTab(item.id)}
                      className={cn(
                        "inline-flex items-center gap-1.5 rounded-full px-3.5 py-1.5 text-[13px] font-medium transition-colors cursor-pointer",
                        active
                          ? "bg-[var(--bg-elevated)] text-[var(--text)] shadow-[0_1px_2px_rgba(0,0,0,0.12)]"
                          : "text-[var(--text-muted)] hover:text-[var(--text)]",
                      )}
                    >
                      <Icon className="h-3.5 w-3.5" />
                      {item.label}
                    </button>
                  );
                })}
              </div>

              {tab === "props" && (entity.outgoing.length + entity.incoming.length > 8) && (
                <input
                  type="text"
                  value={filterText}
                  onChange={(e) => setFilterText(e.target.value)}
                  placeholder="Filter properties…"
                  className="h-8 w-52 rounded-full border border-[var(--border)] bg-[var(--bg-elevated)] px-3.5 text-[12.5px] text-[var(--text)] outline-none placeholder:text-[var(--text-faint)] focus:border-[var(--accent)]"
                />
              )}
            </div>

            {tab === "props" && (
              <div className="space-y-8">
                <section className="overflow-hidden rounded-2xl border border-[var(--border-subtle)] bg-[var(--bg-elevated)]">
                  <div className="divide-y divide-[var(--border-subtle)]">
                    {filteredOutgoing.length === 0 ? (
                      <div className="px-5 py-8 text-center text-[13.5px] text-[var(--text-faint)]">
                        No matching properties.
                      </div>
                    ) : (
                      filteredOutgoing.map((t, idx) => (
                        <div
                          key={`${t.predicate}-${idx}`}
                          className="grid grid-cols-1 sm:grid-cols-[220px_1fr] gap-1 sm:gap-4 px-5 py-3 text-[14px]"
                        >
                          <div className="font-mono text-[12.5px] text-[var(--text-muted)] truncate" title={t.predicate}>
                            {t.predicate_label}
                          </div>
                          <div className="min-w-0 break-words">
                            {t.is_literal ? (
                              <span className="text-[var(--text)]">{t.object}</span>
                            ) : (
                              <button
                                type="button"
                                onClick={() => onOpenEntity(t.object)}
                                className="text-left font-medium text-[var(--link)] hover:underline break-words cursor-pointer"
                                title={t.object}
                              >
                                {t.object_label}
                                {t.object_label !== t.object && (
                                  <span className="ml-2 font-mono text-[11px] font-normal text-[var(--text-faint)]">
                                    {formatIriShort(t.object, 38)}
                                  </span>
                                )}
                              </button>
                            )}
                          </div>
                        </div>
                      ))
                    )}
                  </div>
                </section>

                {filteredCrossKg.length > 0 && (
                  <section>
                    <h2 className="mb-3 flex items-center gap-1.5 text-[13px] font-semibold text-[var(--text-muted)]">
                      <GitFork className="h-3.5 w-3.5 text-[#1e8e3e] dark:text-[#81c995]" />
                      Cross-KG Links ({filteredCrossKg.length})
                    </h2>
                    <div className="overflow-hidden rounded-2xl border border-[var(--border-subtle)] bg-[var(--bg-elevated)] divide-y divide-[var(--border-subtle)]">
                      {filteredCrossKg.map((lk) => (
                        <div
                          key={lk.target_iri}
                          className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-2 px-5 py-3.5 text-[14px]"
                        >
                          <div className="min-w-0">
                            <div className="flex flex-wrap items-center gap-2">
                              <button
                                type="button"
                                onClick={() => onOpenEntity(lk.target_iri)}
                                className="text-left font-medium text-[var(--link)] hover:underline truncate cursor-pointer"
                                title={lk.target_iri}
                              >
                                {lk.target_label}
                              </button>
                              <span className="rounded-full border border-[var(--border-subtle)] bg-[var(--bg-subtle)] px-2 py-0 text-[10.5px] font-medium text-[var(--text-secondary)]">
                                {lk.target_kg_label}
                              </span>
                            </div>
                            <div className="mt-1 flex flex-wrap items-center gap-2 font-mono text-[11px] text-[var(--text-faint)]">
                              <span>{lk.method.split("+").join(" · ")}</span>
                              {lk.evidence && (
                                <>
                                  <span>•</span>
                                  <span className="truncate max-w-[420px]" title={lk.evidence}>{formatEvidence(lk.evidence)}</span>
                                </>
                              )}
                            </div>
                          </div>
                          <div className="flex shrink-0 items-center gap-2">
                            <span
                              className={cn(
                                "rounded-full border px-2 py-0.5 text-[10.5px] font-medium",
                                lk.relation === "bridge"
                                  ? "border-[var(--success-border)] bg-[var(--success-bg)] text-[var(--success-text)]"
                                  : lk.relation === "closeMatch"
                                    ? "border-[var(--accent-border)] bg-[var(--accent-soft)] text-[var(--accent-text)]"
                                    : "border-[var(--border-subtle)] bg-[var(--bg-subtle)] text-[var(--text-secondary)]",
                              )}
                              title={relationInfo(lk.relation).hint}
                            >
                              {relationInfo(lk.relation).label}
                            </span>
                            <span className="w-10 text-right font-mono text-[12px] font-medium text-[var(--text-secondary)]">
                              {Math.round(lk.score * 100)}%
                            </span>
                          </div>
                        </div>
                      ))}
                    </div>
                  </section>
                )}

                {filteredIncoming.length > 0 && (
                  <section>
                    <h2 className="mb-3 text-[13px] font-semibold text-[var(--text-muted)]">
                      Referenced by ({filteredIncoming.length})
                    </h2>
                    <div className="overflow-hidden rounded-2xl border border-[var(--border-subtle)] bg-[var(--bg-elevated)] divide-y divide-[var(--border-subtle)]">
                      {filteredIncoming.map((t, idx) => (
                        <div
                          key={`${t.subject}-${t.predicate}-${idx}`}
                          className="grid grid-cols-1 sm:grid-cols-[1fr_200px] gap-1 sm:gap-4 px-5 py-3 text-[14px]"
                        >
                          <button
                            type="button"
                            onClick={() => onOpenEntity(t.subject)}
                            className="text-left font-medium text-[var(--link)] hover:underline truncate cursor-pointer"
                            title={t.subject}
                          >
                            {t.subject_label}
                          </button>
                          <span className="font-mono text-[12px] text-[var(--text-faint)] sm:text-right truncate" title={t.predicate}>
                            {t.predicate_label}
                          </span>
                        </div>
                      ))}
                    </div>
                  </section>
                )}
              </div>
            )}

            {tab === "graph" && (
              <div>
                {entity.graph.nodes.length > 1 ? (
                  <div className="[&>div>div:first-child]:h-[460px]">
                    <EntityGraph3D
                      nodes={entity.graph.nodes}
                      edges={entity.graph.edges}
                      onSelectNode={onOpenEntity}
                    />
                  </div>
                ) : (
                  <div className="flex h-[280px] items-center justify-center rounded-2xl border border-dashed border-[var(--border)] text-[14px] text-[var(--text-faint)]">
                    No linked entities
                  </div>
                )}
              </div>
            )}

            {tab === "turtle" && (
              <div className="relative overflow-hidden rounded-2xl border border-[var(--border-subtle)] bg-[var(--bg-subtle)]">
                <button
                  type="button"
                  onClick={() => void copyText(turtleText, "ttl")}
                  className="absolute right-3 top-3 inline-flex items-center gap-1.5 rounded-full border border-[var(--border)] bg-[var(--bg-elevated)] px-3 py-1 text-[12px] font-medium text-[var(--text)] hover:bg-[var(--bg-hover)] cursor-pointer"
                >
                  {copiedTtl ? <Check className="h-3.5 w-3.5 text-[#1e8e3e] dark:text-[#81c995]" /> : <Copy className="h-3.5 w-3.5" />}
                  {copiedTtl ? "Copied" : "Copy"}
                </button>
                <pre className="overflow-x-auto p-5 pr-24 font-mono text-[12.5px] leading-[1.65] text-[var(--text)]">
                  {turtleText}
                </pre>
              </div>
            )}

            {entity.source_file && (
              <footer className="mt-8 border-t border-[var(--border-subtle)] pt-4 font-mono text-[11.5px] text-[var(--text-faint)]">
                {entity.source_file}
              </footer>
            )}
          </div>
        )}
      </main>
    </div>
  );
}
