export type EntityKind = "Class" | "Property" | "Dataset" | "LevelMember" | "Observation" | "Entity";

export interface KGStats {
  indexed: boolean;
  total_entities?: number;
  total_triples?: number;
  files_indexed?: number;
  total_observations?: number;
  indexed_at?: string;
  kinds?: Record<string, number>;
  db_size_mb?: number;
}

export interface StatsResponse {
  kg: KGStats;
  ollama: {
    connected: boolean;
    default_model: string;
    local_port: number;
  };
}

export interface OllamaHealth {
  connected: boolean;
  local_port: number;
  remote_host: string;
  remote_port: number;
  remote_ollama_port: number;
  default_model: string;
  default_model_available: boolean;
  model_count: number;
  models: string[];
  uptime_seconds: number | null;
  last_error: string | null;
}

export interface KGEntityHit {
  iri: string;
  local_name: string;
  label: string;
  kind: EntityKind | string;
  namespace: string;
  source_file: string;
  triple_count: number;
  match_type: string;
  score: number;
  snippets: string[];
}

export interface WikidataHit {
  id: string;
  label: string;
  description: string;
  url: string;
  aliases: string[];
}

export interface WikidataSummary {
  id: string;
  label: string;
  description: string;
  aliases: string[];
  url: string;
  wikipedia_url: string | null;
  image_url: string | null;
}

export interface SearchResponse {
  query: string;
  results: KGEntityHit[];
  total: number;
  exact_iri_match: string | null;
  facets: Record<string, number>;
  wikidata: WikidataHit[];
}

export interface SuggestEntity {
  iri: string;
  local_name: string;
  label: string;
  kind: EntityKind | string;
  namespace: string;
  match_type: string;
}

export interface SuggestResponse {
  query: string;
  entities: SuggestEntity[];
  ai_suggestions: string[];
  model: string;
}

export interface OutgoingTriple {
  predicate: string;
  predicate_label: string;
  object: string;
  object_label: string;
  is_literal: boolean;
  object_kind: string | null;
  source_file: string;
}

export interface IncomingTriple {
  subject: string;
  subject_label: string;
  subject_kind: string;
  predicate: string;
  predicate_label: string;
  source_file: string;
}

export interface GraphNode {
  id: string;
  label: string;
  kind: string;
  is_center: boolean;
}

export interface GraphEdge {
  source: string;
  target: string;
  label: string;
  direction: "in" | "out";
}

export interface EntityDetail {
  iri: string;
  local_name: string;
  label: string;
  kind: string;
  namespace: string;
  source_file: string;
  triple_count: number;
  types: Array<{ iri: string; label: string }>;
  outgoing: OutgoingTriple[];
  incoming: IncomingTriple[];
  graph: {
    nodes: GraphNode[];
    edges: GraphEdge[];
  };
  wikidata: WikidataSummary | null;
}

export interface TripleRow {
  subject: string;
  subject_label: string;
  predicate: string;
  predicate_label: string;
  object: string;
  object_label: string;
  is_literal: boolean;
  source_file: string;
}

export interface TriplesResponse {
  query: string;
  total: number;
  triples: TripleRow[];
}

export interface AiOverviewResponse {
  query: string;
  model: string;
  text: string;
  citations: Array<{ label: string; iri: string; kind: string }>;
  total_duration_ms: number | null;
}

export type ActiveTab = "all" | "entities" | "triples" | "wikidata";
