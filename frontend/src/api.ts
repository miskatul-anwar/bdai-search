import type {
  AiOverviewResponse,
  DatasetFigures,
  EntityDetail,
  FollowUpResponse,
  KgsResponse,
  OllamaHealth,
  SearchResponse,
  StatsResponse,
  SuggestResponse,
  TriplesResponse,
} from "./types";

async function jsonOrThrow<T>(res: Response): Promise<T> {
  if (!res.ok) {
    let detail = `${res.status} ${res.statusText}`;
    try {
      const data = await res.json();
      if (data?.detail) detail = String(data.detail);
    } catch {
      // ignore non-json error body
    }
    throw new Error(detail);
  }
  return res.json() as Promise<T>;
}

export async function fetchStats(): Promise<StatsResponse> {
  const res = await fetch("/api/stats");
  return jsonOrThrow<StatsResponse>(res);
}

export async function fetchOllamaHealth(): Promise<OllamaHealth> {
  const res = await fetch("/api/ollama/health");
  return jsonOrThrow<OllamaHealth>(res);
}

export async function searchAll(
  q: string,
  kind?: string | null,
  limit = 25,
  offset = 0,
  kg?: string | null,
): Promise<SearchResponse> {
  const params = new URLSearchParams({ q, limit: String(limit), offset: String(offset) });
  if (kind && kind !== "All") params.set("kind", kind);
  if (kg && kg !== "All") params.set("kg", kg);
  const res = await fetch(`/api/search?${params.toString()}`);
  return jsonOrThrow<SearchResponse>(res);
}

export async function fetchKgs(): Promise<KgsResponse> {
  const res = await fetch("/api/kgs");
  return jsonOrThrow<KgsResponse>(res);
}

export async function fetchSuggest(
  q: string,
  ai: boolean,
  model?: string,
  signal?: AbortSignal,
): Promise<SuggestResponse> {
  const params = new URLSearchParams({ q, ai: String(ai), limit: "6" });
  if (model) params.set("model", model);
  const res = await fetch(`/api/suggest?${params.toString()}`, { signal });
  return jsonOrThrow<SuggestResponse>(res);
}

export async function fetchEntity(
  iri: string,
  signal?: AbortSignal,
  limitTriples = 150,
): Promise<EntityDetail> {
  const params = new URLSearchParams({ iri, limit_triples: String(limitTriples) });
  const res = await fetch(`/api/entity?${params.toString()}`, { signal });
  return jsonOrThrow<EntityDetail>(res);
}

/** Totals for an area or category from every dataset; empty for other entities. */
export async function fetchEntityFigures(iri: string, signal?: AbortSignal): Promise<DatasetFigures[]> {
  const params = new URLSearchParams({ iri });
  const res = await fetch(`/api/entity/figures?${params.toString()}`, { signal });
  return (await jsonOrThrow<{ figures: DatasetFigures[] }>(res)).figures;
}

export async function fetchTriples(q: string, limit = 60): Promise<TriplesResponse> {
  const params = new URLSearchParams({ q, limit: String(limit) });
  const res = await fetch(`/api/triples?${params.toString()}`);
  return jsonOrThrow<TriplesResponse>(res);
}

export async function generateAiOverview(
  query: string,
  model?: string,
  signal?: AbortSignal,
): Promise<AiOverviewResponse> {
  const res = await fetch("/api/ai/overview", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ query, model }),
    signal,
  });
  return jsonOrThrow<AiOverviewResponse>(res);
}

export async function sendAiFollowUp(
  messages: Array<{ role: "user" | "assistant"; content: string }>,
  entityIri?: string | null,
  model?: string,
  signal?: AbortSignal,
): Promise<FollowUpResponse> {
  const res = await fetch("/api/ai/followup", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      messages,
      entity_iri: entityIri ?? null,
      model,
    }),
    signal,
  });
  return jsonOrThrow<FollowUpResponse>(res);
}
