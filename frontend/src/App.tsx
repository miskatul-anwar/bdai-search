import { useCallback, useEffect, useRef, useState } from "react";
import { fetchEntity, fetchOllamaHealth, fetchStats, fetchTriples, generateAiOverview, searchAll } from "@/api";
import { AiOverviewCard } from "@/components/AiOverviewCard";
import { HomeView } from "@/components/HomeView";
import { KnowledgePanel } from "@/components/KnowledgePanel";
import { ResultList } from "@/components/ResultList";
import { SerpHeader } from "@/components/SerpHeader";
import { Skeleton } from "@/components/ui/skeleton";
import type {
  ActiveTab,
  AiOverviewResponse,
  EntityDetail,
  OllamaHealth,
  SearchResponse,
  StatsResponse,
  TripleRow,
} from "@/types";

export function App() {
  const [mode, setMode] = useState<"home" | "serp">("home");
  const [queryInput, setQueryInput] = useState("");
  const [activeQuery, setActiveQuery] = useState("");
  const [activeTab, setActiveTab] = useState<ActiveTab>("all");
  const [selectedKind, setSelectedKind] = useState("All");

  const [stats, setStats] = useState<StatsResponse | null>(null);
  const [ollamaHealth, setOllamaHealth] = useState<OllamaHealth | null>(null);
  const [model, setModel] = useState("flint:latest");

  const [searchData, setSearchData] = useState<SearchResponse | null>(null);
  const [unfilteredTotal, setUnfilteredTotal] = useState(0);
  const [searchLoading, setSearchLoading] = useState(false);
  const [searchError, setSearchError] = useState<string | null>(null);

  const [triples, setTriples] = useState<TripleRow[]>([]);
  const [selectedIri, setSelectedIri] = useState<string | null>(null);
  const [entityDetail, setEntityDetail] = useState<EntityDetail | null>(null);
  const [entityLoading, setEntityLoading] = useState(false);
  const [entityError, setEntityError] = useState<string | null>(null);

  const [overview, setOverview] = useState<AiOverviewResponse | null>(null);
  const [overviewLoading, setOverviewLoading] = useState(false);
  const [overviewError, setOverviewError] = useState<string | null>(null);

  const entityAbortRef = useRef<AbortController | null>(null);
  const overviewAbortRef = useRef<AbortController | null>(null);

  // Initial stats + Ollama tunnel health
  useEffect(() => {
    fetchStats()
      .then((s) => {
        setStats(s);
        if (s.ollama.default_model) setModel(s.ollama.default_model);
      })
      .catch(() => {});

    fetchOllamaHealth()
      .then((h) => {
        setOllamaHealth(h);
        if (h.default_model) setModel(h.default_model);
      })
      .catch(() => {});
  }, []);

  const syncUrl = useCallback(
    (q: string | null, tab: ActiveTab = "all", iri: string | null = null, replace = false) => {
      const params = new URLSearchParams();
      if (q) {
        params.set("q", q);
        if (tab !== "all") params.set("tab", tab);
        if (iri) params.set("iri", iri);
      }
      const next = q ? `/?${params.toString()}` : "/";
      if (window.location.pathname + window.location.search === next) return;
      if (replace) {
        window.history.replaceState(null, "", next);
      } else {
        window.history.pushState(null, "", next);
      }
    },
    [],
  );

  const loadEntity = useCallback(
    async (iri: string, pushHistory = false) => {
      entityAbortRef.current?.abort();
      const ac = new AbortController();
      entityAbortRef.current = ac;
      setSelectedIri(iri);
      if (pushHistory && activeQuery) syncUrl(activeQuery, activeTab, iri);
      setEntityLoading(true);
      setEntityError(null);
      try {
        const detail = await fetchEntity(iri, ac.signal);
        setEntityDetail(detail);
      } catch (err) {
        if ((err as Error).name !== "AbortError") {
          setEntityError((err as Error).message || "Failed to load entity.");
          setEntityDetail(null);
        }
      } finally {
        if (!ac.signal.aborted) setEntityLoading(false);
      }
    },
    [activeQuery, activeTab, syncUrl],
  );

  const loadOverview = useCallback(
    async (q: string, chosenModel?: string) => {
      overviewAbortRef.current?.abort();
      const ac = new AbortController();
      overviewAbortRef.current = ac;
      setOverviewLoading(true);
      setOverviewError(null);
      try {
        const res = await generateAiOverview(q, chosenModel ?? model, ac.signal);
        setOverview(res);
      } catch (err) {
        if ((err as Error).name !== "AbortError") {
          setOverviewError((err as Error).message || "AI overview unavailable.");
        }
      } finally {
        if (!ac.signal.aborted) setOverviewLoading(false);
      }
    },
    [model],
  );

  const executeSearch = useCallback(
    async (q: string, kind = "All", opts?: { fromHistory?: boolean; tab?: ActiveTab; iri?: string | null }) => {
      const trimmed = q.trim();
      if (!trimmed) return;

      const nextTab = opts?.tab ?? "all";
      setMode("serp");
      setActiveTab(nextTab);
      setQueryInput(trimmed);
      setActiveQuery(trimmed);
      setSelectedKind(kind);
      setSearchLoading(true);
      setSearchError(null);
      setOverview(null);
      setOverviewError(null);
      if (!opts?.fromHistory) syncUrl(trimmed, nextTab, opts?.iri ?? null);

      try {
        const [sRes, tRes] = await Promise.all([
          searchAll(trimmed, kind === "All" ? null : kind, 25, 0),
          fetchTriples(trimmed, 60).catch(() => ({ query: trimmed, total: 0, triples: [] })),
        ]);
        setSearchData(sRes);
        if (kind === "All") setUnfilteredTotal(sRes.total);
        setTriples(tRes.triples);

        // Automatically open Knowledge Panel for requested IRI, exact IRI match, or top hit
        const topIri = opts?.iri ?? sRes.exact_iri_match ?? sRes.results[0]?.iri ?? null;
        if (topIri) {
          void loadEntity(topIri, false);
        } else {
          setSelectedIri(null);
          setEntityDetail(null);
        }

        // Skip LLM call when zero KG and zero Wikidata matches exist
        if (sRes.total === 0 && sRes.wikidata.length === 0) {
          overviewAbortRef.current?.abort();
          setOverviewLoading(false);
          setOverview({
            query: trimmed,
            model,
            text: `No matching entities or Wikidata records were found for "${trimmed}". Try a broader label, a dimension name (such as ADM1, Sex, or Residence), or a canonical IRI.`,
            citations: [],
            total_duration_ms: null,
          });
        } else {
          void loadOverview(trimmed, model);
        }
      } catch (err) {
        setSearchError((err as Error).message || "Search failed.");
      } finally {
        setSearchLoading(false);
      }
    },
    [loadEntity, loadOverview, model, syncUrl],
  );

  // Restore query/tab/IRI on initial page load & handle browser Back/Forward
  useEffect(() => {
    const applyFromUrl = () => {
      const params = new URLSearchParams(window.location.search);
      const q = params.get("q");
      const rawTab = params.get("tab") as ActiveTab | null;
      const tab: ActiveTab =
        rawTab && ["all", "entities", "triples", "wikidata"].includes(rawTab) ? rawTab : "all";
      const iri = params.get("iri");
      if (q && q.trim()) {
        void executeSearch(q, "All", { fromHistory: true, tab, iri });
      } else {
        overviewAbortRef.current?.abort();
        entityAbortRef.current?.abort();
        setMode("home");
        setActiveTab("all");
        setQueryInput("");
        setActiveQuery("");
        setSearchData(null);
        setUnfilteredTotal(0);
        setSelectedIri(null);
        setEntityDetail(null);
        setOverview(null);
      }
    };

    if (window.location.search) {
      applyFromUrl();
    }
    window.addEventListener("popstate", applyFromUrl);
    return () => window.removeEventListener("popstate", applyFromUrl);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const handleKindChange = useCallback(
    async (kind: string) => {
      if (!activeQuery) return;
      setSelectedKind(kind);
      setSearchLoading(true);
      try {
        const sRes = await searchAll(activeQuery, kind === "All" ? null : kind, 25, 0);
        setSearchData(sRes);
      } catch (err) {
        setSearchError((err as Error).message || "Filter failed.");
      } finally {
        setSearchLoading(false);
      }
    },
    [activeQuery],
  );

  const handleSelectEntityFromBar = useCallback(
    (iri: string) => {
      void executeSearch(iri, "All");
    },
    [executeSearch],
  );

  const handleGoHome = useCallback(() => {
    overviewAbortRef.current?.abort();
    entityAbortRef.current?.abort();
    setMode("home");
    setActiveTab("all");
    setQueryInput("");
    setActiveQuery("");
    setSearchData(null);
    setUnfilteredTotal(0);
    setSelectedIri(null);
    setEntityDetail(null);
    setOverview(null);
    setOverviewError(null);
    syncUrl(null);
  }, [syncUrl]);

  if (mode === "home") {
    return (
      <HomeView
        query={queryInput}
        onQueryChange={setQueryInput}
        onSearch={(q) => void executeSearch(q, "All")}
        onSelectEntity={handleSelectEntityFromBar}
        stats={stats}
        ollamaHealth={ollamaHealth}
        model={model}
      />
    );
  }

  return (
    <div className="min-h-screen bg-[#fafbfc] text-slate-900">
      <SerpHeader
        query={queryInput}
        onQueryChange={setQueryInput}
        onSearch={(q) => void executeSearch(q, "All")}
        onSelectEntity={handleSelectEntityFromBar}
        onGoHome={handleGoHome}
        activeTab={activeTab}
        onTabChange={(tab) => {
          setActiveTab(tab);
          if (activeQuery) syncUrl(activeQuery, tab, selectedIri, true);
        }}
        model={model}
        onModelChange={(m) => {
          setModel(m);
          if (activeQuery && (searchData?.total || searchData?.wikidata.length)) {
            void loadOverview(activeQuery, m);
          }
        }}
        ollamaHealth={ollamaHealth}
        counts={{
          entities: unfilteredTotal,
          triples: triples.length,
          wikidata: searchData?.wikidata.length ?? 0,
        }}
      />

      <main className="mx-auto max-w-[1400px] px-5 py-6">
        <div className="grid grid-cols-1 md:grid-cols-[minmax(0,1fr)_350px] lg:grid-cols-[minmax(0,1fr)_390px] xl:grid-cols-[minmax(0,1fr)_420px] gap-6 items-start">
          {/* Primary results column */}
          <div className="min-w-0">
            {activeTab === "all" && (
              <AiOverviewCard
                overview={overview}
                loading={overviewLoading}
                error={overviewError}
                model={model}
                onRetry={() => {
                  if (activeQuery) void loadOverview(activeQuery, model);
                }}
                onSelectEntity={(iri) => void loadEntity(iri)}
              />
            )}

            {searchError && (
              <div className="mb-4 rounded-xl border border-rose-200 bg-rose-50 p-4 text-sm text-rose-800">
                {searchError}
              </div>
            )}

            {searchLoading ? (
              <div className="space-y-3">
                {[1, 2, 3, 4].map((i) => (
                  <div key={i} className="rounded-xl border border-slate-200 bg-white p-4 space-y-2">
                    <Skeleton className="h-3 w-1/2" />
                    <Skeleton className="h-5 w-1/3" />
                    <Skeleton className="h-3.5 w-full" />
                  </div>
                ))}
              </div>
            ) : (
              <ResultList
                activeTab={activeTab}
                results={searchData?.results ?? []}
                total={searchData?.total ?? 0}
                facets={searchData?.facets ?? {}}
                selectedKind={selectedKind}
                onKindChange={(k) => void handleKindChange(k)}
                selectedIri={selectedIri}
                onSelectEntity={(iri) => void loadEntity(iri)}
                wikidata={searchData?.wikidata ?? []}
                triples={triples}
                exactIriMatch={searchData?.exact_iri_match ?? null}
              />
            )}
          </div>

          {/* Right-hand Google/Wikidata + 3D Graph Knowledge Panel */}
          <div className="min-w-0">
            <KnowledgePanel
              entity={entityDetail}
              loading={entityLoading}
              error={entityError}
              hasResults={(searchData?.total ?? 0) > 0}
              onSelectEntity={(iri) => void loadEntity(iri)}
            />
          </div>
        </div>
      </main>
    </div>
  );
}

export default App;
