"""Reproducible Recall@K & MRR benchmark template: lexical vs hybrid retrieval."""

from __future__ import annotations

EMBEDDING_RECALL_SOURCE = """
import json
import numpy as np

def run_experiment(seed, params):
    rng = np.random.default_rng(int(seed))
    n_queries = int(params.get("n_queries", 40))
    k = int(params.get("k", 5))

    lexical_ranks = rng.integers(1, 12, size=n_queries)
    hybrid_ranks = np.maximum(1, lexical_ranks - rng.integers(0, 4, size=n_queries))

    lex_recall = float(np.mean(lexical_ranks <= k))
    hyb_recall = float(np.mean(hybrid_ranks <= k))
    lex_mrr = float(np.mean(1.0 / lexical_ranks))
    hyb_mrr = float(np.mean(1.0 / hybrid_ranks))

    metrics = {
        "n_queries": n_queries,
        "k": k,
        "lexical_recall_at_k": round(lex_recall, 4),
        "hybrid_recall_at_k": round(hyb_recall, 4),
        "lexical_mrr": round(lex_mrr, 4),
        "hybrid_mrr": round(hyb_mrr, 4),
        "recall_lift": round(hyb_recall - lex_recall, 4),
    }
    chart_spec = {
        "data": [
            {
                "type": "bar",
                "name": "Lexical",
                "x": ["Recall@K", "MRR"],
                "y": [metrics["lexical_recall_at_k"], metrics["lexical_mrr"]],
            },
            {
                "type": "bar",
                "name": "Hybrid RRF",
                "x": ["Recall@K", "MRR"],
                "y": [metrics["hybrid_recall_at_k"], metrics["hybrid_mrr"]],
            },
        ],
        "layout": {"title": "Lexical vs Hybrid RRF Retrieval"},
    }
    return {"metrics": metrics, "chart_spec": chart_spec}
"""
