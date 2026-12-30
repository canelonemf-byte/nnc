# Evaluación reproducible de RAG local en CPU — NNC / Ojo de Dios

**Autoría:** Lázaro López Paz, innovador, El Prat de Llobregat, Barcelona, España (con asistencia de IA) · **ORCID:** [0000-0001-8601-1963](https://orcid.org/0000-0001-8601-1963) · Sin afiliación institucional.  
**Licencias:** Documento bajo **CC BY 4.0** · Código del evaluador bajo **MIT**.  
**Fecha de ejecución:** 29 de diciembre de 2026 (entorno CPU sin GPU, 8 núcleos, ~15,6 GB RAM, Python 3.13).

## 1. Marco metodológico y citas

Esta evaluación reimplementa desde cero en Python puro (sin dependencias de GPU ni código copiado) el protocolo de evaluación y la ablación de recuperación de dos trabajos verificados:

1. **Awasthi & Khaparde (2026)**, *Benchmarking Small Language Models for Legal Retrieval-Augmented Generation: Structural Validity, Citation Compliance, and Inference Efficiency*, [arXiv:2612.01130v2](https://arxiv.org/abs/2612.01130) (licencia de distribución no exclusiva de arXiv, `nonexclusive-distrib/1.0`).
   - Recuperador base BM25 fijo (`top_k = 3`, recorte de fragmentos a `1200` caracteres) para aislar la recuperación de la generación.
   - Métricas: **Usabilidad estructural** (salida no vacía, sin degeneración por repetición de 3-gramas ni eco literal del prompt), **Precisión de citas (CP)**, **Tasa de respuestas con cita anclada (CGR)**, **Saturación de presupuesto de salida** (límite de `160` tokens) y **eficiencia de inferencia en CPU**.
   - Nota del paper: CP y CGR miden correspondencia de identificadores entre citas y documentos recuperados, no verificación semántica profunda.
2. **Azad (2026)**, *Title Anchors Help, Tested Co-occurrence Edges Do Not: A Component Analysis of LLM-Free Entity Graphs on Wikipedia Multi-Hop Benchmarks*, [arXiv:2612.36692v1](https://arxiv.org/abs/2612.36692) (licencia de distribución no exclusiva de arXiv, `nonexclusive-distrib/1.0`).
   - Ablación controlada sobre grafo pasaje–entidad sin LLM recorrido con Personalized PageRank (PPR, `alpha = 0.85`, `20` iteraciones): **BM25** vs. **PPR sin anclas** vs. **PPR con anclas de título (sin co-ocurrencia)** vs. **PPR con anclas de título + aristas de co-ocurrencia**.
   - Deduplicación por SHA-256 del corpus antes de indexar (el paper demuestra que los documentos duplicados degradan drásticamente el control de FDR en co-ocurrencia).

## 2. Corpus y reproducibilidad

- **Documentos únicos indexados (`.md`):** 13
- **Duplicados exactos detectados y excluidos (SHA-256):** 3
- **Consultas evaluadas (single-hop y multi-hop):** 12
- **Hash criptográfico de configuración y corpus (`config_sha256`):** `afb1610de61c5804089438ae76ee78bf73ab049750b446bfebbbd12eaaa9c059`

## 3. Resultados reales medidos en CPU

| Modo | Recall@1 | Recall@3 | Recall@5 | MRR | Usab. | CP | CGR | Sat. | Lat. media (ms) | Lat. p95 (ms) | Pico RAM (MB) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `bm25` | 0.7917 | 1.0000 | 1.0000 | 0.9167 | 1.00 | 1.00 | 1.00 | 0.00 | 0.171 | 0.243 | 0.196 |
| `ppr_graph` | 0.7917 | 0.9583 | 1.0000 | 0.9028 | 1.00 | 1.00 | 1.00 | 0.00 | 6.414 | 7.255 | 0.245 |
| `ppr_title_anchors` | 0.7917 | 0.9583 | 1.0000 | 0.9028 | 1.00 | 1.00 | 1.00 | 0.00 | 6.316 | 6.997 | 0.223 |
| `ppr_title_anchors_cooc` | 0.7917 | 0.9583 | 1.0000 | 0.9167 | 1.00 | 1.00 | 1.00 | 0.08 | 26.309 | 28.840 | 0.485 |

## 4. Hallazgos clave para NNC / Ojo de Dios

- **BM25 puro es el recuperador óptimo en este corpus técnico heterogéneo**: alcanza **Recall@1 = 0.7917**, **Recall@3 = 1.0000**, **Recall@5 = 1.0000**, **MRR = 0.9167**, con **Usabilidad = 1.00**, **CP = 1.00**, **CGR = 1.00**, **Saturación = 0.00**, latencia media de **0,171 ms/consulta** y solo **0,196 MB** de RAM pico en CPU.
- **Efecto de transferencia en corpus no titulados por entidad (`arXiv:2612.36692`)**: al activar la caminata PPR (`ppr_graph` o `ppr_title_anchors`), Recall@3 desciende ligeramente de **1.0000 a 0.9583** (−4,17 pts) con ~37× más latencia (6,32 ms vs. 0,17 ms). Esto coincide con la prueba de transferencia del paper (en documentos que no están titulados por entidades, BM25 supera a la caminata de grafo).
- **Aristas de co-ocurrencia descartadas**: `ppr_title_anchors_cooc` no mejora Recall@3 (0.9583), multiplica la latencia **4,17×** frente a `ppr_title_anchors` (26,31 ms vs. 6,32 ms), duplica la RAM (0,485 MB vs. 0,223 MB) y eleva la saturación de salida a 0,08.
- **Duplicados detectados**: se excluyeron **3 documentos duplicados exactos** por SHA-256 (subárbol espejado `nnc_system/`).
- **Nota sobre el PR #5 (abierto desde 2026-12-20)**: el elemento #5 de `canelonemf-byte/nnc` es el Pull Request #5 (*Ojo de Dios: sensibilidad cinemática, H2 multi-satélite y automatización resiliente*). Sus checks de CI (`py_compile` y `pytest_ojo_de_dios`) pasaron en verde, pero tiene estado `CONFLICTING / DIRTY` por un conflicto único al final de `ojo_de_dios/src/ojo_de_dios/api.py` (tras cambios posteriores en `master`). Para cerrarlo y fusionarlo hace falta rebasing/merge sobre `master` resolviendo ese bloque de `api.py` y re-ejecutar CI.

## 4. Cómo reproducir

Ejecutar el evaluador en CPU (Python 3.11+, sin GPU ni dependencias externas) y la suite de tests con `pytest`.
