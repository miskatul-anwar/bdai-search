import React, { useEffect, useId, useMemo, useRef, useState } from "react";
import { AnimatePresence, motion } from "framer-motion";
import { Search, Sparkles, X } from "lucide-react";
import { fetchSuggest } from "@/api";
import { cn, formatIriShort, kindStyle } from "@/lib/utils";
import type { SuggestEntity } from "@/types";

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

  useEffect(() => {
    const onDocClick = (e: MouseEvent) => {
      if (containerRef.current && !containerRef.current.contains(e.target as Node)) {
        cancelPending();
        setOpen(false);
        setActiveIndex(-1);
      }
    };
    document.addEventListener("mousedown", onDocClick);
    return () => document.removeEventListener("mousedown", onDocClick);
  }, []);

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

  const showDropdown =
    open && focused && value.trim().length > 0 && (flatItems.length > 0 || loadingIri || loadingAi);

  return (
    <div ref={containerRef} className={cn("relative w-full", className)}>
      <div
        className={cn(
          "relative flex items-center bg-[var(--bg-elevated)] border transition-shadow duration-150",
          size === "hero" ? "h-[46px] rounded-[24px] px-4" : "h-[42px] rounded-[24px] px-4",
          focused || showDropdown
            ? "border-transparent shadow-[var(--search-shadow)]"
            : "border-[var(--border)] hover:border-transparent hover:shadow-[var(--search-shadow)]",
          showDropdown && "rounded-b-none rounded-t-[24px]",
        )}
      >
        <Search className="mr-3 h-[17px] w-[17px] shrink-0 text-[var(--text-faint)]" />

        <input
          ref={inputRef}
          type="text"
          role="combobox"
          aria-expanded={showDropdown}
          aria-controls={showDropdown ? listboxId : undefined}
          aria-activedescendant={
            showDropdown && activeIndex >= 0 ? `${listboxId}-opt-${activeIndex}` : undefined
          }
          aria-autocomplete="list"
          value={value}
          autoFocus={autoFocus}
          placeholder="Search Bangladesh knowledge graph or paste an IRI"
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
            "w-full min-w-0 bg-transparent text-[var(--text)] outline-none placeholder:text-[var(--text-muted)]",
            size === "hero" ? "text-[16px]" : "text-[15px]",
          )}
        />

        {value && (
          <button
            type="button"
            onMouseDown={(e) => e.preventDefault()}
            onClick={() => {
              cancelPending();
              suppressSuggestRef.current = null;
              onChange("");
              setEntities([]);
              setAiSuggestions([]);
              setActiveIndex(-1);
              inputRef.current?.focus();
            }}
            aria-label="Clear search"
            className="ml-1 mr-1 shrink-0 border-r border-[var(--border-subtle)] pr-2.5 pl-1 py-1 text-[var(--text-muted)] hover:text-[var(--text)] cursor-pointer"
          >
            <X className="h-[17px] w-[17px]" />
          </button>
        )}

        <button
          type="button"
          onMouseDown={(e) => e.preventDefault()}
          onClick={() => {
            if (value.trim()) {
              cancelPending();
              suppressSuggestRef.current = value.trim();
              setOpen(false);
              setFocused(false);
              setActiveIndex(-1);
              inputRef.current?.blur();
              onSubmit(value.trim());
            }
          }}
          aria-label="Submit search"
          className="ml-0.5 shrink-0 rounded-full p-1 text-[var(--accent)] hover:bg-[var(--accent-soft)] cursor-pointer"
        >
          <Search className="h-[17px] w-[17px]" />
        </button>
      </div>

      <AnimatePresence>
        {showDropdown && (
          <motion.div
            id={listboxId}
            role="listbox"
            initial={{ opacity: 0 }}
            animate={{ opacity: 1 }}
            exit={{ opacity: 0 }}
            transition={{ duration: 0.1 }}
            className="absolute left-0 right-0 z-50 max-h-[min(280px,38vh)] overflow-y-auto rounded-b-[24px] bg-[var(--bg-elevated)] pb-2 shadow-[var(--search-shadow-drop)]"
          >
            <div className="mx-4 mb-1 border-t border-[var(--border-subtle)]" />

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
                    cancelPending();
                    suppressSuggestRef.current = ent.iri.trim();
                    setOpen(false);
                    setFocused(false);
                    setActiveIndex(-1);
                    inputRef.current?.blur();
                    onChange(ent.iri);
                    onSelectEntity(ent.iri);
                  }}
                  className={cn(
                    "flex w-full items-center gap-3 px-4 py-2 text-left transition-colors cursor-pointer",
                    active ? "bg-[var(--bg-hover)]" : "hover:bg-[var(--bg-subtle)]",
                  )}
                >
                  <Search className="h-4 w-4 shrink-0 text-[var(--text-faint)]" />
                  <div className="min-w-0 flex-1">
                    <div className="flex items-center gap-2">
                      <span className="truncate text-[14px] text-[var(--text)]">{ent.label}</span>
                      <span className={cn("shrink-0 rounded-full border px-1.5 text-[10px]", style.badge)}>
                        {ent.kind}
                      </span>
                    </div>
                    <div className="truncate font-mono text-[11px] text-[var(--text-muted)]">
                      {formatIriShort(ent.iri, 70)}
                    </div>
                  </div>
                </button>
              );
            })}

            {(aiSuggestions.length > 0 || loadingAi) && (
              <div className={cn(entities.length > 0 && "mt-1 border-t border-[var(--border-subtle)] pt-1")}>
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
                        cancelPending();
                        suppressSuggestRef.current = s.trim();
                        setOpen(false);
                        setFocused(false);
                        setActiveIndex(-1);
                        inputRef.current?.blur();
                        onChange(s);
                        onSubmit(s);
                      }}
                      className={cn(
                        "flex w-full items-center gap-3 px-4 py-1.5 text-left text-[14px] text-[var(--text)] transition-colors cursor-pointer",
                        active ? "bg-[var(--bg-hover)]" : "hover:bg-[var(--bg-subtle)]",
                      )}
                    >
                      <Sparkles className="h-3.5 w-3.5 shrink-0 text-[var(--accent)]" />
                      <span className="truncate">{s}</span>
                    </button>
                  );
                })}
              </div>
            )}

            {loadingIri && entities.length === 0 && (
              <div className="px-4 py-2.5 text-[13px] text-[var(--text-muted)]">Searching…</div>
            )}
          </motion.div>
        )}
      </AnimatePresence>
    </div>
  );
}
