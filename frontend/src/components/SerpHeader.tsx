import { motion } from "framer-motion";
import { Hash, ListTree, Search, Sparkles } from "lucide-react";
import { AnimatedSearchBar } from "@/components/aceternity/animated-search-bar";
import { ThemeToggle } from "@/components/ThemeToggle";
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
  ollamaHealth: OllamaHealth | null;
  loading?: boolean;
  counts: {
    entities: number;
    triples: number;
  };
}

const TABS: Array<{ id: ActiveTab; label: string; icon: React.ComponentType<{ className?: string }> }> = [
  { id: "all", label: "All", icon: Search },
  { id: "ai", label: "AI Mode", icon: Sparkles },
  { id: "entities", label: "Entities", icon: Hash },
  { id: "triples", label: "Triples", icon: ListTree },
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
  ollamaHealth,
  loading = false,
  counts,
}: SerpHeaderProps) {
  const connected = ollamaHealth?.connected ?? false;

  return (
    <header className="sticky top-0 z-30 border-b border-[var(--border-subtle)] bg-[var(--bg)]">
      {loading && (
        <div className="h-[2px] w-full overflow-hidden bg-[var(--accent-soft)]">
          <div className="et-progress-bar h-full w-1/3 bg-[var(--accent)]" />
        </div>
      )}

      <div className="mx-auto flex max-w-[1280px] items-center gap-3 sm:gap-5 px-4 sm:px-6 pt-3.5 pb-2.5">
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

        <div className="flex-1 min-w-0 max-w-[652px]">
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

        <div className="ml-auto flex items-center">
          <ThemeToggle />
        </div>
      </div>

      <nav
        aria-label="Search categories"
        className="mx-auto flex max-w-[1280px] items-center gap-1 px-4 sm:px-6 sm:pl-[170px] overflow-x-auto"
      >
        {TABS.map((tab) => {
          const Icon = tab.icon;
          const active = activeTab === tab.id;
          const badgeCount =
            tab.id === "entities"
              ? counts.entities
              : tab.id === "triples"
                ? counts.triples
                : null;
          return (
            <button
              key={tab.id}
              type="button"
              onClick={() => onTabChange(tab.id)}
              className={cn(
                "relative flex items-center gap-1.5 px-3 py-2.5 text-[13px] font-medium transition-colors cursor-pointer whitespace-nowrap",
                active ? "text-[var(--accent)]" : "text-[var(--text-muted)] hover:text-[var(--text)]",
              )}
            >
              <Icon className="h-3.5 w-3.5" />
              <span>{tab.label}</span>
              {badgeCount !== null && badgeCount > 0 && (
                <span className="text-[12px] font-normal text-[var(--text-faint)]">{badgeCount}</span>
              )}
              {active && (
                <motion.span
                  layoutId="et-active-tab"
                  transition={{ type: "spring", stiffness: 500, damping: 38 }}
                  className="absolute bottom-0 left-2 right-2 h-[2.5px] rounded-t-sm bg-[var(--accent)]"
                />
              )}
            </button>
          );
        })}
      </nav>
    </header>
  );
}
