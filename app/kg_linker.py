"""Cross-KG entity linking using CSLS, balanced-dustbin Sinkhorn OT, lexical & structural signals.

Implements a lightweight, unsupervised hybrid alignment pipeline grounded in:
- CSLS (Conneau et al., ICLR 2018): mitigates embedding hubness in high dimensions.
- Balanced-dustbin Sinkhorn-Knopp OT (Cuturi, NeurIPS 2013; Sarlin et al., CVPR 2020;
  FGWEA, Tang et al., ACL Findings 2023): soft 1-to-1 matching with unmatched rejection.
- Hybrid lexical + structural matching (Simple-HHEA, Jiang et al., 2023;
  BERT-INT, Tang et al., IJCAI 2020; LogMap, ISWC 2011; PARIS, VLDB 2011).
"""

from __future__ import annotations

import math
import re
import sqlite3
import time
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

import numpy as np

RDF_TYPE = "http://www.w3.org/1999/02/22-rdf-syntax-ns#type"

BOILERPLATE_TOKENS = frozenset(
    {
        "all",
        "name",
        "id",
        "type",
        "tbox",
        "abox",
        "dim",
        "hierarchy",
        "level",
        "member",
        "in",
        "of",
        "the",
        "to",
        "for",
        "from",
        "by",
        "and",
        "a",
        "an",
        "unique",
        "people",
        "country",
    }
)

KG_LABELS: dict[str, str] = {
    "datasets/socioeconomic": "Socioeconomic Datasets",
    "dimensions/geography": "Geography",
    "dimensions/disabilitytype": "Disability Type",
    "dimensions/agegroup": "Age Group",
    "dimensions/attendingschool": "Attending School",
    "dimensions/drinkingwatersrc": "Drinking Water",
    "dimensions/electricity": "Electricity",
    "dimensions/ethnicgroup": "Ethnic Group",
    "dimensions/fieldofactivity": "Field of Activity",
    "dimensions/householdsize": "Household Size",
    "dimensions/householdstructure": "Household Structure",
    "dimensions/householdtype": "Household Type",
    "dimensions/housingtenancy": "Housing Tenancy",
    "dimensions/livingposition": "Living Position",
    "dimensions/maritalstatus": "Marital Status",
    "dimensions/religion": "Religion",
    "dimensions/residence": "Residence",
    "dimensions/sex": "Sex",
    "dimensions/toiletfacility": "Toilet Facility",
}

_CAMEL_1 = re.compile(r"([a-z0-9])([A-Z])")
_CAMEL_2 = re.compile(r"([A-Z]+)([A-Z][a-z])")
_WORD_RE = re.compile(r"[A-Za-z0-9]+")
_NON_ALNUM_RE = re.compile(r"[^a-z0-9]+")


def _local_name(iri: str) -> str:
    if "#" in iri:
        return iri.rsplit("#", 1)[1]
    if "/" in iri:
        return iri.rsplit("/", 1)[1]
    return iri


def kg_partition_of(iri: str, source_file: str = "") -> str:
    """Derive canonical BIKE-CSECU sub-KG partition ID from IRI (preferred) or source_file."""
    if "/knowledgegraph/" in iri:
        tail = iri.split("/knowledgegraph/", 1)[1].split("#", 1)[0]
        parts = [p for p in tail.split("/") if p]
        if len(parts) >= 2 and parts[0] in ("datasets", "dimensions", "vocabulary"):
            return f"{parts[0]}/{parts[1]}"
    if source_file:
        parts = [p for p in source_file.replace("\\", "/").split("/") if p]
        if len(parts) >= 2:
            return f"{parts[0]}/{parts[1]}"
    return "core"


def kg_label_of(kg_id: str) -> str:
    """Return human-readable label for a KG partition ID."""
    if kg_id in KG_LABELS:
        return KG_LABELS[kg_id]
    tail = kg_id.rsplit("/", 1)[-1]
    spaced = _CAMEL_1.sub(r"\1 \2", tail).replace("_", " ").replace("-", " ").strip()
    return spaced.title() if spaced else kg_id


def _tokenize(text: str) -> list[str]:
    s = _CAMEL_1.sub(r"\1 \2", text or "")
    s = _CAMEL_2.sub(r"\1 \2", s)
    return [t.lower() for t in _WORD_RE.findall(s) if len(t) >= 2]


def _char_ngrams(text: str, n: int = 3) -> set[str]:
    s = _NON_ALNUM_RE.sub("", (text or "").lower())
    if not s:
        return set()
    if len(s) < n:
        return {s}
    return {s[i : i + n] for i in range(len(s) - n + 1)}


def _logsumexp(arr: np.ndarray, axis: int, keepdims: bool = False) -> np.ndarray:
    max_val = np.max(arr, axis=axis, keepdims=True)
    shifted = np.exp(arr - max_val)
    res = max_val + np.log(np.sum(shifted, axis=axis, keepdims=True))
    if not keepdims:
        return np.squeeze(res, axis=axis)
    return res


def sinkhorn_with_dustbin(
    sim_matrix: np.ndarray,
    eps: float = 0.05,
    dust_val: float = 0.68,
    n_iters: int = 30,
) -> np.ndarray:
    """Compute entropic OT soft assignment with balanced dustbin marginals.

    Handles arbitrarily unbalanced KG pairs (m != n, e.g., 7 x 91) by setting:
      log_a = [0, ..., 0, log(n)]   (row masses sum to m + n)
      log_b = [0, ..., 0, log(m)]   (col masses sum to m + n)
    so unmatched entities cleanly absorb into the dustbin row/column.
    """
    sim = np.asarray(sim_matrix, dtype=np.float64)
    if sim.ndim != 2 or sim.shape[0] == 0 or sim.shape[1] == 0:
        return np.zeros_like(sim, dtype=np.float64)
    m, n = sim.shape
    aug = np.full((m + 1, n + 1), float(dust_val), dtype=np.float64)
    aug[:m, :n] = sim
    aug[m, n] = float(dust_val)

    log_a = np.zeros((m + 1, 1), dtype=np.float64)
    log_a[m, 0] = math.log(float(n))
    log_b = np.zeros((1, n + 1), dtype=np.float64)
    log_b[0, n] = math.log(float(m))

    log_p = aug / float(eps)
    for _ in range(n_iters):
        log_p = log_p - _logsumexp(log_p, axis=1, keepdims=True) + log_a
        log_p = log_p - _logsumexp(log_p, axis=0, keepdims=True) + log_b

    return np.exp(log_p[:m, :n])


def _format_method(
    csls_v: float,
    cos_v: float,
    ot_v: float,
    lex_v: float,
    st_v: float,
) -> str:
    parts: list[str] = []
    if csls_v >= 0.0 or cos_v >= 0.65:
        parts.append("CSLS")
    if ot_v >= 0.15:
        parts.append("OT")
    if lex_v >= 0.18:
        parts.append("Lexical")
    if st_v >= 0.25:
        parts.append("Graph")
    return "+".join(parts) if parts else "Hybrid"


VOCAB_PREFIXES = (
    "http://www.w3.org/",
    "http://purl.org/",
    "http://xmlns.com/",
    "http://schema.org/",
    "https://schema.org/",
)

# Predicates that describe schema typing rather than a semantic relationship between entities.
IGNORED_STRUCT_PREDICATES = frozenset({"range", "subPropertyOf", "conformsTo", "seeAlso", "isDefinedBy"})

# Roles that stand for a whole dimension concept (safe to "closeMatch" across KGs).
CONCEPT_ROLES = frozenset({"level", "hierarchy", "dimension"})

# Domain shorthand used in BIKE-CSECU dataset names (e.g. PopByAdm5ResLivpos, HouseByGeoResHouseStruct).
CONCEPT_ALIASES: dict[str, list[tuple[str, ...]]] = {
    "dimensions/geography": [("geo",), ("adm5",), ("geography",), ("geographical",), ("administrative",)],
    "dimensions/residence": [("res",), ("residence",)],
    "dimensions/maritalstatus": [("married",), ("marital",), ("marrital",)],
    "dimensions/livingposition": [("livpos",), ("living",)],
    "dimensions/householdstructure": [("house", "struct"), ("household", "struct"), ("household", "structure")],
    "dimensions/ethnicgroup": [("ethnic",)],
    "dimensions/disabilitytype": [("disability",)],
    "dimensions/agegroup": [("age",)],
    "dimensions/toiletfacility": [("toilet",)],
    "dimensions/housingtenancy": [("tenancy",)],
    "dimensions/electricity": [("electricity",), ("electric",)],
    "dimensions/religion": [("religion",)],
    "dimensions/sex": [("sex",)],
    "dimensions/drinkingwatersrc": [("drinking", "water")],
    "dimensions/fieldofactivity": [("field", "activity")],
    "dimensions/attendingschool": [("attending", "school")],
}

_PHRASE_STOP = frozenset({"of", "the", "a", "an", "for", "by", "in", "to", "and", "all", "hierarchy", "dim", "dimension"})


def _is_bnode(node: str) -> bool:
    return not node.startswith(("http://", "https://", "urn:"))


def _is_vocab(node: str) -> bool:
    return node.startswith(VOCAB_PREFIXES)


def is_dimension_kg(kg_id: str) -> bool:
    return kg_id.startswith("dimensions/")


def entity_role(iri: str, kind: str, type_names: set[str], kg_id: str) -> str:
    """Classify an entity's structural role in the QB4OLAP cube schema."""
    if kind == "LevelMember" or "/abox/" in iri:
        return "member"
    if "Hierarchy" in type_names:
        return "hierarchy"
    if "DimensionProperty" in type_names:
        return "dimension"
    if kind == "Dataset" or "DataSet" in type_names or "DataStructureDefinition" in type_names:
        return "dataset"
    if "MeasureProperty" in type_names:
        return "measure"
    if kind == "Class" or "LevelProperty" in type_names or "Class" in type_names:
        return "level"
    if kind == "Property" or type_names & {"LevelAttribute", "DatatypeProperty", "ObjectProperty", "Property", "RollupProperty"}:
        return "attribute"
    return "level" if is_dimension_kg(kg_id) and kind == "Class" else "other"


def _phrase_tokens(text: str) -> list[str]:
    return [t for t in _tokenize(text) if t not in _PHRASE_STOP]


def build_concept_index(level_meta_by_kg: dict[str, list[tuple[str, str, str, str]]]) -> dict[str, set[tuple[str, ...]]]:
    """Phrases (token tuples) identifying each dimension concept: KG label, level-class names, and aliases."""
    index: dict[str, set[tuple[str, ...]]] = defaultdict(set)
    for kg_id, levels in level_meta_by_kg.items():
        if not is_dimension_kg(kg_id):
            continue
        label_toks = tuple(_phrase_tokens(kg_label_of(kg_id)))
        if label_toks:
            index[kg_id].add(label_toks)
        for local_name, _label, _kind, _src in levels:
            toks = tuple(t for t in _phrase_tokens(local_name) if t not in BOILERPLATE_TOKENS or t == "type")
            # Only multi-token level names are distinctive enough (e.g. "marital status", "disability type").
            if len(toks) >= 2 and kg_id != "dimensions/geography":
                index[kg_id].add(toks)
        for alias in CONCEPT_ALIASES.get(kg_id, []):
            index[kg_id].add(alias)
    return dict(index)


def detect_concepts(text: str, concept_index: dict[str, set[tuple[str, ...]]]) -> set[str]:
    """Dimension concepts mentioned in text, using contiguous phrase matches; longer spans win overlaps."""
    toks = _phrase_tokens(text)
    if not toks:
        return set()
    spans: list[tuple[int, int, str]] = []
    for kg_id, phrases in concept_index.items():
        for phrase in phrases:
            n = len(phrase)
            for s_i in range(len(toks) - n + 1):
                if tuple(toks[s_i : s_i + n]) == phrase:
                    spans.append((s_i, s_i + n, kg_id))
    spans.sort(key=lambda sp: (-(sp[1] - sp[0]), sp[0]))
    taken: list[tuple[int, int]] = []
    found: set[str] = set()
    for a, b, kg_id in spans:
        if any(a < tb and ta < b for ta, tb in taken):
            continue
        taken.append((a, b))
        found.add(kg_id)
    return found


def concept_overlap(kg_a: str, conc_a: set[str], kg_b: str, conc_b: set[str]) -> set[str]:
    """Shared dimension concepts, requiring a dimension-side entity's own concept to be mentioned by the other."""
    if is_dimension_kg(kg_a) and is_dimension_kg(kg_b):
        return set()  # different dimensions are different concepts by construction
    return conc_a & conc_b


def pair_allowed(
    role_a: str,
    role_b: str,
    shared_concepts: set[str],
    toks_a: set[str],
    toks_b: set[str],
    label_a: str,
    label_b: str,
) -> bool:
    """Precision gate for non-structural candidates."""
    if not shared_concepts:
        return False
    if "attribute" in (role_a, role_b) or "measure" in (role_a, role_b):
        return False  # id/name/rollup attributes are intra-dimension plumbing, not shared concepts
    if role_a == "member" or role_b == "member":
        member_label, other_toks = (label_a, toks_b) if role_a == "member" else (label_b, toks_a)
        m_toks = {t for t in _tokenize(member_label) if t not in BOILERPLATE_TOKENS}
        # A level member only links where the other side actually names it (e.g. "..., i.e., Married, Widowed").
        other_role = role_b if role_a == "member" else role_a
        return bool(m_toks) and m_toks <= other_toks and other_role in {"dimension", "hierarchy"}
    return True


def build_cross_kg_links(
    db_path: Path,
    embeddings_path: Path,
    max_per_entity: int = 12,
    max_per_target_kg: int = 5,
    csls_k: int = 10,
) -> dict[str, Any]:
    """Compute cross-KG links and persist `cross_kg_links` + `kg_partitions` tables in SQLite."""
    t0 = time.perf_counter()
    if not db_path.exists():
        raise FileNotFoundError(f"SQLite KG database not found: {db_path}")
    if not embeddings_path.exists():
        raise FileNotFoundError(f"Embeddings file not found: {embeddings_path}")

    data = np.load(str(embeddings_path), allow_pickle=True)
    raw_iris = [str(x) for x in data["iris"].tolist()]
    raw_vecs = data["vectors"].astype(np.float32)
    emb_model = str(data["model"][0]) if "model" in data else "unknown"

    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    try:
        # Load metadata for embedded entities that actually exist in `entities`
        meta: dict[str, tuple[str, str, str, str]] = {}
        for start in range(0, len(raw_iris), 400):
            chunk = raw_iris[start : start + 400]
            ph = ",".join("?" for _ in chunk)
            rows = conn.execute(
                f"SELECT iri, local_name, label, kind, source_file FROM entities WHERE iri IN ({ph})",
                chunk,
            ).fetchall()
            for r in rows:
                meta[r["iri"]] = (r["local_name"], r["label"], r["kind"], r["source_file"])

        keep_indices = [i for i, iri in enumerate(raw_iris) if iri in meta]
        iris = [raw_iris[i] for i in keep_indices]
        vecs = raw_vecs[keep_indices]
        norms = np.linalg.norm(vecs, axis=1, keepdims=True)
        norms[norms == 0] = 1.0
        vecs = vecs / norms

        n_ent = len(iris)
        iri_to_idx = {iri: i for i, iri in enumerate(iris)}
        kgs = [kg_partition_of(iri, meta[iri][3]) for iri in iris]

        # 1. Cross-KG cosine matrix + CSLS (K=10)
        sim = np.clip(vecs @ vecs.T, -1.0, 1.0)
        kg_arr = np.asarray(kgs, dtype=object)
        same_kg = kg_arr[:, None] == kg_arr[None, :]
        sim_x = np.where(same_kg, -1.0, sim)

        k_eff = max(1, min(csls_k, n_ent - 1))
        topk = np.partition(sim_x, -k_eff, axis=1)[:, -k_eff:]
        # Ignore masked -1.0 entries when computing mean neighborhood density
        valid_mask = topk > -0.999
        valid_counts = np.maximum(valid_mask.sum(axis=1), 1)
        r_t = np.where(valid_mask, topk, 0.0).sum(axis=1) / valid_counts
        csls = 2.0 * sim_x - r_t[:, None] - r_t[None, :]
        csls = np.where(same_kg, -2.0, csls)

        # 2. IDF-weighted token Jaccard + char 3-gram Jaccard
        tok_sets: list[set[str]] = []
        ng_sets: list[set[str]] = []
        df: Counter[str] = Counter()
        for iri in iris:
            local_name, label, _kind, _src = meta[iri]
            toks = set(_tokenize(local_name) + _tokenize(label))
            tok_sets.append(toks)
            ng_sets.append(_char_ngrams(f"{local_name} {label}", n=3))
            for t in toks:
                df[t] += 1

        idf: dict[str, float] = {}
        for t, c in df.items():
            weight = 0.25 if t in BOILERPLATE_TOKENS else 1.0
            idf[t] = weight * math.log((n_ent + 1.0) / (c + 1.0)) + 0.5

        def lex_sim(i: int, j: int) -> tuple[float, list[str]]:
            a, b = tok_sets[i], tok_sets[j]
            shared = a & b
            union = a | b
            inter_w = sum(idf[t] for t in shared)
            union_w = sum(idf[t] for t in union) or 1.0
            tok_j = inter_w / union_w
            na, nb = ng_sets[i], ng_sets[j]
            ng_j = len(na & nb) / (len(na | nb) or 1)
            shared_top = sorted(
                (t for t in shared if t not in BOILERPLATE_TOKENS),
                key=lambda t: idf[t],
                reverse=True,
            )[:3]
            return 0.65 * tok_j + 0.35 * ng_j, shared_top

        # 3. Typed roles + concept anchoring (which dimension concept an entity is "about")
        types: dict[str, set[str]] = defaultdict(set)
        for start in range(0, n_ent, 400):
            chunk = iris[start : start + 400]
            ph = ",".join("?" for _ in chunk)
            for row in conn.execute(
                f"SELECT subject, object FROM triples WHERE predicate = ? AND subject IN ({ph})",
                [RDF_TYPE, *chunk],
            ).fetchall():
                types[row["subject"]].add(_local_name(row["object"]))
        roles = [entity_role(iris[i], meta[iris[i]][2], types.get(iris[i], set()), kgs[i]) for i in range(n_ent)]

        concept_index = build_concept_index(
            {k: [meta[iris[i]] for i in range(n_ent) if kgs[i] == k and roles[i] == "level"] for k in set(kgs)}
        )
        concepts: list[set[str]] = []
        for i, iri in enumerate(iris):
            local_name, label, _kind, _src = meta[iri]
            if is_dimension_kg(kgs[i]):
                concepts.append({kgs[i]})
            else:
                concepts.append(detect_concepts(f"{local_name} {label}", concept_index) | detect_concepts(local_name, concept_index))

        # 4. Structural graph: drop vocabulary hubs, collapse blank nodes (QB4OLAP DSD components)
        raw_adj: dict[str, set[tuple[str, str]]] = defaultdict(set)
        frontier = set(iris)
        bnodes_seen: set[str] = set()
        for _hop in range(2):
            nodes = sorted(frontier)
            frontier = set()
            for start in range(0, len(nodes), 400):
                chunk = nodes[start : start + 400]
                ph = ",".join("?" for _ in chunk)
                for sql in (
                    f"SELECT subject, predicate, object FROM triples WHERE is_literal = 0 AND predicate != ? AND subject IN ({ph})",
                    f"SELECT subject, predicate, object FROM triples WHERE is_literal = 0 AND predicate != ? AND object IN ({ph})",
                ):
                    for row in conn.execute(sql, [RDF_TYPE, *chunk]).fetchall():
                        s, p, o = row["subject"], row["predicate"], row["object"]
                        if _local_name(p) in IGNORED_STRUCT_PREDICATES or _is_vocab(o) or _is_vocab(s):
                            continue
                        raw_adj[s].add((o, _local_name(p)))
                        raw_adj[o].add((s, f"inv:{_local_name(p)}"))
                        for node in (s, o):
                            if _is_bnode(node) and node not in bnodes_seen:
                                bnodes_seen.add(node)
                                frontier.add(node)

        iri_set = set(iris)
        neighbors: dict[str, set[str]] = defaultdict(set)
        direct_pred: dict[tuple[str, str], str] = {}
        for u in iris:
            for v, pred in raw_adj.get(u, ()):
                if _is_bnode(v):
                    # u -p-> _:b -q-> w  ==> u ~ w via "p/q"
                    for w, pred2 in raw_adj.get(v, ()):
                        if w == u or _is_bnode(w):
                            continue
                        neighbors[u].add(w)
                        if w in iri_set:
                            direct_pred.setdefault((u, w), f"{pred}/{pred2}")
                    continue
                neighbors[u].add(v)
                if v in iri_set:
                    direct_pred.setdefault((u, v), pred)

        node_degree: Counter[str] = Counter()
        for u in iris:
            for v in neighbors.get(u, ()):
                node_degree[v] += 1

        def struct_sim(i: int, j: int) -> tuple[float, str]:
            u, v = iris[i], iris[j]
            pred_label = direct_pred.get((u, v)) or direct_pred.get((v, u))
            if pred_label is not None:
                return 1.0, f"direct:{pred_label}"
            nu, nv = neighbors.get(u), neighbors.get(v)
            if not nu or not nv:
                return 0.0, ""
            shared = nu & nv
            if not shared:
                return 0.0, ""
            # Adamic-Adar: shared neighbours count less the more entities they touch.
            aa = sum(1.0 / math.log(2.0 + node_degree[w]) for w in shared)
            val = min(0.85, 0.60 * aa)
            return val, f"shared:{len(shared)}"

        # 5. Balanced-dustbin Sinkhorn-Knopp OT per KG pair
        kg_indices: dict[str, list[int]] = defaultdict(list)
        for idx, k in enumerate(kgs):
            kg_indices[k].append(idx)

        kg_names = sorted(kg_indices.keys())
        ot_scores: dict[tuple[int, int], float] = {}
        for a_i in range(len(kg_names)):
            for b_i in range(a_i + 1, len(kg_names)):
                ia = kg_indices[kg_names[a_i]]
                ib = kg_indices[kg_names[b_i]]
                m_a, n_b = len(ia), len(ib)
                sim_ab = sim[np.ix_(ia, ib)]
                lex_ab = np.zeros((m_a, n_b), dtype=np.float64)
                for li, gi in enumerate(ia):
                    for lj, gj in enumerate(ib):
                        if sim_ab[li, lj] >= 0.35:
                            lex_ab[li, lj] = lex_sim(gi, gj)[0]
                affinity = 0.70 * np.clip(sim_ab, 0.0, 1.0) + 0.30 * lex_ab
                p_ab = sinkhorn_with_dustbin(affinity, eps=0.05, dust_val=0.68, n_iters=30)
                rows_hi, cols_hi = np.where(p_ab >= 0.05)
                for li, lj in zip(rows_hi.tolist(), cols_hi.tolist()):
                    val = float(p_ab[li, lj])
                    gi, gj = ia[li], ib[lj]
                    ot_scores[(gi, gj)] = val
                    ot_scores[(gj, gi)] = val

        # 6. Candidate gating, scoring, relation classification, and caps
        link_rows: list[tuple[Any, ...]] = []
        out_counts: Counter[str] = Counter()
        in_counts: Counter[str] = Counter()
        relation_counts: Counter[str] = Counter()

        for i in range(n_ent):
            src_iri = iris[i]
            src_kg = kgs[i]
            candidates: list[tuple[float, int, float, float, float, float, float, str, str, str]] = []

            for j in range(n_ent):
                if same_kg[i, j]:
                    continue
                dst_iri = iris[j]
                is_direct = (src_iri, dst_iri) in direct_pred or (dst_iri, src_iri) in direct_pred
                cos_v = float(sim[i, j])
                if not is_direct and cos_v < 0.45:
                    continue

                shared_concepts = concept_overlap(kgs[i], concepts[i], kgs[j], concepts[j])
                if not is_direct and not pair_allowed(roles[i], roles[j], shared_concepts, tok_sets[i], tok_sets[j], meta[src_iri][1], meta[dst_iri][1]):
                    continue

                csls_v = float(csls[i, j])
                ot_v = ot_scores.get((i, j), 0.0)
                lex_v, shared_toks = lex_sim(i, j)
                st_v, st_ev = struct_sim(i, j)

                csls_norm = max(0.0, min(1.0, (csls_v + 0.12) / 0.40))
                cos_norm = max(0.0, min(1.0, (cos_v - 0.52) / 0.42))
                sem_v = 0.60 * csls_norm + 0.40 * cos_norm
                concept_v = 1.0 if shared_concepts else 0.0
                score = min(
                    1.0,
                    0.36 * sem_v + 0.12 * ot_v + 0.18 * lex_v + 0.22 * st_v + 0.16 * concept_v
                    + (0.20 if is_direct else 0.0),
                )
                if not is_direct and score < 0.30:
                    continue

                if is_direct:
                    relation = "bridge"
                elif {roles[i], roles[j]} <= CONCEPT_ROLES and cos_v >= 0.70:
                    relation = "closeMatch"
                else:
                    relation = "relatedMatch"

                ev_parts: list[str] = []
                if st_ev.startswith("direct:"):
                    ev_parts.append(f"edge:{st_ev[7:]}")
                elif st_ev.startswith("shared:"):
                    ev_parts.append(f"{st_ev[7:]} shared neighbors")
                if shared_concepts:
                    ev_parts.append("concept:" + ",".join(kg_label_of(c) for c in sorted(shared_concepts)))
                if shared_toks:
                    ev_parts.append("tokens:" + ",".join(shared_toks))
                if not ev_parts:
                    ev_parts.append(f"cos={cos_v:.2f}")
                evidence = "; ".join(ev_parts)
                method = _format_method(csls_v, cos_v, ot_v, lex_v, st_v)

                candidates.append((score, j, cos_v, csls_v, ot_v, lex_v, st_v, relation, method, evidence))

            candidates.sort(key=lambda x: (1 if x[7] == "bridge" else 0, x[0]), reverse=True)
            per_kg: Counter[str] = Counter()
            kept_for_src = 0
            for cand in candidates:
                score, j, cos_v, csls_v, ot_v, lex_v, st_v, relation, method, evidence = cand
                dst_kg = kgs[j]
                if per_kg[dst_kg] >= max_per_target_kg:
                    continue
                per_kg[dst_kg] += 1
                kept_for_src += 1
                link_rows.append(
                    (
                        src_iri,
                        iris[j],
                        src_kg,
                        dst_kg,
                        relation,
                        round(score, 4),
                        round(cos_v, 4),
                        round(csls_v, 4),
                        round(ot_v, 4),
                        round(lex_v, 4),
                        round(st_v, 4),
                        method,
                        evidence,
                    )
                )
                out_counts[src_kg] += 1
                in_counts[dst_kg] += 1
                relation_counts[relation] += 1
                if kept_for_src >= max_per_entity:
                    break

        # 7. Aggregate kg_partitions across ALL entities in `entities`
        all_kg_counts: Counter[str] = Counter()
        for row in conn.execute("SELECT iri, source_file FROM entities").fetchall():
            all_kg_counts[kg_partition_of(row["iri"], row["source_file"])] += 1

        emb_kg_counts: Counter[str] = Counter(kgs)
        partition_rows = [
            (
                kg_id,
                kg_label_of(kg_id),
                int(cnt),
                int(emb_kg_counts.get(kg_id, 0)),
                int(out_counts.get(kg_id, 0)),
                int(in_counts.get(kg_id, 0)),
            )
            for kg_id, cnt in sorted(all_kg_counts.items(), key=lambda kv: (-kv[1], kv[0]))
        ]

        # 8. Atomically persist tables + indexes + stats
        with conn:
            conn.execute("DROP TABLE IF EXISTS cross_kg_links")
            conn.execute(
                """
                CREATE TABLE cross_kg_links (
                    source_iri TEXT NOT NULL,
                    target_iri TEXT NOT NULL,
                    source_kg TEXT NOT NULL,
                    target_kg TEXT NOT NULL,
                    relation TEXT NOT NULL,
                    score REAL NOT NULL,
                    cosine REAL NOT NULL,
                    csls REAL NOT NULL,
                    sinkhorn REAL NOT NULL,
                    lexical REAL NOT NULL,
                    structural REAL NOT NULL,
                    method TEXT NOT NULL,
                    evidence TEXT NOT NULL,
                    PRIMARY KEY (source_iri, target_iri)
                )
                """
            )
            conn.executemany(
                """
                INSERT INTO cross_kg_links (
                    source_iri, target_iri, source_kg, target_kg, relation,
                    score, cosine, csls, sinkhorn, lexical, structural, method, evidence
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                link_rows,
            )
            conn.execute(
                "CREATE INDEX idx_cross_kg_source ON cross_kg_links (source_iri, score DESC)"
            )
            conn.execute(
                "CREATE INDEX idx_cross_kg_target ON cross_kg_links (target_iri, score DESC)"
            )
            conn.execute(
                "CREATE INDEX idx_cross_kg_pair ON cross_kg_links (source_kg, target_kg)"
            )

            conn.execute("DROP TABLE IF EXISTS kg_partitions")
            conn.execute(
                """
                CREATE TABLE kg_partitions (
                    kg_id TEXT PRIMARY KEY,
                    label TEXT NOT NULL,
                    entity_count INTEGER NOT NULL,
                    embedded_count INTEGER NOT NULL,
                    outbound_links INTEGER NOT NULL,
                    inbound_links INTEGER NOT NULL
                )
                """
            )
            conn.executemany(
                """
                INSERT INTO kg_partitions (
                    kg_id, label, entity_count, embedded_count, outbound_links, inbound_links
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                partition_rows,
            )

            conn.execute(
                "INSERT OR REPLACE INTO stats (key, value) VALUES (?, ?)",
                ("cross_kg_links_count", str(len(link_rows))),
            )
            conn.execute(
                "INSERT OR REPLACE INTO stats (key, value) VALUES (?, ?)",
                ("kg_partitions_count", str(len(partition_rows))),
            )

        elapsed = round(time.perf_counter() - t0, 2)
        return {
            "embeddings_model": emb_model,
            "embedded_entities": n_ent,
            "partitions_count": len(partition_rows),
            "links_count": len(link_rows),
            "relations": dict(relation_counts),
            "elapsed_seconds": elapsed,
        }
    finally:
        conn.close()
