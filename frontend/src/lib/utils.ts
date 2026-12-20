import { type ClassValue, clsx } from "clsx";
import { twMerge } from "tailwind-merge";

export function cn(...inputs: ClassValue[]) {
  return twMerge(clsx(inputs));
}

export function formatIriShort(iri: string, maxLen = 68): string {
  const clean = iri.replace(/^https?:\/\//, "");
  if (clean.length <= maxLen) return clean;
  const hashIdx = clean.indexOf("#");
  if (hashIdx !== -1) {
    const frag = clean.slice(hashIdx);
    const keepStart = Math.max(18, maxLen - frag.length - 3);
    return `${clean.slice(0, keepStart)}...${frag}`;
  }
  return `${clean.slice(0, maxLen - 22)}...${clean.slice(-19)}`;
}

export function kindStyle(kind: string): { badge: string; dot: string; hex: number } {
  switch (kind) {
    case "Class":
      return {
        badge: "border-[var(--border)] bg-[var(--bg-subtle)] text-[var(--accent-text)]",
        dot: "bg-[#1a73e8] dark:bg-[#8ab4f8]",
        hex: 0x1a73e8,
      };
    case "Property":
      return {
        badge: "border-[var(--border)] bg-[var(--bg-subtle)] text-[#137333] dark:text-[#81c995]",
        dot: "bg-[#1e8e3e] dark:bg-[#81c995]",
        hex: 0x1e8e3e,
      };
    case "Dataset":
      return {
        badge: "border-[var(--border)] bg-[var(--bg-subtle)] text-[var(--text)]",
        dot: "bg-[#5f6368] dark:bg-[#bdc1c6]",
        hex: 0x3c4043,
      };
    case "LevelMember":
      return {
        badge: "border-[var(--border)] bg-[var(--bg-subtle)] text-[var(--text-secondary)]",
        dot: "bg-[#1a73e8]/75 dark:bg-[#8ab4f8]/80",
        hex: 0x4285f4,
      };
    case "Observation":
      return {
        badge: "border-[var(--border)] bg-[var(--bg-subtle)] text-[var(--text-muted)]",
        dot: "bg-[#9aa0a6]",
        hex: 0x80868b,
      };
    default:
      return {
        badge: "border-[var(--border)] bg-[var(--bg-subtle)] text-[var(--text-muted)]",
        dot: "bg-[#70757a] dark:bg-[#9aa0a6]",
        hex: 0x5f6368,
      };
  }
}

/** Human-readable meaning of a cross-KG link relation (SKOS-style codes from the linker). */
export function relationInfo(relation: string): { label: string; hint: string } {
  switch (relation) {
    case "bridge":
      return { label: "Linked", hint: "Connected by an explicit edge in the knowledge graph" };
    case "closeMatch":
      return { label: "Same concept", hint: "Both describe the same dimension concept" };
    case "relatedMatch":
      return { label: "Related", hint: "Mentions the same dimension concept" };
    default:
      return { label: relation, hint: relation };
  }
}

/** Turn linker evidence codes ("edge:inv:hasLevel; concept:Sex; tokens:sex") into readable text. */
export function formatEvidence(evidence: string): string {
  return evidence
    .split(";")
    .map((part) => part.trim())
    .filter(Boolean)
    .map((part) => {
      if (part.startsWith("edge:")) {
        const path = part.slice(5).replace(/inv:/g, "").split("/").join(" → ");
        return `edge ${path}`;
      }
      if (part.startsWith("concept:")) return `concept ${part.slice(8).split(",").join(", ")}`;
      if (part.startsWith("tokens:")) return `shared words ${part.slice(7).split(",").join(", ")}`;
      if (part.startsWith("cos=")) return `embedding similarity ${part.slice(4)}`;
      return part;
    })
    .join(" · ");
}
