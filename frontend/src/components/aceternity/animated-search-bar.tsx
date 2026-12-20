import React, { useEffect, useId, useMemo, useRef, useState } from "react";
import { AnimatePresence, motion } from "framer-motion";
import { ArrowUpRight, Search, Sparkles, X } from "lucide-react";
import { fetchSuggest } from "@/api";
import { cn, formatIriShort, kindStyle } from "@/lib/utils";
import type { SuggestEntity } from "@/types";

const CYCLING_PLACEHOLDERS = [
  "Search entities, classes, or properties (e.g. ADM1, Sex)...",
  "Paste a canonical IRI (e.g. .../geography/tbox#ADM1)...",
  "Explore Bangladesh divisions (e.g. Chittagong, Dhaka)...",
  "Query socioeconomic datasets (e.g. ElectricityConnection)...",
];

interface AnimatedSearchBarProps {
  value: string;
  onChange: (value: string) => void;
  onSubmit: (value: string) => void;
  onSelectEntity: (iri: string) => void;
  model: string;
  aiEnabled?: boolean;
  size?: "hero" | "compact";
  autoFocus?: boolean;
  className?: string;
}

type DropdownItem =
  | { type: "entity"; entity: SuggestEntity }
  | { type: "ai"; text: string };

export function AnimatedSearchBar({
  value,
  onChange,
  onSubmit,
  onSelectEntity,
  model,
  aiEnabled = true,
  size = "hero",
  autoFocus = false,
  className,
}: AnimatedSearchBarProps) {
  const containerRef = useRef<HTMLDivElement>(null);
  const inputRef = useRef<HTMLInputElement>(null);
  const listboxId = useId();
  const suppressSuggestRef = useRef<string | null>(null);
  const pendingRef = useRef<{
    iriTimer: number | null;
    aiTimer: number | null;
    iriAbort: AbortController | null;
    aiAbort: AbortController | null;
  }>({ iriTimer: null, aiTimer: null, iriAbort: null, aiAbort: null });
  const [focused, setFocused] = useState(false);
  const [open, setOpen] = useState(false);
  const [placeholderIdx, setPlaceholderIdx] = useState(0);
  const [entities, setEntities] = useState<SuggestEntity[]>([]);
  const [aiSuggestions, setAiSuggestions] = useState<string[]>([]);
  const [loadingIri, setLoadingIri] = useState(false);
  const [loadingAi, setLoadingAi] = useState(false);
  const [activeIndex, setActiveIndex] = useState(-1);

  const cancelPending = () => {
    const p = pendingRef.current;
    if (p.iriTimer !== null) window.clearTimeout(p.iriTimer);
    if (p.aiTimer !== null) window.clearTimeout(p.aiTimer);
    p.iriAbort?.abort();
    p.aiAbort?.abort();
    p.iriTimer = null;
    p.aiTimer = null;
    p.iriAbort = null;
    p.aiAbort = null;
    setLoadingIri(false);
    setLoadingAi(false);
  };

  // Cycle placeholder hints when input is empty and not focused
  useEffect(() => {
    if (value || focused) return;
    const id = window.setInterval(() => {
      setPlaceholderIdx((i) => (i + 1) % CYCLING_PLACEHOLDERS.length);
    }, 3600);
    return () => window.clearInterval(id);
  }, [value, focused]);

  // Close dropdown on outside click
  useEffect(() => {
    const onDocClick = (e: MouseEvent) => {
      if (containerRef.current && !containerRef.current.contains(e.target as Node)) {
        setOpen(false);
        setActiveIndex(-1);
      }
    };
    document.addEventListener("mousedown", onDocClick);
    return () => document.removeEventListener("mousedown", onDocClick);
  }, []);

  // Debounced IRI suggest (fast) + optional AI completion (slower)
  useEffect(() => {
    cancelPending();
    const q = value.trim();
    if (!q || !focused || suppressSuggestRef.current === q) {
      if (!q) {
        setEntities([]);
        setAiSuggestions([]);
      }
      return;
    }

    const iriAbort = new AbortController();
    pendingRef.current.iriAbort = iriAbort;
    pendingRef.current.iriTimer = window.setTimeout(async () => {
      setLoadingIri(true);
      try {
        const res = await fetchSuggest(q, false, model, iriAbort.signal);
        if (suppressSuggestRef.current === q || document.activeElement !== inputRef.current) return;
        setEntities(res.entities);
        setOpen(true);
      } catch {
        // aborted or offline
      } finally {
        setLoadingIri(false);
      }
    }, 110);

    if (aiEnabled && q.length >= 2 && !q.startsWith("http")) {
      const aiAbort = new AbortController();
      pendingRef.current.aiAbort = aiAbort;
      pendingRef.current.aiTimer = window.setTimeout(async () => {
        setLoadingAi(true);
        try {
          const res = await fetchSuggest(q, true, model, aiAbort.signal);
          if (suppressSuggestRef.current === q || document.activeElement !== inputRef.current) return;
          setAiSuggestions(res.ai_suggestions);
          if (res.ai_suggestions.length > 0) setOpen(true);
        } catch {
          // aborted or Ollama unavailable
        } finally {
          setLoadingAi(false);
        }
      }, 360);
    } else {
      setAiSuggestions([]);
    }

    return () => {
      cancelPending();
    };
  }, [value, focused, aiEnabled, model]);

  const flatItems = useMemo<DropdownItem[]>(() => {
    const list: DropdownItem[] = entities.map((entity) => ({ type: "entity", entity }));
    aiSuggestions.forEach((text) => list.push({ type: "ai", text }));
    return list;
  }, [entities, aiSuggestions]);

  const handleKeyDown = (e: React.KeyboardEvent<HTMLInputElement>) => {
    if (e.key === "Escape") {
      cancelPending();
      suppressSuggestRef.current = value.trim() || "__esc__";
      setOpen(false);
      setActiveIndex(-1);
      return;
    }
    if (e.key === "ArrowDown") {
      if (flatItems.length === 0) return;
      e.preventDefault();
      setOpen(true);
      setActiveIndex((prev) => (prev + 1) % flatItems.length);
      return;
    }
    if (e.key === "ArrowUp") {
      if (flatItems.length === 0) return;
      e.preventDefault();
      setOpen(true);
      setActiveIndex((prev) => (prev <= 0 ? flatItems.length - 1 : prev - 1));
      return;
    }
    if (e.key === "Enter") {
      e.preventDefault();
      if (open && activeIndex >= 0 && activeIndex < flatItems.length) {
        const chosen = flatItems[activeIndex];
        const nextVal = chosen.type === "entity" ? chosen.entity.iri : chosen.text;
        cancelPending();
        suppressSuggestRef.current = nextVal.trim();
        setOpen(false);
        setFocused(false);
        setActiveIndex(-1);
        inputRef.current?.blur();
        if (chosen.type === "entity") {
          onChange(chosen.entity.iri);
          onSelectEntity(chosen.entity.iri);
        } else {
          onChange(chosen.text);
          onSubmit(chosen.text);
        }
        return;
      }
      if (value.trim()) {
        cancelPending();
        suppressSuggestRef.current = value.trim();
        setOpen(false);
        setFocused(false);
        setActiveIndex(-1);
        inputRef.current?.blur();
        onSubmit(value.trim());
      }
    }
  };

  const showDropdown = open && focused && value.trim().length > 0 && (flatItems.length > 0 || loadingIri || loadingAi);

  return (
    <div ref={containerRef} className={cn("relative w-full", className)}>
      <div
        className={cn(
          "relative flex items-center bg-white border transition-all duration-200",
          size === "hero" ? "h-13 rounded-full px-5 shadow-[0_2px_12px_rgba(15,23,42,0.06)]" : "h-10 rounded-full px-3.5 shadow-[0_1px_4px_rgba(15,23,42,0.05)]",
          focused
            ? "border-amber-500/70 ring-4 ring-amber-500/10 shadow-[0_4px_20px_rgba(15,23,42,0.08)]"
            : "border-slate-200 hover:border-slate-300",
          showDropdown && "rounded-b-none rounded-t-2xl border-b-slate-100",
        )}
      >
        <Search
          className={cn(
            "shrink-0 transition-colors",
            size === "hero" ? "h-[18px] w-[18px] mr-3" : "h-4 w-4 mr-2.5",
            focused ? "text-amber-600" : "text-slate-400",
          )}
        />

        <div className="relative flex-1 min-w-0">
          <input
            ref={inputRef}
            type="text"
            role="combobox"
            aria-expanded={showDropdown}
            aria-controls={showDropdown ? listboxId : undefined}
            aria-activedescendant={showDropdown && activeIndex >= 0 ? `${listboxId}-opt-${activeIndex}` : undefined}
            aria-autocomplete="list"
            value={value}
            autoFocus={autoFocus}
            onChange={(e) => {
              suppressSuggestRef.current = null;
              onChange(e.target.value);
              setActiveIndex(-1);
              setOpen(true);
            }}
            onFocus={() => {
              setFocused(true);
              if (value.trim() && suppressSuggestRef.current !== value.trim()) setOpen(true);
            }}
            onBlur={() => {
              cancelPending();
              setFocused(false);
            }}
            onKeyDown={handleKeyDown}
            aria-label="Search knowledge graph entities or IRIs"
            className={cn(
              "w-full bg-transparent text-slate-900 outline-none placeholder:text-transparent",
              size === "hero" ? "text-[15px]" : "text-sm",
            )}
          />
          {!value && (
            <div className="pointer-events-none absolute inset-y-0 left-0 right-0 flex items-center overflow-hidden">
              <AnimatePresence mode="wait">
                <motion.span
                  key={placeholderIdx}
                  initial={{ opacity: 0, y: 6 }}
                  animate={{ opacity: 1, y: 0 }}
                  exit={{ opacity: 0, y: -6 }}
                  transition={{ duration: 0.25 }}
                  className={cn("truncate text-slate-400", size === "hero" ? "text-[15px]" : "text-sm")}
                >
                  {CYCLING_PLACEHOLDERS[placeholderIdx]}
                </motion.span>
              </AnimatePresence>
            </div>
          )}
        </div>

        {value && (
          <button
            type="button"
            onMouseDown={(e) => e.preventDefault()}
            onClick={() => {
              onChange("");
              setEntities([]);
              setAiSuggestions([]);
              setActiveIndex(-1);
              inputRef.current?.focus();
            }}
            aria-label="Clear search"
            className="ml-1 rounded-full p-1 text-slate-400 hover:bg-slate-100 hover:text-slate-700 cursor-pointer"
          >
            <X className="h-4 w-4" />
          </button>
        )}

        <button
          type="button"
          onMouseDown={(e) => e.preventDefault()}
          onClick={() => {
            if (value.trim()) {
              setOpen(false);
              setFocused(false);
              setActiveIndex(-1);
              inputRef.current?.blur();
              onSubmit(value.trim());
            }
          }}
          className={cn(
            "ml-1.5 shrink-0 rounded-full font-medium transition-colors cursor-pointer",
            size === "hero"
              ? "bg-slate-900 px-4 py-1.5 text-xs text-white hover:bg-amber-600"
              : "bg-slate-100 px-3 py-1 text-xs text-slate-700 hover:bg-slate-900 hover:text-white",
          )}
        >
          Search
        </button>
      </div>

      <AnimatePresence>
        {showDropdown && (
          <motion.div
            initial={{ opacity: 0, y: -4 }}
            animate={{ opacity: 1, y: 0 }}
            exit={{ opacity: 0, y: -4 }}
            transition={{ duration: 0.14 }}
            id={listboxId}
            role="listbox"
            className="absolute left-0 right-0 z-50 max-h-[min(280px,38vh)] overflow-y-auto rounded-b-2xl border border-t-0 border-amber-500/40 bg-white shadow-[0_14px_34px_rgba(15,23,42,0.12)]"
          >
            {entities.length > 0 && (
              <div className="py-1.5">
                <div className="px-4 py-1 text-[10px] font-semibold uppercase tracking-wider text-slate-400">
                  IRI &amp; Knowledge Graph Matches
                </div>
                {entities.map((ent, idx) => {
                  const style = kindStyle(ent.kind);
                  const active = activeIndex === idx;
                  return (
                    <button
                      key={ent.iri}
                      id={`${listboxId}-opt-${idx}`}
                      role="option"
                      aria-selected={active}
                      type="button"
                      onMouseDown={(e) => e.preventDefault()}
                      onMouseEnter={() => setActiveIndex(idx)}
                      onClick={() => {
                        setOpen(false);
                        setActiveIndex(-1);
                        onChange(ent.iri);
                        onSelectEntity(ent.iri);
                      }}
                      className={cn(
                        "flex w-full items-center justify-between gap-3 px-4 py-2 text-left transition-colors cursor-pointer",
                        active ? "bg-amber-50/80" : "hover:bg-slate-50",
                      )}
                    >
                      <div className="min-w-0 flex-1">
                        <div className="flex items-center gap-2">
                          <span className={cn("h-1.5 w-1.5 rounded-full shrink-0", style.dot)} />
                          <span className="truncate text-sm font-medium text-slate-900">{ent.label}</span>
                          <span
                            className={cn(
                              "shrink-0 rounded-full border px-1.5 py-0 text-[10px] font-medium",
                              style.badge,
                            )}
                          >
                            {ent.kind}
                          </span>
                        </div>
                        <div className="mt-0.5 truncate pl-3.5 font-mono text-[11px] text-slate-500">
                          {formatIriShort(ent.iri, 74)}
                        </div>
                      </div>
                      <ArrowUpRight className="h-3.5 w-3.5 shrink-0 text-slate-300" />
                    </button>
                  );
                })}
              </div>
            )}

            {(aiSuggestions.length > 0 || loadingAi) && (
              <div className={cn("py-1.5", entities.length > 0 && "border-t border-slate-100 bg-slate-50/50")}>
                <div className="flex items-center justify-between px-4 py-1">
                  <span className="inline-flex items-center gap-1 text-[10px] font-semibold uppercase tracking-wider text-amber-700">
                    <Sparkles className="h-3 w-3" />
                    AI Completions · {model}
                  </span>
                  {loadingAi && <span className="text-[10px] text-slate-400">thinking...</span>}
                </div>
                {aiSuggestions.map((s, i) => {
                  const flatIdx = entities.length + i;
                  const active = activeIndex === flatIdx;
                  return (
                    <button
                      key={s}
                      id={`${listboxId}-opt-${flatIdx}`}
                      role="option"
                      aria-selected={active}
                      type="button"
                      onMouseDown={(e) => e.preventDefault()}
                      onMouseEnter={() => setActiveIndex(flatIdx)}
                      onClick={() => {
                        setOpen(false);
                        setActiveIndex(-1);
                        onChange(s);
                        onSubmit(s);
                      }}
                      className={cn(
                        "flex w-full items-center gap-2.5 px-4 py-1.5 text-left text-sm text-slate-700 transition-colors cursor-pointer",
                        active ? "bg-amber-50/90 text-slate-900" : "hover:bg-slate-100/70",
                      )}
                    >
                      <Sparkles className="h-3.5 w-3.5 shrink-0 text-amber-500" />
                      <span className="truncate">{s}</span>
                    </button>
                  );
                })}
              </div>
            )}

            {loadingIri && entities.length === 0 && (
              <div className="px-4 py-3 text-xs text-slate-400">Searching IRIs and labels...</div>
            )}
          </motion.div>
        )}
      </AnimatePresence>
    </div>
  );
}
