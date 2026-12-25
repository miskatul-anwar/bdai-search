import { useEffect, useState } from "react";
import { fetchEntityFigures } from "@/api";
import type { DatasetFigures } from "@/types";

interface EntityFiguresProps {
  iri: string;
  onOpenEntity: (iri: string) => void;
}

const number = (value: number) => value.toLocaleString("en-US");
const sentence = (text: string) => text.charAt(0).toUpperCase() + text.slice(1);

/** What every dataset records about this area or category. Renders nothing when there is none. */
export function EntityFigures({ iri, onOpenEntity }: EntityFiguresProps) {
  const [figures, setFigures] = useState<DatasetFigures[]>([]);

  useEffect(() => {
    const ac = new AbortController();
    fetchEntityFigures(iri, ac.signal)
      .then(setFigures)
      .catch(() => {
        // The rest of the page stands without them.
      });
    return () => ac.abort();
  }, [iri]);

  if (figures.length === 0) return null;

  return (
    <section>
      <h2 className="mb-3 text-[13px] font-semibold text-[var(--text-muted)]">Figures from the datasets</h2>
      <div className="divide-y divide-[var(--border-subtle)] overflow-hidden rounded-2xl border border-[var(--border-subtle)] bg-[var(--bg-elevated)]">
        {figures.map((f) => (
          <div key={f.dataset_iri} className="px-5 py-4 text-[14px]">
            <button
              type="button"
              onClick={() => onOpenEntity(f.dataset_iri)}
              className="text-left font-medium text-[var(--link)] hover:underline cursor-pointer"
            >
              {f.dataset}
            </button>
            <table className="mt-2 w-full tabular-nums">
              <thead>
                <tr className="text-left text-[12.5px] text-[var(--text-muted)]">
                  <th className="py-1 font-normal" />
                  {f.measures.map((m) => (
                    <th key={m.measure} className="py-1 pl-4 text-right font-normal">
                      {m.label}
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody className="text-[var(--text)]">
                <tr className="font-semibold">
                  <th className="py-1 text-left">Total</th>
                  {f.measures.map((m) => (
                    <td key={m.measure} className="py-1 pl-4 text-right">
                      {number(m.total)}
                    </td>
                  ))}
                </tr>
              </tbody>
              {f.splits.map((s) => (
                <tbody key={s.level} className="text-[var(--text)]">
                  <tr>
                    <th
                      colSpan={f.measures.length + 1}
                      className="pb-1 pt-3 text-left text-[12.5px] font-normal text-[var(--text-muted)]"
                    >
                      By {s.meaning}
                    </th>
                  </tr>
                  {s.rows.map((r) => (
                    <tr key={r.iri ?? "none"}>
                      <th className="py-1 text-left font-normal">{sentence(r.name)}</th>
                      {r.values.map((v, i) => (
                        <td key={f.measures[i].measure} className="py-1 pl-4 text-right">
                          {number(v)}
                        </td>
                      ))}
                    </tr>
                  ))}
                </tbody>
              ))}
            </table>
          </div>
        ))}
      </div>
    </section>
  );
}
