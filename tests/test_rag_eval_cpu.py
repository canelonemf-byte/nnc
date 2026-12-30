"""Tests unitarios e integración en CPU para el evaluador RAG local.

Autoría: Lázaro López Paz, innovador, El Prat de Llobregat, Barcelona, España
(con asistencia de IA) · ORCID: 0000-0001-8601-1963 · Sin afiliación institucional.
Licencia: MIT.
"""

from __future__ import annotations

from pathlib import Path
import sys

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "ojo_de_dios" / "src"))
from ojo_de_dios.rag_eval_cpu import (
    BM25Index, Document, EntityGraphPPRRetriever, compute_citation_metrics,
    extract_entities, is_degenerate, is_prompt_echo, is_structurally_usable,
    run_benchmark, tokenize,
)


def test_structural_usability_detectors() -> None:
    prompt = (
        "SYSTEM: Responde usando únicamente los fragmentos recuperados y cita cada fuente como [DOC:<id>].\n"
        "QUERY: ¿Qué es C-MAT-001?\n"
        "EXCERPTS:\n[DOC:doc1] contenido\n---\n"
        "INSTRUCTION: Identifica los documentos relevantes y justifica su relevancia con citas [DOC:<id>]."
    )
    good = "El experimento C-MAT-001 evaluó estabilidad fonónica en CPU con MACE-MP-0 [DOC:doc1]."
    echo = "SYSTEM: Responde usando únicamente los fragmentos recuperados y cita cada fuente."
    degen = " ".join(["repeticion constante de texto"] * 12)

    assert is_structurally_usable(good, prompt) is True
    assert is_prompt_echo(echo, prompt) is True
    assert is_structurally_usable(echo, prompt) is False
    assert is_degenerate(degen) is True
    assert is_structurally_usable(degen, prompt) is False
    assert is_structurally_usable("", prompt) is False


def test_citation_precision_and_cgr_exact_formulas() -> None:
    rows = [
        {"usable": True, "retrieved_ids": ["A", "B", "C"], "cited_ids": ["A", "X"], "saturated": False},
        {"usable": False, "retrieved_ids": ["A", "B", "C"], "cited_ids": ["B"], "saturated": True},
        {"usable": True, "retrieved_ids": ["D", "E", "F"], "cited_ids": ["Z"], "saturated": False},
    ]
    usability, cp, cgr, sat = compute_citation_metrics(rows)
    assert abs(usability - (2 / 3)) < 1e-6
    assert abs(cp - (2 / 4)) < 1e-6
    assert abs(cgr - (1 / 3)) < 1e-6
    assert abs(sat - (1 / 3)) < 1e-6


def test_title_anchor_helps_multi_hop_entity_lookup() -> None:
    docs = [
        Document(
            doc_id="overview", rel_path="overview.md", title="Resumen general",
            text="El sistema conecta el protocolo INN-01 con C-MAT-001 para validar estabilidad.",
            excerpt="El sistema conecta el protocolo INN-01 con C-MAT-001 para validar estabilidad.",
            sha256="h1",
            tokens=tuple(tokenize("Resumen general overview El sistema conecta el protocolo INN-01 con C-MAT-001 para validar estabilidad.")),
            entities=tuple(extract_entities("Resumen general INN-01 C-MAT-001")),
            title_entities=tuple(extract_entities("Resumen general")),
        ),
        Document(
            doc_id="INN-01_spec", rel_path="INN-01_spec.md", title="INN-01 Especificación confirmatoria",
            text="Compuerta armónica a 300 K con parámetro sigmaA.",
            excerpt="Compuerta armónica a 300 K con parámetro sigmaA.",
            sha256="h2",
            tokens=tuple(tokenize("INN-01 Especificación confirmatoria Compuerta armónica a 300 K con parámetro sigmaA.")),
            entities=tuple(extract_entities("INN-01 Especificación confirmatoria")),
            title_entities=tuple(extract_entities("INN-01 Especificación confirmatoria")),
        ),
        Document(
            doc_id="noise_doc", rel_path="noise_doc.md", title="Notas varias",
            text="Menciona INN-01 brevemente junto con otros temas de prueba.",
            excerpt="Menciona INN-01 brevemente junto con otros temas de prueba.",
            sha256="h3",
            tokens=tuple(tokenize("Notas varias Menciona INN-01 brevemente junto con otros temas de prueba.")),
            entities=tuple(extract_entities("Notas varias INN-01")),
            title_entities=tuple(extract_entities("Notas varias")),
        ),
    ]
    bm25 = BM25Index(docs)
    ppr_anchored = EntityGraphPPRRetriever(docs, bm25, use_title_anchors=True, use_cooccurrence_edges=False)
    ranked = ppr_anchored.rank("protocolo INN-01 estabilidad")
    top2 = [docs[i].doc_id for i, _ in ranked[:2]]
    assert "INN-01_spec" in top2


def test_end_to_end_benchmark_on_real_repo_corpus() -> None:
    report = run_benchmark(REPO_ROOT, REPO_ROOT / "ojo_de_dios/benchmarks/eval_queries_nnc.json")
    assert report["corpus_doc_count"] >= 10
    assert report["query_count"] == 12
    assert len(report["config_sha256"]) == 64
    modes = {m["mode"]: m for m in report["modes"]}
    assert set(modes.keys()) == {"bm25", "ppr_graph", "ppr_title_anchors", "ppr_title_anchors_cooc"}
    for m in modes.values():
        assert 0.0 <= m["recall_at_1"] <= m["recall_at_3"] <= m["recall_at_5"] <= 1.0
        assert 0.0 <= m["structural_usability_rate"] <= 1.0
        assert 0.0 <= m["citation_precision"] <= 1.0
        assert 0.0 <= m["citation_grounded_response_rate"] <= 1.0
        assert m["peak_ram_mb"] < 500.0
        assert m["citation_grounded_response_rate"] >= 0.8
