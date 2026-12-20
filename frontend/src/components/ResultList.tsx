import { useEffect, useRef } from "react";
import gsap from "gsap";
import { ArrowRight, ExternalLink, FileCode2, Globe } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { cn, formatIriShort, kindStyle } from "@/lib/utils";
import type { ActiveTab, KGEntityHit, TripleRow, WikidataHit } from "@/types";

interface ResultListProps {
  activeTab: ActiveTab;
  results: KGEntityHit[];
  total: number;
  facets: Record<string, number>;
  selectedKind: string;
  onKindChange: (kind: string) => void;
  selectedIri: string | null;
  onSelectEntity: (iri: string) => void;
  wikidata: WikidataHit[];
  triples: TripleRow[];
  exactIriMatch: string | null;
}

export function ResultList({
  activeTab,
  results,
  total,
  facets,
  selectedKind,
  onKindChange,
  selectedIri,
  onSelectEntity,
  wikidata,
  triples,
  exactIriMatch,
}: ResultListProps) {
  const listRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const ctx = gsap.context(() => {
      gsap.fromTo(
        ".et-result-card",
        { y: 10, opacity: 0 },
        { y: 0, opacity: 1, duration: 0.35, stagger: 0.035, ease: "power2.out", clearProps: "transform" },
      );
    }, listRef);
    return () => ctx.revert();
  }, [activeTab, results, triples, wikidata]);

  if (activeTab === "triples") {
    return (
      <div ref={listRef} className="space-y-3">
        <div className="text-xs text-slate-500">Showing {triples.length} matching RDF triples</div>
        {triples.length === 0 ? (
          <div className="rounded-xl border border-slate-200 bg-slate-50/70 p-8 text-center">
            <p className="text-sm font-medium text-slate-700">No matching triples found.</p>
            <p className="mt-1 text-xs text-slate-500">
              Try a predicate or class name (e.g. <span className="font-mono">ADM1</span>,{" "}
              <span className="font-mono">ElectricityConnection</span>).
            </p>
          </div>
        ) : (
          <div className="overflow-hidden rounded-xl border border-slate-200 bg-white">
            <div className="overflow-x-auto">
              <table className="w-full text-left text-xs">
                <thead className="border-b border-slate-200 bg-slate-50 text-[11px] font-semibold uppercase tracking-wider text-slate-500">
                  <tr>
                    <th className="px-4 py-2.5">Subject</th>
                    <th className="px-3 py-2.5">Predicate</th>
                    <th className="px-4 py-2.5">Object</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-100">
                  {triples.map((t, idx) => (
                    <tr key={`${t.subject}-${t.predicate}-${idx}`} className="et-result-card hover:bg-slate-50/80">
                      <td className="px-4 py-2.5 align-top">
                        <button
                          type="button"
                          onClick={() => onSelectEntity(t.subject)}
                          className="font-medium text-amber-700 hover:underline text-left cursor-pointer"
                        >
                          {t.subject_label}
                        </button>
                        <div className="font-mono text-[10px] text-slate-400 truncate max-w-[220px]">
                          {formatIriShort(t.subject, 42)}
                        </div>
                      </td>
                      <td className="px-3 py-2.5 align-top font-mono text-[11px] text-slate-600">
                        {t.predicate_label}
                      </td>
                      <td className="px-4 py-2.5 align-top">
                        {t.is_literal ? (
                          <span className="text-slate-800">{t.object}</span>
                        ) : (
                          <button
                            type="button"
                            onClick={() => onSelectEntity(t.object)}
                            className="inline-flex items-center gap-1 font-medium text-sky-700 hover:underline text-left cursor-pointer"
                          >
                            {t.object_label}
                            <ArrowRight className="h-3 w-3 opacity-50" />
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

  if (activeTab === "wikidata") {
    return (
      <div ref={listRef} className="space-y-3">
        <div className="text-xs text-slate-500">
          {wikidata.length} Wikidata entities matched
        </div>
        {wikidata.length === 0 ? (
          <div className="rounded-xl border border-slate-200 bg-slate-50/70 p-8 text-center">
            <p className="text-sm font-medium text-slate-700">No Wikidata matches for this query.</p>
            <p className="mt-1 text-xs text-slate-500">
              Try a plain entity name such as <span className="font-mono">Chittagong</span> or{" "}
              <span className="font-mono">Dhaka</span> (full IRIs skip Wikidata lookup).
            </p>
          </div>
        ) : (
          wikidata.map((wd) => (
            <a
              key={wd.id}
              href={wd.url}
              target="_blank"
              rel="noreferrer"
              className="et-result-card group block rounded-xl border border-slate-200 bg-white p-4 transition-all hover:border-slate-300 hover:shadow-xs"
            >
              <div className="flex items-center justify-between gap-2">
                <div className="flex items-center gap-2">
                  <Globe className="h-4 w-4 text-emerald-600" />
                  <h3 className="text-[15px] font-medium text-slate-900 group-hover:text-amber-700">
                    {wd.label}
                  </h3>
                  <Badge variant="outline" className="font-mono text-[10px]">
                    {wd.id}
                  </Badge>
                </div>
                <ExternalLink className="h-3.5 w-3.5 text-slate-300 group-hover:text-slate-600" />
              </div>
              {wd.description && <p className="mt-1.5 text-sm text-slate-600">{wd.description}</p>}
              {wd.aliases.length > 0 && (
                <div className="mt-2 flex flex-wrap gap-1">
                  {wd.aliases.slice(0, 4).map((a) => (
                    <span key={a} className="rounded bg-slate-100 px-1.5 py-0.5 text-[10px] text-slate-500">
                      {a}
                    </span>
                  ))}
                </div>
              )}
            </a>
          ))
        )}
      </div>
    );
  }

  // "all" or "entities"
  const facetEntries = Object.entries(facets);

  return (
    <div ref={listRef} className="space-y-4">
      {/* Meta + kind filter pills */}
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="text-xs text-slate-500">
          About <span className="font-medium text-slate-800">{total.toLocaleString()}</span> KG entities matched
          {exactIriMatch && (
            <span className="ml-2 inline-flex items-center gap-1 rounded-full border border-emerald-200 bg-emerald-50 px-2 py-0.5 text-[10px] font-medium text-emerald-700">
              Exact IRI match
            </span>
          )}
        </div>

        {facetEntries.length > 1 && (
          <div className="flex flex-wrap items-center gap-1.5">
            <button
              type="button"
              onClick={() => onKindChange("All")}
              className={cn(
                "rounded-full border px-2.5 py-0.5 text-[11px] font-medium transition-colors cursor-pointer",
                selectedKind === "All"
                  ? "border-slate-900 bg-slate-900 text-white"
                  : "border-slate-200 bg-white text-slate-600 hover:bg-slate-50",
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
                  "rounded-full border px-2.5 py-0.5 text-[11px] font-medium transition-colors cursor-pointer",
                  selectedKind === kind
                    ? "border-amber-600 bg-amber-600 text-white"
                    : "border-slate-200 bg-white text-slate-600 hover:bg-slate-50",
                )}
              >
                {kind} <span className="opacity-70">{count}</span>
              </button>
            ))}
          </div>
        )}
      </div>

      {/* Entity result cards */}
      {results.length === 0 ? (
        <div className="rounded-xl border border-slate-200 bg-slate-50/70 p-10 text-center">
          <p className="text-sm font-medium text-slate-700">No Knowledge Graph entities matched.</p>
          <p className="mt-1 text-xs text-slate-500">
            Try a shorter label (e.g. <span className="font-mono">ADM1</span>, <span className="font-mono">Sex</span>),
            a division name, or paste a canonical IRI.
          </p>
        </div>
      ) : (
        <div className="space-y-3">
          {results.map((item) => {
            const style = kindStyle(item.kind);
            const active = selectedIri === item.iri;
            return (
              <article
                key={item.iri}
                onClick={() => onSelectEntity(item.iri)}
                className={cn(
                  "et-result-card group rounded-xl border p-4 transition-all cursor-pointer",
                  active
                    ? "border-amber-400 bg-amber-50/35 shadow-[0_2px_10px_rgba(217,119,6,0.08)]"
                    : "border-transparent bg-white hover:border-slate-200 hover:bg-slate-50/60",
                )}
              >
                <div className="flex items-center gap-2 font-mono text-[11px] text-slate-500">
                  <span className={cn("h-1.5 w-1.5 rounded-full shrink-0", style.dot)} />
                  <span className="truncate">{formatIriShort(item.iri, 82)}</span>
                </div>

                <div className="mt-1 flex flex-wrap items-center gap-2">
                  <h3 className="text-[17px] font-medium tracking-tight text-amber-800 group-hover:underline">
                    {item.label}
                  </h3>
                  <span className={cn("rounded-full border px-2 py-0 text-[10px] font-medium", style.badge)}>
                    {item.kind}
                  </span>
                  {item.match_type === "exact_iri" && (
                    <Badge variant="success" className="text-[10px] py-0">
                      Exact IRI
                    </Badge>
                  )}
                </div>

                {item.snippets.length > 0 && (
                  <p className="mt-1.5 text-[13px] leading-relaxed text-slate-600 line-clamp-2">
                    {item.snippets.join("  ·  ")}
                  </p>
                )}

                <div className="mt-2 flex items-center gap-3 text-[11px] text-slate-400">
                  <span className="inline-flex items-center gap-1 truncate max-w-[360px]">
                    <FileCode2 className="h-3 w-3 shrink-0" />
                    {item.source_file}
                  </span>
                  <span>{item.triple_count} triples</span>
                </div>
              </article>
            );
          })}
        </div>
      )}

      {/* Compact Wikidata strip inside "All" tab */}
      {activeTab === "all" && wikidata.length > 0 && (
        <section className="pt-4 border-t border-slate-200">
          <div className="mb-2.5 flex items-center gap-1.5 text-xs font-semibold text-slate-700">
            <Globe className="h-3.5 w-3.5 text-emerald-600" />
            Related on Wikidata
          </div>
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5">
            {wikidata.slice(0, 4).map((wd) => (
              <a
                key={wd.id}
                href={wd.url}
                target="_blank"
                rel="noreferrer"
                className="group rounded-lg border border-slate-200 bg-white p-3 transition-colors hover:border-slate-300 hover:bg-slate-50"
              >
                <div className="flex items-center justify-between gap-2">
                  <span className="truncate text-sm font-medium text-slate-900 group-hover:text-amber-700">
                    {wd.label}
                  </span>
                  <span className="font-mono text-[10px] text-slate-400">{wd.id}</span>
                </div>
                {wd.description && (
                  <p className="mt-0.5 line-clamp-2 text-xs text-slate-500">{wd.description}</p>
                )}
              </a>
            ))}
          </div>
        </section>
      )}
    </div>
  );
}
