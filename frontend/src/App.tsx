import { useCallback, useEffect, useRef, useState } from "react";
import {
  fetchEntity,
  fetchOllamaHealth,
  fetchStats,
  fetchTriples,
  generateAiOverview,
  searchAll,
  sendAiFollowUp,
} from "@/api";
import { AiModePage } from "@/components/AiModePage";
import { AiOverviewCard } from "@/components/AiOverviewCard";
import { EntityPage } from "@/components/EntityPage";
import { HomeView } from "@/components/HomeView";
import { KnowledgePanel } from "@/components/KnowledgePanel";
import { ResultList } from "@/components/ResultList";
import { SerpHeader } from "@/components/SerpHeader";
import { Skeleton } from "@/components/ui/skeleton";
import type {
  ActiveTab,
  AiChatTurn,
  AiOverviewResponse,
  EntityDetail,
  OllamaHealth,
  SearchResponse,
  StatsResponse,
  TripleRow,
} from "@/types";

type AppRoute = "home" | "serp" | "entity" | "ai";

let turnSeq = 0;
const nextTurnId = () => `t-${++turnSeq}`;

export function App() {
  const [route, setRoute] = useState<AppRoute>("home");
  const [queryInput, setQueryInput] = useState("");
  const [activeQuery, setActiveQuery] = useState("");
  const [activeTab, setActiveTab] = useState<ActiveTab>("all");
  const [selectedKind, setSelectedKind] = useState("All");
  const [selectedKg, setSelectedKg] = useState("All");

  const [stats, setStats] = useState<StatsResponse | null>(null);
  const [ollamaHealth, setOllamaHealth] = useState<OllamaHealth | null>(null);
  const [model, setModel] = useState("qwen4:latest");

  const [searchData, setSearchData] = useState<SearchResponse | null>(null);
  const [unfilteredTotal, setUnfilteredTotal] = useState(0);
  const [searchLoading, setSearchLoading] = useState(false);
  const [searchError, setSearchError] = useState<string | null>(null);

  const [triples, setTriples] = useState<TripleRow[]>([]);
  const [selectedIri, setSelectedIri] = useState<string | null>(null);
  const [entityDetail, setEntityDetail] = useState<EntityDetail | null>(null);
  const [entityLoading, setEntityLoading] = useState(false);
  const [entityError, setEntityError] = useState<string | null>(null);

  // Dedicated /entity page state
  const [pageEntityIri, setPageEntityIri] = useState<string | null>(null);

  // AI Overview state (SERP)
  const [overview, setOverview] = useState<AiOverviewResponse | null>(null);
  const [overviewLoading, setOverviewLoading] = useState(false);
  const [overviewError, setOverviewError] = useState<string | null>(null);

  // Dedicated /ai Follow-Up Mode state
  const [aiTurns, setAiTurns] = useState<AiChatTurn[]>([]);
  const [aiEntityIri, setAiEntityIri] = useState<string | null>(null);
  const [aiBusy, setAiBusy] = useState(false);

  const entityAbortRef = useRef<AbortController | null>(null);
  const overviewAbortRef = useRef<AbortController | null>(null);
  const aiAbortRef = useRef<AbortController | null>(null);
  const aiTurnsRef = useRef<AiChatTurn[]>([]);
  aiTurnsRef.current = aiTurns;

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

  const pushPath = useCallback((path: string, replace = false) => {
    if (window.location.pathname + window.location.search === path) return;
    if (replace) {
      window.history.replaceState(null, "", path);
    } else {
      window.history.pushState(null, "", path);
    }
  }, []);

  const loadPreviewEntity = useCallback(async (iri: string) => {
    entityAbortRef.current?.abort();
    const ac = new AbortController();
    entityAbortRef.current = ac;
    setSelectedIri(iri);
    setEntityLoading(true);
    setEntityError(null);
    try {
      const detail = await fetchEntity(iri, ac.signal, 120);
      setEntityDetail(detail);
    } catch (err) {
      if ((err as Error).name !== "AbortError") {
        setEntityError((err as Error).message || "Failed to load entity.");
        setEntityDetail(null);
      }
    } finally {
      if (!ac.signal.aborted) setEntityLoading(false);
    }
  }, []);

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
          setOverviewError((err as Error).message || "Overview unavailable.");
        }
      } finally {
        if (!ac.signal.aborted) setOverviewLoading(false);
      }
    },
    [model],
  );

  const sendFollowUpTurn = useCallback(
    async (
      question: string,
      opts?: { baseTurns?: AiChatTurn[]; entityIri?: string | null; chosenModel?: string },
    ) => {
      const trimmed = question.trim();
      if (!trimmed) return;

      aiAbortRef.current?.abort();
      const ac = new AbortController();
      aiAbortRef.current = ac;

      const base = opts?.baseTurns ?? aiTurnsRef.current;
      const userTurn: AiChatTurn = { id: nextTurnId(), role: "user", content: trimmed };
      const pendingId = nextTurnId();
      const pendingTurn: AiChatTurn = { id: pendingId, role: "assistant", content: "", loading: true };

      const historyPayload = [...base, userTurn]
        .filter((t) => !t.loading && !t.error && t.content.trim())
        .map((t) => ({ role: t.role, content: t.content }));

      setAiTurns([...base, userTurn, pendingTurn]);
      setAiBusy(true);

      try {
        const res = await sendAiFollowUp(
          historyPayload,
          opts?.entityIri !== undefined ? opts.entityIri : aiEntityIri,
          opts?.chosenModel ?? model,
          ac.signal,
        );
        setAiTurns((prev) =>
          prev.map((t) =>
            t.id === pendingId
              ? {
                  ...t,
                  loading: false,
                  content: res.answer,
                  citations: res.citations,
                  follow_ups: res.follow_ups,
                  model: res.model,
                  duration_ms: res.total_duration_ms,
                }
              : t,
          ),
        );
      } catch (err) {
        if ((err as Error).name !== "AbortError") {
          setAiTurns((prev) =>
            prev.map((t) =>
              t.id === pendingId
                ? {
                    ...t,
                    loading: false,
                    error: (err as Error).message || "AI follow-up failed.",
                  }
                : t,
            ),
          );
        }
      } finally {
        if (!ac.signal.aborted) setAiBusy(false);
      }
    },
    [aiEntityIri, model],
  );

  // Navigate to dedicated /entity page
  const openEntityPage = useCallback(
    (iri: string, opts?: { fromHistory?: boolean }) => {
      overviewAbortRef.current?.abort();
      entityAbortRef.current?.abort();
      setPageEntityIri(iri);
      setRoute("entity");
      if (!opts?.fromHistory) {
        const params = new URLSearchParams({ iri });
        pushPath(`/entity?${params.toString()}`);
      }
      window.scrollTo({ top: 0 });
    },
    [pushPath],
  );

  // Navigate to dedicated /ai Follow-Up Mode page
  const openAiModePage = useCallback(
    (opts?: {
      seedQuery?: string | null;
      seedOverview?: AiOverviewResponse | null;
      followUp?: string | null;
      entityIri?: string | null;
      fromHistory?: boolean;
    }) => {
      overviewAbortRef.current?.abort();
      entityAbortRef.current?.abort();

      const nextEntityIri = opts?.entityIri ?? null;
      setAiEntityIri(nextEntityIri);
      setRoute("ai");
      document.title = "AI Mode — Entity-Torch";

      let seedTurns: AiChatTurn[] = [];
      if (opts?.seedQuery && opts?.seedOverview && opts.seedOverview.text) {
        seedTurns = [
          { id: nextTurnId(), role: "user", content: opts.seedQuery },
          {
            id: nextTurnId(),
            role: "assistant",
            content: opts.seedOverview.text,
            citations: opts.seedOverview.citations,
            follow_ups: opts.seedOverview.follow_ups,
            model: opts.seedOverview.model,
            duration_ms: opts.seedOverview.total_duration_ms,
          },
        ];
      }

      const urlQuery = opts?.followUp || opts?.seedQuery || activeQuery || "";
      if (!opts?.fromHistory) {
        const params = new URLSearchParams();
        if (urlQuery) params.set("q", urlQuery);
        if (nextEntityIri) params.set("iri", nextEntityIri);
        pushPath(params.toString() ? `/ai?${params.toString()}` : "/ai");
      }

      if (opts?.followUp) {
        setQueryInput(opts.followUp);
        void sendFollowUpTurn(opts.followUp, { baseTurns: seedTurns, entityIri: nextEntityIri });
      } else if (seedTurns.length > 0) {
        setAiTurns(seedTurns);
        setAiBusy(false);
      } else if (opts?.seedQuery) {
        void sendFollowUpTurn(opts.seedQuery, { baseTurns: [], entityIri: nextEntityIri });
      } else {
        setAiTurns([]);
        setAiBusy(false);
      }

      window.scrollTo({ top: 0 });
    },
    [activeQuery, pushPath, sendFollowUpTurn],
  );

  const executeSearch = useCallback(
    async (
      q: string,
      kind = "All",
      opts?: { fromHistory?: boolean; tab?: ActiveTab; iri?: string | null; kg?: string },
    ) => {
      const trimmed = q.trim();
      if (!trimmed) return;

      const nextTab: ActiveTab = opts?.tab && opts.tab !== "ai" ? opts.tab : "all";
      const nextKg = opts?.kg ?? "All";
      setRoute("serp");
      setActiveTab(nextTab);
      setQueryInput(trimmed);
      setActiveQuery(trimmed);
      setSelectedKind(kind);
      setSelectedKg(nextKg);
      setSearchLoading(true);
      setSearchError(null);
      setOverview(null);
      setOverviewError(null);
      document.title = trimmed === "*" ? "Datasets — Entity-Torch" : `${trimmed} — Entity-Torch`;

      if (!opts?.fromHistory) {
        const params = new URLSearchParams({ q: trimmed });
        if (nextTab !== "all") params.set("tab", nextTab);
        if (kind !== "All") params.set("kind", kind);
        if (nextKg !== "All") params.set("kg", nextKg);
        pushPath(`/?${params.toString()}`);
      }

      try {
        const [sRes, tRes] = await Promise.all([
          searchAll(trimmed, kind === "All" ? null : kind, 25, 0, nextKg === "All" ? null : nextKg),
          fetchTriples(trimmed, 60).catch(() => ({ query: trimmed, total: 0, triples: [] })),
        ]);
        setSearchData(sRes);
        if (kind === "All" || trimmed === "*") setUnfilteredTotal(sRes.total);
        setTriples(tRes.triples);

        const topIri = opts?.iri ?? sRes.exact_iri_match ?? sRes.results[0]?.iri ?? null;
        if (topIri) {
          void loadPreviewEntity(topIri);
        } else {
          setSelectedIri(null);
          setEntityDetail(null);
        }

        if (sRes.total === 0) {
          overviewAbortRef.current?.abort();
          setOverviewLoading(false);
          setOverview({
            query: trimmed,
            model,
            text: `No matching BIKE-CSECU Knowledge Graph entities were found for "${trimmed}".`,
            citations: [],
            follow_ups: [],
            total_duration_ms: null,
          });
        } else if (trimmed !== "*") {
          void loadOverview(trimmed, model);
        }
      } catch (err) {
        setSearchError((err as Error).message || "Search failed.");
      } finally {
        setSearchLoading(false);
      }
    },
    [loadOverview, loadPreviewEntity, model, pushPath],
  );

  // Sync URL on initial load & browser Back/Forward
  useEffect(() => {
    const applyFromUrl = () => {
      const path = window.location.pathname;
      const params = new URLSearchParams(window.location.search);

      if (path === "/entity") {
        const iri = params.get("iri");
        if (iri) {
          setPageEntityIri(iri);
          setRoute("entity");
          return;
        }
      }

      if (path === "/ai") {
        const q = params.get("q");
        const iri = params.get("iri");
        setRoute("ai");
        setAiEntityIri(iri);
        if (q && q.trim()) {
          setQueryInput(q);
          // Reuse existing thread if it already starts with this query
          if (aiTurnsRef.current.length === 0) {
            void sendFollowUpTurn(q, { baseTurns: [], entityIri: iri });
          }
        }
        return;
      }

      const q = params.get("q");
      if (q && q.trim()) {
        const rawTab = params.get("tab") as ActiveTab | null;
        const tab: ActiveTab =
          rawTab && ["all", "entities", "triples"].includes(rawTab) ? rawTab : "all";
        const kind = params.get("kind") || "All";
        const kg = params.get("kg") || "All";
        const iri = params.get("iri");
        void executeSearch(q, kind, { fromHistory: true, tab, iri, kg });
        return;
      }

      overviewAbortRef.current?.abort();
      entityAbortRef.current?.abort();
      aiAbortRef.current?.abort();
      setRoute("home");
      setActiveTab("all");
      setQueryInput("");
      setActiveQuery("");
      setSearchData(null);
      setUnfilteredTotal(0);
      setSelectedIri(null);
      setEntityDetail(null);
      setOverview(null);
      setPageEntityIri(null);
      document.title = "Entity-Torch";
    };

    if (window.location.pathname !== "/" || window.location.search) {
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
        const sRes = await searchAll(
          activeQuery,
          kind === "All" ? null : kind,
          25,
          0,
          selectedKg === "All" ? null : selectedKg,
        );
        setSearchData(sRes);
        const params = new URLSearchParams({ q: activeQuery });
        if (activeTab !== "all") params.set("tab", activeTab);
        if (kind !== "All") params.set("kind", kind);
        if (selectedKg !== "All") params.set("kg", selectedKg);
        pushPath(`/?${params.toString()}`, true);
      } catch (err) {
        setSearchError((err as Error).message || "Filter failed.");
      } finally {
        setSearchLoading(false);
      }
    },
    [activeQuery, activeTab, pushPath, selectedKg],
  );

  const handleKgChange = useCallback(
    async (kg: string) => {
      if (!activeQuery) return;
      setSelectedKg(kg);
      setSearchLoading(true);
      try {
        const sRes = await searchAll(
          activeQuery,
          selectedKind === "All" ? null : selectedKind,
          25,
          0,
          kg === "All" ? null : kg,
        );
        setSearchData(sRes);
        const params = new URLSearchParams({ q: activeQuery });
        if (activeTab !== "all") params.set("tab", activeTab);
        if (selectedKind !== "All") params.set("kind", selectedKind);
        if (kg !== "All") params.set("kg", kg);
        pushPath(`/?${params.toString()}`, true);
      } catch (err) {
        setSearchError((err as Error).message || "Filter failed.");
      } finally {
        setSearchLoading(false);
      }
    },
    [activeQuery, activeTab, pushPath, selectedKind],
  );

  const handleGoHome = useCallback(() => {
    overviewAbortRef.current?.abort();
    entityAbortRef.current?.abort();
    aiAbortRef.current?.abort();
    setRoute("home");
    setActiveTab("all");
    setQueryInput("");
    setActiveQuery("");
    setSelectedKind("All");
    setSelectedKg("All");
    setSearchData(null);
    setUnfilteredTotal(0);
    setSelectedIri(null);
    setEntityDetail(null);
    setOverview(null);
    setOverviewError(null);
    setPageEntityIri(null);
    setAiTurns([]);
    setAiEntityIri(null);
    document.title = "Entity-Torch";
    pushPath("/");
  }, [pushPath]);

  const handleBack = useCallback(() => {
    if (window.history.length > 1) {
      window.history.back();
    } else if (activeQuery) {
      const params = new URLSearchParams({ q: activeQuery });
      pushPath(`/?${params.toString()}`);
      setRoute("serp");
    } else {
      handleGoHome();
    }
  }, [activeQuery, handleGoHome, pushPath]);

  const handleBrowseDatasets = useCallback(() => {
    void executeSearch("*", "Dataset", { tab: "entities" });
  }, [executeSearch]);

  if (route === "entity" && pageEntityIri) {
    return (
      <EntityPage
        iri={pageEntityIri}
        searchQuery={queryInput}
        onSearchQueryChange={setQueryInput}
        onSearch={(q) => void executeSearch(q, "All")}
        onGoHome={handleGoHome}
        onBack={handleBack}
        onOpenEntity={(iri) => openEntityPage(iri)}
        onAskAi={(question, iri) =>
          openAiModePage({ seedQuery: question, entityIri: iri })
        }
        model={model}
        ollamaHealth={ollamaHealth}
      />
    );
  }

  if (route === "ai") {
    return (
      <AiModePage
        turns={aiTurns}
        searchQuery={queryInput}
        onSearchQueryChange={setQueryInput}
        onSearch={(q) => void executeSearch(q, "All")}
        onGoHome={handleGoHome}
        onBack={() => {
          if (activeQuery) {
            const params = new URLSearchParams({ q: activeQuery });
            pushPath(`/?${params.toString()}`);
            setRoute("serp");
          } else {
            handleBack();
          }
        }}
        onOpenEntity={(iri) => openEntityPage(iri)}
        onAskFollowUp={(q) => void sendFollowUpTurn(q)}
        onNewThread={() => {
          aiAbortRef.current?.abort();
          setAiTurns([]);
          setAiEntityIri(null);
          setAiBusy(false);
          pushPath("/ai", true);
        }}
        busy={aiBusy}
        model={model}
        ollamaHealth={ollamaHealth}
      />
    );
  }

  if (route === "home") {
    return (
      <HomeView
        query={queryInput}
        onQueryChange={setQueryInput}
        onSearch={(q) => void executeSearch(q, "All")}
        onBrowseDatasets={handleBrowseDatasets}
        onSelectEntity={(iri) => openEntityPage(iri)}
        stats={stats}
        ollamaHealth={ollamaHealth}
        model={model}
      />
    );
  }

  return (
    <div className="min-h-screen bg-[var(--bg)] text-[var(--text)]">
      <SerpHeader
        query={queryInput}
        onQueryChange={setQueryInput}
        onSearch={(q) => void executeSearch(q, "All")}
        onSelectEntity={(iri) => openEntityPage(iri)}
        onGoHome={handleGoHome}
        activeTab={activeTab}
        onTabChange={(tab) => {
          if (tab === "ai") {
            openAiModePage({
              seedQuery: activeQuery && activeQuery !== "*" ? activeQuery : null,
              seedOverview: overview,
            });
            return;
          }
          setActiveTab(tab);
          if (activeQuery) {
            const params = new URLSearchParams({ q: activeQuery });
            if (tab !== "all") params.set("tab", tab);
            if (selectedKind !== "All") params.set("kind", selectedKind);
            if (selectedKg !== "All") params.set("kg", selectedKg);
            pushPath(`/?${params.toString()}`, true);
          }
        }}
        model={model}
        ollamaHealth={ollamaHealth}
        loading={searchLoading}
        counts={{
          entities: unfilteredTotal,
          triples: triples.length,
        }}
      />

      <main className="mx-auto max-w-[1280px] px-4 sm:px-6 py-6">
        <div className="grid grid-cols-1 md:grid-cols-[minmax(0,1fr)_350px] lg:grid-cols-[minmax(0,1fr)_380px] gap-8 items-start">
          {/* Primary results column */}
          <div className="min-w-0">
            {activeTab === "all" && activeQuery !== "*" && (
              <AiOverviewCard
                overview={overview}
                loading={overviewLoading}
                error={overviewError}
                model={model}
                onRetry={() => {
                  if (activeQuery) void loadOverview(activeQuery, model);
                }}
                onSelectEntity={(iri) => openEntityPage(iri)}
                onFollowUp={(question) =>
                  openAiModePage({
                    seedQuery: activeQuery,
                    seedOverview: overview,
                    followUp: question,
                  })
                }
                onOpenAiMode={() =>
                  openAiModePage({
                    seedQuery: activeQuery,
                    seedOverview: overview,
                  })
                }
              />
            )}

            {searchError && (
              <div className="mb-4 rounded-xl border border-[var(--danger-border)] bg-[var(--danger-bg)] p-4 text-sm text-[var(--danger-text)]">
                {searchError}
              </div>
            )}

            {searchLoading ? (
              <div className="space-y-3">
                {[1, 2, 3, 4].map((i) => (
                  <div key={i} className="space-y-2 py-2">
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
                kgFacets={searchData?.kg_facets ?? []}
                selectedKg={selectedKg}
                onKgChange={(k) => void handleKgChange(k)}
                federation={searchData?.federation ?? null}
                selectedIri={selectedIri}
                onSelectEntity={(iri) => openEntityPage(iri)}
                triples={triples}
                exactIriMatch={searchData?.exact_iri_match ?? null}
              />
            )}
          </div>

          {/* Right-hand Knowledge Panel preview (with Open ↗ to dedicated /entity page) */}
          <div className="min-w-0 self-stretch">
            <KnowledgePanel
              entity={entityDetail}
              loading={entityLoading}
              error={entityError}
              hasResults={(searchData?.total ?? 0) > 0}
              onSelectEntity={(iri) => openEntityPage(iri)}
            />
          </div>
        </div>
      </main>
    </div>
  );
}

export default App;
