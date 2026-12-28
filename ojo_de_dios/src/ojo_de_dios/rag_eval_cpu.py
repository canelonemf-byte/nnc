#!/usr/bin/env python3
"""Evaluador reproducible de RAG local en CPU (Python puro, sin GPU).

Autoría: Lázaro López Paz, innovador, El Prat de Llobregat, Barcelona, España
(con asistencia de IA) · ORCID: 0000-0001-8601-1963 · Sin afiliación institucional.
Licencia del código: MIT (ver LICENSE del repositorio).

Referencias metodológicas (reimplementación limpia desde cero, sin código copiado):
- Awasthi & Khaparde (2026), "Benchmarking Small Language Models for Legal
  Retrieval-Augmented Generation: Structural Validity, Citation Compliance,
  and Inference Efficiency", arXiv:2612.01130v2 (licencia arXiv no exclusiva).
  Métricas: BM25 top-k=3, recorte a 1200 caracteres, usabilidad estructural,
  precisión de citas (CP), tasa de respuestas con cita anclada (CGR),
  saturación de presupuesto de salida (160 tokens) y eficiencia en CPU.
- Azad (2026), "Title Anchors Help, Tested Co-occurrence Edges Do Not:
  A Component Analysis of LLM-Free Entity Graphs on Wikipedia Multi-Hop
  Benchmarks", arXiv:2612.36692v1 (licencia arXiv no exclusiva).
  Ablación: BM25 vs. grafo pasaje-entidad sin LLM con Personalized PageRank
  (PPR), anclas de título y aristas de co-ocurrencia entidad-entidad.
"""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass
import hashlib
import json
import math
from pathlib import Path
import re
import time
import tracemalloc
import unicodedata
from typing import Any, Sequence

EXCLUDED_DIRS = {
    ".git", ".pytest_cache", ".snapshots", ".venv", "venv", "__pycache__", "node_modules",
}

STOPWORDS = {
    "a", "al", "algo", "ante", "as", "asi", "at", "be", "by", "como", "con",
    "cual", "de", "del", "desde", "el", "en", "entre", "es", "esta", "este",
    "estos", "for", "from", "ha", "han", "in", "is", "la", "las", "lo", "los",
    "mas", "no", "o", "of", "on", "or", "para", "pero", "por", "que", "se",
    "sin", "sobre", "su", "sus", "the", "to", "un", "una", "unas", "unos",
    "with", "y",
}

ENTITY_CODE_RE = re.compile(
    r"\b(?:"
    r"C-[A-Z]{2,5}-\d{3}|"
    r"INN-\d{2}|"
    r"ADJ-\d{2}|"
    r"VP-\d{2}|"
    r"NANO-\d{2}|"
    r"MACE-MP-0|"
    r"ABX3|"
    r"H_[a-z]{2,6}|"
    r"H[0-7]|"
    r"E[0-6]|"
    r"AGs-Core|"
    r"ADS-B|"
    r"WGS84|"
    r"OMNISCIENCE|"
    r"Phonopy|"
    r"uMLIP|"
    r"OpenSky|"
    r"Celestrak|"
    r"Vercel|"
    r"NOAA|SWPC|USGS|GIBS|GNSS|NTP|TLE|ENU|ECEF|FANI|LoRa|NNC|DOS|PBR|CORS|HTTP|API|REST"
    r")\b"
)

CITATION_RE = re.compile(r"\[DOC:([^\]]+)\]")


@dataclass(frozen=True)
class Document:
    doc_id: str
    rel_path: str
    title: str
    text: str
    excerpt: str
    sha256: str
    tokens: tuple[str, ...]
    entities: tuple[str, ...]
    title_entities: tuple[str, ...]


@dataclass(frozen=True)
class EvalQuery:
    query_id: str
    question: str
    relevant_docs: tuple[str, ...]
    hop_type: str = "single"


@dataclass(frozen=True)
class EvalConfig:
    top_k: int = 3
    max_excerpt_chars: int = 1200
    max_new_tokens: int = 160
    bm25_k1: float = 1.5
    bm25_b: float = 0.75
    ppr_alpha: float = 0.85
    ppr_iters: int = 20
    ppr_seed_k: int = 5
    title_anchor_weight: float = 3.0
    cooc_edge_weight: float = 1.0
    deduplicate: bool = True


def fold_text(text: str) -> str:
    nfkd = unicodedata.normalize("NFKD", text)
    return "".join(ch for ch in nfkd if not unicodedata.combining(ch))


def tokenize(text: str) -> list[str]:
    folded = fold_text(text).lower()
    raw = re.findall(r"[a-z0-9]+(?:[-_][a-z0-9]+)*", folded)
    return [tok for tok in raw if len(tok) >= 2 and tok not in STOPWORDS]


def extract_entities(text: str) -> list[str]:
    """Extractor ligero de entidades sin LLM (códigos, siglas y términos técnicos)."""
    found: set[str] = set()
    for m in ENTITY_CODE_RE.finditer(text):
        found.add(m.group(0).upper())
    for m in re.finditer(r"\b[A-Z][a-zA-Z0-9]{2,}(?:-[A-Z0-9][a-zA-Z0-9]*)+\b", text):
        found.add(m.group(0).upper())
    return sorted(found)


def extract_title(text: str, fallback: str) -> str:
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("#"):
            cleaned = stripped.lstrip("#").strip()
            if cleaned:
                return cleaned
    return fallback


def load_corpus(
    repo_root: Path,
    max_excerpt_chars: int = 1200,
    deduplicate: bool = True,
) -> tuple[list[Document], int]:
    """Carga archivos .md del repositorio y contabiliza duplicados exactos."""
    docs: list[Document] = []
    seen_hashes: set[str] = set()
    duplicate_count = 0

    for path in sorted(repo_root.rglob("*.md")):
        if any(part in EXCLUDED_DIRS for part in path.parts):
            continue
        if path.name.startswith("EVALUACION_RAG_CPU"):
            continue
        rel_path = path.relative_to(repo_root).as_posix()
        text = path.read_text(encoding="utf-8", errors="ignore")
        if not text.strip():
            continue
        digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
        if digest in seen_hashes:
            duplicate_count += 1
            if deduplicate:
                continue
        seen_hashes.add(digest)

        doc_id = rel_path[:-3] if rel_path.endswith(".md") else rel_path
        title = extract_title(text, path.stem)
        excerpt = text.strip()[:max_excerpt_chars]
        tokens = tuple(tokenize(f"{title} {doc_id} {text}"))
        entities = tuple(extract_entities(f"{title} {doc_id} {text}"))
        title_entities = tuple(extract_entities(f"{title} {doc_id}"))
        docs.append(
            Document(
                doc_id=doc_id,
                rel_path=rel_path,
                title=title,
                text=text,
                excerpt=excerpt,
                sha256=digest,
                tokens=tokens,
                entities=entities,
                title_entities=title_entities,
            )
        )
    return docs, duplicate_count


class BM25Index:
    """Índice Okapi BM25 puro en Python (arXiv:2612.01130 §3.2)."""

    def __init__(self, docs: Sequence[Document], k1: float = 1.5, b: float = 0.75) -> None:
        self.docs = list(docs)
        self.k1 = k1
        self.b = b
        self.n_docs = len(self.docs)
        self.doc_freqs: Counter[str] = Counter()
        self.term_freqs: list[Counter[str]] = []
        self.doc_lens: list[int] = []

        for doc in self.docs:
            tf = Counter(doc.tokens)
            self.term_freqs.append(tf)
            self.doc_lens.append(len(doc.tokens))
            for term in tf:
                self.doc_freqs[term] += 1

        self.avgdl = (sum(self.doc_lens) / self.n_docs) if self.n_docs else 1.0

    def idf(self, term: str) -> float:
        df = self.doc_freqs.get(term, 0)
        return math.log(1.0 + (self.n_docs - df + 0.5) / (df + 0.5))

    def score_all(self, query: str) -> list[tuple[int, float]]:
        q_tokens = tokenize(query)
        scores: list[tuple[int, float]] = []
        for idx in range(self.n_docs):
            tf = self.term_freqs[idx]
            dl = self.doc_lens[idx]
            score = 0.0
            for term in q_tokens:
                f = tf.get(term, 0)
                if f == 0:
                    continue
                denom = f + self.k1 * (1.0 - self.b + self.b * (dl / self.avgdl))
                score += self.idf(term) * (f * (self.k1 + 1.0)) / denom
            scores.append((idx, score))
        scores.sort(key=lambda item: (-item[1], self.docs[item[0]].doc_id))
        return scores


class EntityGraphPPRRetriever:
    """Grafo pasaje-entidad sin LLM con Personalized PageRank (arXiv:2612.36692)."""

    def __init__(
        self,
        docs: Sequence[Document],
        bm25: BM25Index,
        use_title_anchors: bool = True,
        use_cooccurrence_edges: bool = False,
        alpha: float = 0.85,
        iters: int = 20,
        seed_k: int = 5,
        title_anchor_weight: float = 3.0,
        cooc_edge_weight: float = 1.0,
    ) -> None:
        self.docs = list(docs)
        self.bm25 = bm25
        self.use_title_anchors = use_title_anchors
        self.use_cooccurrence_edges = use_cooccurrence_edges
        self.alpha = alpha
        self.iters = iters
        self.seed_k = seed_k

        self.adj: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
        for idx, doc in enumerate(self.docs):
            d_node = f"D:{idx}"
            title_ent_set = set(doc.title_entities)
            for ent in doc.entities:
                e_node = f"E:{ent}"
                weight = title_anchor_weight if (use_title_anchors and ent in title_ent_set) else 1.0
                self.adj[d_node][e_node] += 1.0
                self.adj[e_node][d_node] += weight

            if use_cooccurrence_edges and len(doc.entities) > 1:
                ents = doc.entities[:40]
                for i in range(len(ents)):
                    ei = f"E:{ents[i]}"
                    for j in range(i + 1, len(ents)):
                        ej = f"E:{ents[j]}"
                        self.adj[ei][ej] += cooc_edge_weight
                        self.adj[ej][ei] += cooc_edge_weight

        self.transitions: dict[str, list[tuple[str, float]]] = {}
        for node, nbrs in self.adj.items():
            total = sum(nbrs.values())
            if total > 0.0:
                self.transitions[node] = [(nbr, w / total) for nbr, w in nbrs.items()]

    def rank(self, query: str) -> list[tuple[int, float]]:
        bm25_ranked = self.bm25.score_all(query)
        seeds: dict[str, float] = {}

        top_seeds = [(idx, sc) for idx, sc in bm25_ranked[: self.seed_k] if sc > 0.0]
        total_seed = sum(sc for _, sc in top_seeds)
        if total_seed > 0.0:
            for idx, sc in top_seeds:
                seeds[f"D:{idx}"] = 0.75 * (sc / total_seed)

        q_entities = extract_entities(query)
        valid_q_ents = [e for e in q_entities if f"E:{e}" in self.transitions]
        if valid_q_ents:
            ent_share = (0.25 if total_seed > 0.0 else 1.0) / len(valid_q_ents)
            for e in valid_q_ents:
                seeds[f"E:{e}"] = seeds.get(f"E:{e}", 0.0) + ent_share

        if not seeds:
            return bm25_ranked

        seed_sum = sum(seeds.values())
        personalization = {k: v / seed_sum for k, v in seeds.items()}
        pr = dict(personalization)

        for _ in range(self.iters):
            next_pr: dict[str, float] = {
                node: (1.0 - self.alpha) * weight
                for node, weight in personalization.items()
            }
            for node, score in pr.items():
                nbrs = self.transitions.get(node)
                if not nbrs:
                    for p_node, p_w in personalization.items():
                        next_pr[p_node] = next_pr.get(p_node, 0.0) + self.alpha * score * p_w
                    continue
                for nbr, prob in nbrs:
                    next_pr[nbr] = next_pr.get(nbr, 0.0) + self.alpha * score * prob
            pr = next_pr

        max_bm25 = bm25_ranked[0][1] if bm25_ranked and bm25_ranked[0][1] > 0 else 1.0
        bm25_map = {idx: sc / max_bm25 for idx, sc in bm25_ranked}
        max_ppr = max((pr.get(f"D:{i}", 0.0) for i in range(len(self.docs))), default=1.0) or 1.0

        combined: list[tuple[int, float]] = []
        for idx in range(len(self.docs)):
            ppr_norm = pr.get(f"D:{idx}", 0.0) / max_ppr
            score = 0.65 * ppr_norm + 0.35 * bm25_map.get(idx, 0.0)
            combined.append((idx, score))
        combined.sort(key=lambda item: (-item[1], self.docs[item[0]].doc_id))
        return combined


def build_constrained_prompt(query: str, retrieved: Sequence[Document]) -> str:
    """Construye el prompt acotado según arXiv:2612.01130 §3.3."""
    lines = [
        "SYSTEM: Responde usando únicamente los fragmentos recuperados y cita cada fuente como [DOC:<id>].",
        f"QUERY: {query}",
        "EXCERPTS:",
    ]
    for doc in retrieved:
        lines.append(f"[DOC:{doc.doc_id}] ({doc.title})")
        lines.append(doc.excerpt)
        lines.append("---")
    lines.append("INSTRUCTION: Identifica los documentos relevantes y justifica su relevancia con citas [DOC:<id>].")
    return "\n".join(lines)


def generate_extractive_response(
    query: str,
    retrieved: Sequence[Document],
    max_new_tokens: int = 160,
) -> tuple[str, float, float, int]:
    """Generador extractivo determinista en CPU (línea base sin GPU) con presupuesto de tokens."""
    t0 = time.perf_counter()
    q_tokens = set(tokenize(query))
    scored_sentences: list[tuple[float, str, str]] = []

    for rank_idx, doc in enumerate(retrieved):
        raw_parts = re.split(r"(?<=[.!?])\s+|\n+", doc.excerpt)
        for part in raw_parts:
            sent = re.sub(r"\s+", " ", part).strip(" -*#>")
            if len(sent) < 25:
                continue
            s_tokens = set(tokenize(sent))
            overlap = len(q_tokens & s_tokens)
            score = overlap * 2.0 + (1.0 / (rank_idx + 1))
            scored_sentences.append((score, doc.doc_id, sent))

    scored_sentences.sort(key=lambda item: (-item[0], item[1]))

    ttft_ms = (time.perf_counter() - t0) * 1000.0
    out_words: list[str] = []
    used_docs: set[str] = set()
    for _, doc_id, sent in scored_sentences:
        if doc_id in used_docs and len(used_docs) < min(2, len(retrieved)):
            continue
        snippet = f"{sent} [DOC:{doc_id}]."
        words = snippet.split()
        if len(out_words) + len(words) > max_new_tokens:
            remaining = max_new_tokens - len(out_words)
            if remaining >= 6:
                tag = f"[DOC:{doc_id}]"
                out_words.extend(words[: max(1, remaining - 1)] + [tag])
            break
        out_words.extend(words)
        used_docs.add(doc_id)
        if len(out_words) >= int(max_new_tokens * 0.85):
            break

    if not out_words and retrieved:
        fallback = f"Evidencia recuperada en [DOC:{retrieved[0].doc_id}]."
        out_words = fallback.split()[:max_new_tokens]

    response = " ".join(out_words[:max_new_tokens])
    gen_ms = (time.perf_counter() - t0) * 1000.0
    return response, ttft_ms, gen_ms, len(out_words[:max_new_tokens])


def is_degenerate(text: str) -> bool:
    """Detector automático de degeneración por repetición de 3-gramas (arXiv:2612.01130 §4.3)."""
    words = text.lower().split()
    if len(words) < 6:
        return len(words) == 0
    trigrams = [tuple(words[i : i + 3]) for i in range(len(words) - 2)]
    if not trigrams:
        return False
    unique_ratio = len(set(trigrams)) / len(trigrams)
    return unique_ratio < 0.65


def is_prompt_echo(response: str, prompt: str) -> bool:
    """Detector automático de eco literal de las instrucciones del prompt (arXiv:2612.01130 §4.3)."""
    if not response.strip():
        return True
    markers = (
        "SYSTEM: Responde usando únicamente",
        "INSTRUCTION: Identifica los documentos relevantes",
        "EXCERPTS:",
    )
    if any(m in response for m in markers):
        return True
    r_tokens = set(tokenize(response))
    if not r_tokens:
        return True
    header = "\n".join(prompt.splitlines()[:2] + prompt.splitlines()[-1:])
    h_tokens = set(tokenize(header))
    if not h_tokens:
        return False
    return (len(r_tokens & h_tokens) / len(r_tokens)) > 0.75


def is_structurally_usable(response: str, prompt: str) -> bool:
    return bool(response.strip()) and not is_degenerate(response) and not is_prompt_echo(response, prompt)


def extract_citations(response: str) -> set[str]:
    return {m.group(1).strip() for m in CITATION_RE.finditer(response)}


def compute_citation_metrics(
    per_query_results: Sequence[dict[str, Any]],
) -> tuple[float, float, float, float]:
    """Calcula Usabilidad, CP, CGR y saturación según arXiv:2612.01130 §4.3–4.6."""
    n = len(per_query_results)
    if n == 0:
        return 0.0, 0.0, 0.0, 0.0
    usable_count = 0
    cgr_hits = 0
    total_cited = 0
    total_grounded_citations = 0
    saturated = 0

    for item in per_query_results:
        usable = bool(item["usable"])
        retrieved_set = set(item["retrieved_ids"])
        cited_set = set(item["cited_ids"])
        overlap = len(cited_set & retrieved_set)

        if usable:
            usable_count += 1
        if usable and overlap > 0:
            cgr_hits += 1
        total_cited += len(cited_set)
        total_grounded_citations += overlap
        if item.get("saturated", False):
            saturated += 1

    usability_rate = usable_count / n
    cp = (total_grounded_citations / total_cited) if total_cited > 0 else 0.0
    cgr = cgr_hits / n
    sat_rate = saturated / n
    return usability_rate, cp, cgr, sat_rate


def evaluate_mode(
    mode: str,
    docs: Sequence[Document],
    queries: Sequence[EvalQuery],
    config: EvalConfig,
) -> dict[str, Any]:
    tracemalloc.start()
    t_idx0 = time.perf_counter()
    bm25 = BM25Index(docs, k1=config.bm25_k1, b=config.bm25_b)

    if mode == "bm25":
        rank_fn = bm25.score_all
    elif mode == "ppr_graph":
        retriever = EntityGraphPPRRetriever(
            docs, bm25,
            use_title_anchors=False,
            use_cooccurrence_edges=False,
            alpha=config.ppr_alpha,
            iters=config.ppr_iters,
            seed_k=config.ppr_seed_k,
        )
        rank_fn = retriever.rank
    elif mode == "ppr_title_anchors":
        retriever = EntityGraphPPRRetriever(
            docs, bm25,
            use_title_anchors=True,
            use_cooccurrence_edges=False,
            alpha=config.ppr_alpha,
            iters=config.ppr_iters,
            seed_k=config.ppr_seed_k,
            title_anchor_weight=config.title_anchor_weight,
        )
        rank_fn = retriever.rank
    elif mode == "ppr_title_anchors_cooc":
        retriever = EntityGraphPPRRetriever(
            docs, bm25,
            use_title_anchors=True,
            use_cooccurrence_edges=True,
            alpha=config.ppr_alpha,
            iters=config.ppr_iters,
            seed_k=config.ppr_seed_k,
            title_anchor_weight=config.title_anchor_weight,
            cooc_edge_weight=config.cooc_edge_weight,
        )
        rank_fn = retriever.rank
    else:
        raise ValueError(f"Modo desconocido: {mode}")

    index_time_ms = (time.perf_counter() - t_idx0) * 1000.0

    r1_list: list[float] = []
    r3_list: list[float] = []
    r5_list: list[float] = []
    mrr_list: list[float] = []
    query_latencies_ms: list[float] = []
    prompt_tokens_list: list[int] = []
    gen_tokens_list: list[int] = []
    ttft_list: list[float] = []
    e2e_list: list[float] = []
    tps_list: list[float] = []
    per_query: list[dict[str, Any]] = []

    for q in queries:
        t_q0 = time.perf_counter()
        ranked = rank_fn(q.question)
        q_lat_ms = (time.perf_counter() - t_q0) * 1000.0
        query_latencies_ms.append(q_lat_ms)

        ranked_ids = [docs[idx].doc_id for idx, _ in ranked]
        rel = set(q.relevant_docs)

        r1 = len(rel & set(ranked_ids[:1])) / len(rel) if rel else 0.0
        r3 = len(rel & set(ranked_ids[:3])) / len(rel) if rel else 0.0
        r5 = len(rel & set(ranked_ids[:5])) / len(rel) if rel else 0.0
        rr = 0.0
        for pos, did in enumerate(ranked_ids, start=1):
            if did in rel:
                rr = 1.0 / pos
                break

        r1_list.append(r1)
        r3_list.append(r3)
        r5_list.append(r5)
        mrr_list.append(rr)

        top_docs = [docs[idx] for idx, _ in ranked[: config.top_k]]
        prompt = build_constrained_prompt(q.question, top_docs)
        prompt_toks = len(prompt.split())
        response, ttft_ms, gen_ms, gen_toks = generate_extractive_response(
            q.question, top_docs, max_new_tokens=config.max_new_tokens
        )
        e2e_ms = q_lat_ms + gen_ms
        tps = (gen_toks / (gen_ms / 1000.0)) if gen_ms > 0 else 0.0

        usable = is_structurally_usable(response, prompt)
        cited_ids = sorted(extract_citations(response))
        retrieved_ids = [d.doc_id for d in top_docs]
        saturated = gen_toks >= config.max_new_tokens

        prompt_tokens_list.append(prompt_toks)
        gen_tokens_list.append(gen_toks)
        ttft_list.append(ttft_ms)
        e2e_list.append(e2e_ms)
        tps_list.append(tps)

        per_query.append(
            {
                "query_id": q.query_id,
                "hop_type": q.hop_type,
                "recall_at_1": round(r1, 4),
                "recall_at_3": round(r3, 4),
                "recall_at_5": round(r5, 4),
                "rr": round(rr, 4),
                "retrieved_ids": retrieved_ids,
                "cited_ids": cited_ids,
                "usable": usable,
                "saturated": saturated,
                "query_latency_ms": round(q_lat_ms, 3),
                "e2e_latency_ms": round(e2e_ms, 3),
            }
        )

    _, peak_bytes = tracemalloc.get_traced_memory()
    tracemalloc.stop()

    usability, cp, cgr, sat_rate = compute_citation_metrics(per_query)
    sorted_lat = sorted(query_latencies_ms)
    p95_idx = min(len(sorted_lat) - 1, int(math.ceil(0.95 * len(sorted_lat))) - 1) if sorted_lat else 0
    n_q = max(1, len(queries))

    return {
        "mode": mode,
        "recall_at_1": round(sum(r1_list) / n_q, 4),
        "recall_at_3": round(sum(r3_list) / n_q, 4),
        "recall_at_5": round(sum(r5_list) / n_q, 4),
        "mrr": round(sum(mrr_list) / n_q, 4),
        "structural_usability_rate": round(usability, 4),
        "citation_precision": round(cp, 4),
        "citation_grounded_response_rate": round(cgr, 4),
        "output_budget_saturation_rate": round(sat_rate, 4),
        "index_time_ms": round(index_time_ms, 3),
        "mean_query_latency_ms": round(sum(query_latencies_ms) / n_q, 3),
        "p95_query_latency_ms": round(sorted_lat[p95_idx] if sorted_lat else 0.0, 3),
        "mean_prompt_tokens": round(sum(prompt_tokens_list) / n_q, 1),
        "mean_generated_tokens": round(sum(gen_tokens_list) / n_q, 1),
        "mean_ttft_ms": round(sum(ttft_list) / n_q, 3),
        "mean_e2e_latency_ms": round(sum(e2e_list) / n_q, 3),
        "mean_tokens_per_s": round(sum(tps_list) / n_q, 1),
        "peak_ram_mb": round(peak_bytes / (1024 * 1024), 3),
        "per_query": per_query,
    }


def load_queries(path: Path) -> list[EvalQuery]:
    data = json.loads(path.read_text(encoding="utf-8"))
    return [
        EvalQuery(
            query_id=row["query_id"],
            question=row["question"],
            relevant_docs=tuple(row["relevant_docs"]),
            hop_type=row.get("hop_type", "single"),
        )
        for row in data["queries"]
    ]


def run_benchmark(
    repo_root: Path,
    queries_path: Path,
    config: EvalConfig | None = None,
) -> dict[str, Any]:
    cfg = config or EvalConfig()
    docs, dup_count = load_corpus(
        repo_root,
        max_excerpt_chars=cfg.max_excerpt_chars,
        deduplicate=cfg.deduplicate,
    )
    queries = load_queries(queries_path)

    manifest = {
        "config": asdict(cfg),
        "docs": [(d.doc_id, d.sha256) for d in docs],
        "queries": [asdict(q) for q in queries],
    }
    config_sha256 = hashlib.sha256(
        json.dumps(manifest, sort_keys=True, ensure_ascii=False).encode("utf-8")
    ).hexdigest()

    modes = ["bm25", "ppr_graph", "ppr_title_anchors", "ppr_title_anchors_cooc"]
    results = [evaluate_mode(m, docs, queries, cfg) for m in modes]

    return {
        "repo": repo_root.name,
        "corpus_doc_count": len(docs),
        "duplicate_doc_count": dup_count,
        "query_count": len(queries),
        "config": asdict(cfg),
        "config_sha256": config_sha256,
        "modes": results,
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Evaluador reproducible de RAG local en CPU.")
    parser.add_argument("--repo-root", type=Path, required=True)
    parser.add_argument("--queries", type=Path, required=True)
    parser.add_argument("--output-json", type=Path, default=None)
    args = parser.parse_args(argv)

    report = run_benchmark(args.repo_root.resolve(), args.queries.resolve())
    if args.output_json:
        args.output_json.parent.mkdir(parents=True, exist_ok=True)
        args.output_json.write_text(
            json.dumps(report, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
    else:
        print(json.dumps(report, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
