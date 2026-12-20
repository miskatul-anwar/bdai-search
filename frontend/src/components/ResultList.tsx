import { useEffect, useRef } from "react";
import gsap from "gsap";
import { ArrowRight, GitFork } from "lucide-react";
import { cn, formatIriShort, kindStyle } from "@/lib/utils";
import type { ActiveTab, FederationInfo, KGEntityHit, KgFacet, TripleRow } from "@/types";

interface ResultListProps {
  activeTab: ActiveTab;
  results: KGEntityHit[];
  total: number;
  facets: Record<string, number>;
  selectedKind: string;
  onKindChange: (kind: string) => void;
  kgFacets?: KgFacet[];
  selectedKg?: string;
  onKgChange?: (kg: string) => void;
  federation?: FederationInfo | null;
  selectedIri: string | null;
  onSelectEntity: (iri: string) => void;
  triples: TripleRow[];
  exactIriMatch: string | null;
}

export function ResultList({
  activeTab,
  results,
  total: _total,
  facets,
  selectedKind,
  onKindChange,
  kgFacets = [],
  selectedKg = "All",
  onKgChange,
  federation,
  selectedIri,
  onSelectEntity,
  triples,
  exactIriMatch,
}: ResultListProps) {
  const listRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const ctx = gsap.context(() => {
      gsap.fromTo(
        ".et-result-row",
        { y: 4, opacity: 0 },
        { y: 0, opacity: 1, duration: 0.2, stagger: 0.02, ease: "power1.out", clearProps: "transform" },
      );
    }, listRef);
    return () => ctx.revert();
  }, [activeTab, results, triples]);

  if (activeTab === "triples") {
    return (
      <div ref={listRef} className="space-y-4">
        {triples.length === 0 ? (
          <div className="py-10 text-center text-[14px] text-[var(--text-muted)]">
            No triples found.
          </div>
        ) : (
          <div className="overflow-hidden rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-elevated)]">
            <div className="overflow-x-auto">
              <table className="w-full text-left text-[13px]">
                <thead className="border-b border-[var(--border-subtle)] bg-[var(--bg-subtle)] text-[12px] font-medium text-[var(--text-muted)]">
                  <tr>
                    <th className="px-4 py-2.5">Subject</th>
                    <th className="px-3 py-2.5">Predicate</th>
                    <th className="px-4 py-2.5">Object</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-[var(--border-subtle)]">
                  {triples.map((t, idx) => (
                    <tr key={`${t.subject}-${t.predicate}-${idx}`} className="et-result-row hover:bg-[var(--bg-subtle)]">
                      <td className="px-4 py-2.5 align-top">
                        <button
                          type="button"
                          onClick={() => onSelectEntity(t.subject)}
                          className="text-left font-medium text-[var(--link)] hover:underline cursor-pointer"
                        >
                          {t.subject_label}
                        </button>
                      </td>
                      <td className="px-3 py-2.5 align-top font-mono text-[12px] text-[var(--text-muted)]">
                        {t.predicate_label}
                      </td>
                      <td className="px-4 py-2.5 align-top">
                        {t.is_literal ? (
                          <span className="text-[var(--text)]">{t.object}</span>
                        ) : (
                          <button
                            type="button"
                            onClick={() => onSelectEntity(t.object)}
                            className="inline-flex items-center gap-1 text-left font-medium text-[var(--link)] hover:underline cursor-pointer"
                          >
                            {t.object_label}
                            <ArrowRight className="h-3 w-3 opacity-60" />
                          </button>
                        )}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        )}
      </div>
    );
  }

  const facetEntries = Object.entries(facets);
  const visibleKgFacets = kgFacets.slice(0, 8);

  return (
    <div ref={listRef} className="space-y-5">
      {(facetEntries.length > 1 || exactIriMatch || visibleKgFacets.length > 1) && (
        <div className="space-y-2.5">
          {(facetEntries.length > 1 || exactIriMatch) && (
            <div className="flex flex-wrap items-center gap-2">
              {exactIriMatch && (
                <span className="inline-flex items-center rounded-full border border-[var(--success-border)] bg-[var(--success-bg)] px-2.5 py-0.5 text-[11px] font-medium text-[var(--success-text)]">
                  Exact IRI
                </span>
              )}
              {facetEntries.length > 1 && (
                <>
                  <button
                    type="button"
                    onClick={() => onKindChange("All")}
                    className={cn(
                      "rounded-full border px-3 py-1 text-[12px] font-medium transition-colors cursor-pointer",
                      selectedKind === "All"
                        ? "border-[var(--accent-border)] bg-[var(--accent-soft)] text-[var(--accent-text)]"
                        : "border-[var(--border-subtle)] bg-[var(--bg-elevated)] text-[var(--text-secondary)] hover:bg-[var(--bg-hover)]",
                    )}
                  >
                    All
                  </button>
                  {facetEntries.map(([kind, count]) => (
                    <button
                      key={kind}
                      type="button"
                      onClick={() => onKindChange(kind)}
                      className={cn(
                        "rounded-full border px-3 py-1 text-[12px] font-medium transition-colors cursor-pointer",
                        selectedKind === kind
                          ? "border-[var(--accent-border)] bg-[var(--accent-soft)] text-[var(--accent-text)]"
                          : "border-[var(--border-subtle)] bg-[var(--bg-elevated)] text-[var(--text-secondary)] hover:bg-[var(--bg-hover)]",
                      )}
                    >
                      {kind} <span className="font-normal opacity-65">{count}</span>
                    </button>
                  ))}
                </>
              )}
            </div>
          )}

          {visibleKgFacets.length > 1 && onKgChange && (
            <div className="flex flex-wrap items-center gap-1.5">
              <span
                className="inline-flex items-center gap-1 pr-1 text-[11px] font-medium text-[var(--text-faint)]"
                title={federation ? `${federation.matched_kgs} KGs matched (${federation.strategy})` : "Federated KGs"}
              >
                <GitFork className="h-3 w-3" />
                KGs
              </span>
              <button
                type="button"
                onClick={() => onKgChange("All")}
                className={cn(
                  "rounded-full border px-2.5 py-0.5 text-[11.5px] font-medium transition-colors cursor-pointer",
                  selectedKg === "All"
                    ? "border-[var(--success-border)] bg-[var(--success-bg)] text-[var(--success-text)]"
                    : "border-[var(--border-subtle)] bg-[var(--bg-elevated)] text-[var(--text-secondary)] hover:bg-[var(--bg-hover)]",
                )}
              >
                All KGs
              </button>
              {visibleKgFacets.map((kf) => (
                <button
                  key={kf.kg_id}
                  type="button"
                  onClick={() => onKgChange(kf.kg_id)}
                  className={cn(
                    "rounded-full border px-2.5 py-0.5 text-[11.5px] font-medium transition-colors cursor-pointer",
                    selectedKg === kf.kg_id
                      ? "border-[var(--success-border)] bg-[var(--success-bg)] text-[var(--success-text)]"
                      : "border-[var(--border-subtle)] bg-[var(--bg-elevated)] text-[var(--text-secondary)] hover:bg-[var(--bg-hover)]",
                  )}
                >
                  {kf.label} <span className="font-normal opacity-65">{kf.count}</span>
                </button>
              ))}
            </div>
          )}
        </div>
      )}

      {results.length === 0 ? (
        <div className="py-10 text-center text-[14px] text-[var(--text-muted)]">
          No matching entities.
        </div>
      ) : (
        <div className="space-y-6 pt-0.5">
          {results.map((item) => {
            const style = kindStyle(item.kind);
            const active = selectedIri === item.iri;
            const linked = item.linked_kgs ?? [];
            return (
              <article
                key={item.iri}
                onClick={() => onSelectEntity(item.iri)}
                className={cn(
                  "et-result-row group cursor-pointer transition-colors",
                  active && "border-l-[2.5px] border-[var(--accent)] pl-3.5 -ml-[16px]",
                )}
              >
                <div className="flex flex-wrap items-center gap-2 text-[11.5px] text-[var(--text-muted)]">
                  <span className={cn("h-1.5 w-1.5 rounded-full shrink-0", style.dot)} aria-hidden="true" />
                  <span className="truncate max-w-[440px] font-mono">{formatIriShort(item.iri, 66)}</span>
                  {item.kg_label && (
                    <span className="rounded-full border border-[var(--border-subtle)] bg-[var(--bg-subtle)] px-2 py-0 text-[10.5px] font-medium text-[var(--text-secondary)]">
                      {item.kg_label}
                    </span>
                  )}
                  {item.match_type === "cross_kg" && (
                    <span
                      className="rounded-full border border-[var(--success-border)] bg-[var(--success-bg)] px-2 py-0 text-[10.5px] font-medium text-[var(--success-text)]"
                      title={
                        item.via_link
                          ? `Linked from ${item.via_link.source_label} (${item.via_link.source_kg_label})`
                          : "Cross-KG expanded match"
                      }
                    >
                      Cross-KG
                    </span>
                  )}
                </div>

                <h3 className="mt-0.5 text-[19px] leading-[1.3] font-medium text-[var(--link)] group-hover:underline">
                  {item.label}
                </h3>

                {item.snippets.length > 0 && (
                  <p className="mt-1 text-[13.5px] leading-[1.6] text-[var(--text-secondary)] line-clamp-2">
                    {item.snippets.join(" · ")}
                  </p>
                )}

                {linked.length > 0 && (
                  <div className="mt-1.5 flex flex-wrap items-center gap-1.5">
                    <span className="inline-flex items-center gap-1 text-[11px] text-[var(--text-faint)]">
                      <GitFork className="h-3 w-3" />
                      Linked:
                    </span>
                    {linked.slice(0, 2).map((lk) => (
                      <button
                        key={lk.target_iri}
                        type="button"
                        onClick={(e) => {
                          e.stopPropagation();
                          onSelectEntity(lk.target_iri);
                        }}
                        className="inline-flex max-w-[300px] items-center gap-1 rounded-full border border-[var(--border-subtle)] bg-[var(--bg-elevated)] px-2 py-0.5 text-[11px] text-[var(--text-secondary)] transition-colors hover:border-[var(--accent-border)] hover:text-[var(--link)] cursor-pointer"
                        title={`${lk.target_label} (${lk.target_kg_label} · ${lk.relation})`}
                      >
                        <span className="truncate font-medium">{lk.target_label}</span>
                        <span className="shrink-0 text-[10px] text-[var(--text-faint)]">{lk.target_kg_label}</span>
                      </button>
                    ))}
                  </div>
                )}
              </article>
            );
          })}
        </div>
      )}
    </div>
  );
}
