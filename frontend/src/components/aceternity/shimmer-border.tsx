import React from "react";
import { cn } from "@/lib/utils";

interface ShimmerBorderProps {
  active?: boolean;
  children: React.ReactNode;
  className?: string;
}

/**
 * Refined animated hairline border that lights up strictly while AI synthesis is running.
 */
export function ShimmerBorder({ active = false, children, className }: ShimmerBorderProps) {
  return (
    <div
      className={cn(
        "rounded-xl p-[1px] transition-colors",
        active ? "et-shimmer-line" : "bg-slate-200/90",
        className,
      )}
    >
      <div className="rounded-[11px] bg-white">{children}</div>
    </div>
  );
}
