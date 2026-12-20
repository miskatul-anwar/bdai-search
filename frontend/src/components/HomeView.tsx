import { useEffect, useRef } from "react";
import gsap from "gsap";
import { Database, Flame, Server } from "lucide-react";
import { AnimatedSearchBar } from "@/components/aceternity/animated-search-bar";
import { ConstellationBg } from "@/components/three/ConstellationBg";
import { Badge } from "@/components/ui/badge";
import type { OllamaHealth, StatsResponse } from "@/types";

const EXAMPLE_QUERIES = [
  { label: "ADM1", query: "ADM1" },
  { label: "Sex#2", query: "Sex#2" },
  { label: "Chittagong", query: "Chittagong" },
  { label: "ElectricityConnection", query: "ElectricityConnection" },
  {
    label: ".../geography/tbox#ADM1",
    query: "https://bike-csecu.com/knowledgegraph/dimensions/geography/tbox#ADM1",
    mono: true,
  },
];

interface HomeViewProps {
  query: string;
  onQueryChange: (q: string) => void;
  onSearch: (q: string) => void;
  onSelectEntity: (iri: string) => void;
  stats: StatsResponse | null;
  ollamaHealth: OllamaHealth | null;
  model: string;
}

export function HomeView({
  query,
  onQueryChange,
  onSearch,
  onSelectEntity,
  stats,
  ollamaHealth,
  model,
}: HomeViewProps) {
  const heroRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const ctx = gsap.context(() => {
      gsap.fromTo(
        ".et-hero-item",
        { y: 18, opacity: 0 },
        { y: 0, opacity: 1, duration: 0.65, stagger: 0.08, ease: "power3.out" },
      );
    }, heroRef);
    return () => ctx.revert();
  }, []);

  const kg = stats?.kg;
  const connected = ollamaHealth?.connected ?? stats?.ollama.connected ?? false;

  return (
    <div className="relative min-h-screen w-full overflow-hidden bg-white et-subtle-grid flex flex-col">
      <ConstellationBg />

      {/* Top minimal status bar */}
      <header className="relative z-10 flex items-center justify-between px-6 py-4">
        <div className="flex items-center gap-2 text-xs font-medium text-slate-500">
          <span className="h-1.5 w-1.5 rounded-full bg-amber-500" />
          BIKE-CSECU Knowledge Graph Index
        </div>
        <div className="flex items-center gap-2">
          {kg?.indexed && (
            <Badge variant="outline" className="bg-white/85 backdrop-blur-xs">
              <Database className="h-3 w-3 text-slate-500" />
              {kg.total_entities?.toLocaleString()} entities · {kg.total_triples?.toLocaleString()} triples
            </Badge>
          )}
          <Badge
            variant={connected ? "success" : "danger"}
            className="bg-white/90 backdrop-blur-xs"
            title={ollamaHealth?.last_error ?? `SSH tunnel -> ${model}`}
          >
            <Server className="h-3 w-3" />
            {connected ? `${model} online` : "Ollama tunnel offline"}
          </Badge>
        </div>
      </header>

      {/* Centered Google-style hero */}
      <main
        ref={heroRef}
        className="relative z-10 mx-auto flex w-full max-w-2xl flex-1 flex-col items-center justify-center px-5 pb-16 sm:pb-24"
      >
        <div className="et-hero-item mb-7 flex flex-col items-center text-center">
          <div className="mb-3 flex h-11 w-11 items-center justify-center rounded-2xl border border-amber-200/80 bg-amber-50 text-amber-600 shadow-[0_2px_10px_rgba(217,119,6,0.12)]">
            <Flame className="h-6 w-6" />
          </div>
          <h1 className="text-[44px] sm:text-[52px] font-semibold tracking-[-0.035em] text-slate-900 leading-none">
            Entity<span className="text-amber-600">-</span>Torch
          </h1>
          <p className="mt-3 max-w-md text-sm text-slate-500">
            Semantic IRI matching, Wikidata enrichment, and grounded AI overviews powered by{" "}
            <span className="font-mono text-xs font-medium text-slate-700">{model}</span>.
          </p>
        </div>

        <div className="et-hero-item relative z-30 w-full">
          <AnimatedSearchBar
            value={query}
            onChange={onQueryChange}
            onSubmit={onSearch}
            onSelectEntity={onSelectEntity}
            model={model}
            aiEnabled={connected}
            size="hero"
            autoFocus
          />
        </div>

        <div className="et-hero-item relative z-10 mt-6 flex flex-wrap items-center justify-center gap-2">
          <span className="text-[11px] font-medium uppercase tracking-wider text-slate-400 mr-1">Try:</span>
          {EXAMPLE_QUERIES.map((ex) => (
            <button
              key={ex.query}
              type="button"
              onClick={() => {
                onQueryChange(ex.query);
                onSearch(ex.query);
              }}
              className={`rounded-full border border-slate-200 bg-white/90 px-3 py-1 text-xs text-slate-700 shadow-[0_1px_2px_rgba(15,23,42,0.03)] backdrop-blur-xs transition-all hover:border-amber-300 hover:bg-amber-50/70 hover:text-amber-900 cursor-pointer ${
                ex.mono ? "font-mono text-[11px]" : ""
              }`}
            >
              {ex.label}
            </button>
          ))}
        </div>
      </main>

      <footer className="relative z-10 flex items-center justify-between border-t border-slate-200/70 bg-white/75 px-6 py-3 text-[11px] text-slate-500 backdrop-blur-xs">
        <span>Source: bike-csecu.com/knowledgegraph/</span>
        <span>Zero-trace SSH Ollama Gateway · Read-only model access</span>
      </footer>
    </div>
  );
}
