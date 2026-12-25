import { useEffect, useRef } from "react";
import gsap from "gsap";
import { AnimatedSearchBar } from "@/components/aceternity/animated-search-bar";
import { ThemeToggle } from "@/components/ThemeToggle";
import type { OllamaHealth, StatsResponse } from "@/types";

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
        { y: 6, opacity: 0 },
        { y: 0, opacity: 1, duration: 0.3, stagger: 0.04, ease: "power2.out" },
      );
    }, heroRef);
    return () => ctx.revert();
  }, []);

  const connected = ollamaHealth?.connected ?? stats?.ollama.connected ?? false;

  return (
    <div className="min-h-screen w-full bg-[var(--bg)] text-[var(--text)] flex flex-col">
      <header className="flex items-center justify-end px-6 py-4">
        <ThemeToggle />
      </header>

      <main
        ref={heroRef}
        className="mx-auto flex w-full max-w-[600px] flex-1 flex-col items-center justify-center px-5 pb-24"
      >
        <div className="et-hero-item mb-8 flex items-center gap-3.5">
          <img
            src="/logo.png"
            alt="BDAI Search"
            className="h-9 w-auto object-contain select-none"
          />
          <h1 className="text-[36px] sm:text-[42px] font-semibold tracking-[-0.035em] text-[var(--text)] leading-none">
            BDAI Search
          </h1>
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
      </main>

      <footer className="flex items-center justify-center py-4">
        <a
          href="https://bdai.bike-csecu.com/"
          target="_blank"
          rel="noreferrer"
          className="text-[12px] text-[var(--text-faint)] transition-colors hover:text-[var(--text-muted)]"
        >
          bdai.bike-csecu.com
        </a>
      </footer>
    </div>
  );
}
