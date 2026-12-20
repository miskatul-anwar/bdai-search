import { motion } from "framer-motion";
import { Flame, Globe, Hash, Layers, ListTree, Server } from "lucide-react";
import { AnimatedSearchBar } from "@/components/aceternity/animated-search-bar";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { cn } from "@/lib/utils";
import type { ActiveTab, OllamaHealth } from "@/types";

interface SerpHeaderProps {
  query: string;
  onQueryChange: (q: string) => void;
  onSearch: (q: string) => void;
  onSelectEntity: (iri: string) => void;
  onGoHome: () => void;
  activeTab: ActiveTab;
  onTabChange: (tab: ActiveTab) => void;
  model: string;
  onModelChange: (model: string) => void;
  ollamaHealth: OllamaHealth | null;
  counts: {
    entities: number;
    triples: number;
    wikidata: number;
  };
}

const TABS: Array<{ id: ActiveTab; label: string; icon: React.ComponentType<{ className?: string }> }> = [
  { id: "all", label: "All", icon: Layers },
  { id: "entities", label: "Entities (IRI)", icon: Hash },
  { id: "triples", label: "Triples", icon: ListTree },
  { id: "wikidata", label: "Wikidata", icon: Globe },
];

export function SerpHeader({
  query,
  onQueryChange,
  onSearch,
  onSelectEntity,
  onGoHome,
  activeTab,
  onTabChange,
  model,
  onModelChange,
  ollamaHealth,
  counts,
}: SerpHeaderProps) {
  const connected = ollamaHealth?.connected ?? false;
  const filteredModels = (ollamaHealth?.models ?? []).filter((m) => !m.toLowerCase().includes("embed"));
  const availableModels = filteredModels.length > 0 ? filteredModels : [model];

  return (
    <header className="sticky top-0 z-30 border-b border-slate-200 bg-white/95 backdrop-blur-md">
      <div className="mx-auto flex max-w-[1400px] items-center gap-3 sm:gap-4 px-4 sm:px-5 pt-3 pb-2.5">
        {/* Wordmark */}
        <button
          type="button"
          onClick={onGoHome}
          aria-label="Entity-Torch Home"
          className="flex shrink-0 items-center gap-2 rounded-lg pr-1 transition-opacity hover:opacity-80 cursor-pointer"
        >
          <div className="flex h-8 w-8 items-center justify-center rounded-lg border border-amber-200 bg-amber-50 text-amber-600">
            <Flame className="h-4 w-4" />
          </div>
          <span className="hidden sm:inline text-base font-semibold tracking-tight text-slate-900">
            Entity<span className="text-amber-600">-</span>Torch
          </span>
        </button>

        {/* Search bar */}
        <div className="flex-1 min-w-0 max-w-2xl">
          <AnimatedSearchBar
            value={query}
            onChange={onQueryChange}
            onSubmit={onSearch}
            onSelectEntity={onSelectEntity}
            model={model}
            aiEnabled={connected}
            size="compact"
          />
        </div>

        {/* Ollama Model Selector */}
        <div className="ml-auto flex shrink-0 items-center gap-2">
          <span
            className={cn(
              "hidden lg:inline-flex items-center gap-1.5 rounded-full border px-2 py-0.5 text-[11px] font-medium",
              connected
                ? "border-emerald-200 bg-emerald-50 text-emerald-700"
                : "border-rose-200 bg-rose-50 text-rose-700",
            )}
          >
            <Server className="h-3 w-3" />
            {connected ? "SSH Tunnel" : "Offline"}
          </span>

          <Select value={model} onValueChange={onModelChange}>
            <SelectTrigger className="w-[116px] sm:w-[155px]" aria-label="Select Ollama model">
              <SelectValue placeholder="Model" />
            </SelectTrigger>
            <SelectContent align="end">
              {availableModels.map((m) => (
                <SelectItem key={m} value={m}>
                  {m}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        </div>
      </div>

      {/* Animated Tabs */}
      <div className="mx-auto flex max-w-[1400px] items-center gap-1 px-5 sm:pl-[148px]">
        {TABS.map((tab) => {
          const Icon = tab.icon;
          const active = activeTab === tab.id;
          const badgeCount =
            tab.id === "entities"
              ? counts.entities
              : tab.id === "triples"
                ? counts.triples
                : tab.id === "wikidata"
                  ? counts.wikidata
                  : null;
          return (
            <button
              key={tab.id}
              type="button"
              onClick={() => onTabChange(tab.id)}
              className={cn(
                "relative flex items-center gap-1.5 px-3 py-2 text-xs font-medium transition-colors cursor-pointer",
                active ? "text-amber-700" : "text-slate-500 hover:text-slate-900",
              )}
            >
              <Icon className="h-3.5 w-3.5" />
              <span>{tab.label}</span>
              {badgeCount !== null && badgeCount > 0 && (
                <span className="ml-0.5 rounded-full bg-slate-100 px-1.5 py-0 text-[10px] text-slate-600">
                  {badgeCount}
                </span>
              )}
              {active && (
                <motion.span
                  layoutId="et-active-tab"
                  transition={{ type: "spring", stiffness: 460, damping: 36 }}
                  className="absolute bottom-0 left-2 right-2 h-[2px] rounded-full bg-amber-600"
                />
              )}
            </button>
          );
        })}
      </div>
    </header>
  );
}
