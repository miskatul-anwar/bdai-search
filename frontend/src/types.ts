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
  kg_partitions?: number;
  cross_kg_links?: number;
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

export interface CrossKgLinkPreview {
  target_iri: string;
  target_label: string;
  target_kg: string;
  target_kg_label: string;
  relation: string;
  score: number;
}

export interface CrossKgLink extends CrossKgLinkPreview {
  target_kind: string;
  signals: {
    cosine: number;
    csls: number;
    sinkhorn: number;
    lexical: number;
    structural: number;
  };
  method: string;
  evidence: string;
}

export interface KgFacet {
  kg_id: string;
  label: string;
  count: number;
  direct_count: number;
  linked_count: number;
}

export interface FederationInfo {
  enabled: boolean;
  matched_kgs: number;
  total_kgs: number;
  cross_kg_expanded: number;
  strategy: string;
}

export interface KgPartitionSummary {
  kg_id: string;
  label: string;
  entity_count: number;
  embedded_count: number;
  outbound_links: number;
  inbound_links: number;
}

export interface KgsResponse {
  partitions: KgPartitionSummary[];
  bridges: Array<{
    source_kg: string;
    source_label: string;
    target_kg: string;
    target_label: string;
    count: number;
    avg_score: number;
  }>;
  total_partitions: number;
  total_links: number;
}

export interface KGEntityHit {
  iri: string;
  local_name: string;
  label: string;
  kind: EntityKind | string;
  namespace: string;
  source_file: string;
  kg_id?: string;
  kg_label?: string;
  triple_count: number;
  match_type: string;
  score: number;
  snippets: string[];
  linked_kgs?: CrossKgLinkPreview[];
  via_link?: {
    source_iri: string;
    source_label: string;
    source_kg: string;
    source_kg_label: string;
    relation: string;
    score: number;
  };
}

export interface SearchResponse {
  query: string;
  results: KGEntityHit[];
  total: number;
  exact_iri_match: string | null;
  facets: Record<string, number>;
  kg_facets?: KgFacet[];
  federation?: FederationInfo;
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
  is_cross_kg?: boolean;
  kg_label?: string;
}

export interface GraphEdge {
  source: string;
  target: string;
  label: string;
  direction: "in" | "out";
  is_cross_kg?: boolean;
  relation?: string;
}

/** One dataset's totals for an area or category. `values` follow the order of `measures`. */
export interface DatasetFigures {
  dataset: string;
  dataset_iri: string;
  measures: Array<{ measure: string; label: string; total: number; records: number }>;
  splits: Array<{
    level: string;
    meaning: string;
    rows: Array<{ iri: string | null; name: string; values: number[] }>;
  }>;
}

export interface EntityDetail {
  iri: string;
  local_name: string;
  label: string;
  kind: string;
  namespace: string;
  source_file: string;
  kg_id?: string;
  kg_label?: string;
  triple_count: number;
  types: Array<{ iri: string; label: string }>;
  outgoing: OutgoingTriple[];
  incoming: IncomingTriple[];
  cross_kg_links?: CrossKgLink[];
  graph: {
    nodes: GraphNode[];
    edges: GraphEdge[];
  };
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

export interface AiCitation {
  label: string;
  iri: string;
  kind: string;
}

export interface AiOverviewResponse {
  query: string;
  model: string;
  text: string;
  citations: AiCitation[];
  follow_ups?: string[];
  total_duration_ms: number | null;
}

export interface AiChatTurn {
  id: string;
  role: "user" | "assistant";
  content: string;
  citations?: AiCitation[];
  follow_ups?: string[];
  model?: string;
  duration_ms?: number | null;
  loading?: boolean;
  error?: string | null;
}

export interface FollowUpResponse {
  model: string;
  answer: string;
  citations: AiCitation[];
  follow_ups: string[];
  total_duration_ms: number | null;
}

export type ActiveTab = "all" | "ai" | "entities" | "triples";
