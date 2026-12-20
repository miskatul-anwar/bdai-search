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
        badge: "border-amber-200 bg-amber-50 text-amber-800",
        dot: "bg-amber-500",
        hex: 0xd97706,
      };
    case "Property":
      return {
        badge: "border-sky-200 bg-sky-50 text-sky-800",
        dot: "bg-sky-500",
        hex: 0x0284c7,
      };
    case "Dataset":
      return {
        badge: "border-emerald-200 bg-emerald-50 text-emerald-800",
        dot: "bg-emerald-500",
        hex: 0x059669,
      };
    case "LevelMember":
      return {
        badge: "border-indigo-200 bg-indigo-50 text-indigo-800",
        dot: "bg-indigo-500",
        hex: 0x4f46e5,
      };
    case "Observation":
      return {
        badge: "border-slate-200 bg-slate-100 text-slate-700",
        dot: "bg-slate-400",
        hex: 0x64748b,
      };
    default:
      return {
        badge: "border-orange-200 bg-orange-50 text-orange-800",
        dot: "bg-orange-500",
        hex: 0xea580c,
      };
  }
}
