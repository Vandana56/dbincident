"""Evaluate similar-incident retrieval and compare embedding models / chunk sizes (incl. multilingual).

  python -m scripts.eval_retrieval \
     --models sentence-transformers/all-MiniLM-L6-v2,sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2 \
     --chunk-sizes 200,800 [--pairs my_pairs.csv]

Protocol: chronological split. First 80% of resolved incidents form the index; queries are the title+description of
held-out later incidents (no resolution text) and cross-lingual queries below. An index incident is "relevant" when it
has the same category. For real-world quality, supply --pairs (CSV: query,relevant_incident_ids "12;40;77") labelled by
your engineers: category match is only a proxy. Metrics: hit@k, precision@k, MRR."""
import argparse
import json
from pathlib import Path

import numpy as np

MULTI = [  # (language, query, category)
    ("es", "Interbloqueo en la base de datos, sesiones bloqueadas esperando bloqueos", "deadlock"),
    ("de", "Deadlock in der Datenbank, Sitzungen warten auf Sperren", "deadlock"),
    ("fr", "Interblocage dans la base de données, sessions bloquées par des verrous", "deadlock"),
    ("es", "Demasiadas conexiones a la base de datos, el pool de conexiones está agotado", "connection_exhaustion"),
    ("de", "Zu viele Datenbankverbindungen, der Verbindungspool ist erschöpft", "connection_exhaustion"),
    ("fr", "Trop de connexions à la base de données, le pool de connexions est saturé", "connection_exhaustion"),
    ("es", "Consultas muy lentas y CPU alta en la base de datos, falta un índice", "slow_query"),
    ("de", "Sehr langsame Abfragen und hohe CPU-Last auf der Datenbank, Index fehlt", "slow_query"),
    ("fr", "Requêtes très lentes et CPU élevé sur la base de données, index manquant", "slow_query"),
    ("es", "La réplica va retrasada respecto al primario, retraso de replicación", "replication_lag"),
    ("de", "Das Replikat hinkt dem Primärsystem hinterher, Replikationsverzögerung", "replication_lag"),
    ("fr", "Le réplica est en retard sur le primaire, décalage de réplication", "replication_lag"),
    ("es", "Disco lleno en el servidor de base de datos, no queda espacio", "storage_full"),
    ("de", "Datenbank-Festplatte voll, kein Speicherplatz mehr verfügbar", "storage_full"),
    ("fr", "Disque plein sur le serveur de base de données, plus d'espace disponible", "storage_full"),
    ("es", "Falló la copia de seguridad nocturna de la base de datos", "backup_failure"),
    ("de", "Die nächtliche Datenbanksicherung ist fehlgeschlagen", "backup_failure"),
    ("fr", "La sauvegarde nocturne de la base de données a échoué", "backup_failure"),
    ("es", "Errores de suma de verificación y páginas inválidas, corrupción de datos", "corruption"),
    ("de", "Prüfsummenfehler und ungültige Seiten, Datenkorruption", "corruption"),
    ("fr", "Erreurs de somme de contrôle et pages invalides, corruption de données", "corruption"),
    ("es", "La base de datos está caída y no se puede conectar, la conmutación falló", "availability"),
    ("de", "Datenbank ausgefallen, keine Verbindung möglich, Failover fehlgeschlagen", "availability"),
    ("fr", "Base de données hors service, connexion impossible, le basculement a échoué", "availability"),
]


def rank_metrics(ranked: list[int], relevant: set[int], k: int) -> tuple[float, float, float]:
    top = ranked[:k]
    hits = [i in relevant for i in top]
    rr = next((1 / (n + 1) for n, h in enumerate(hits) if h), 0.0)
    return float(any(hits)), sum(hits) / k, rr


def evaluate(model_name, chunk_size, inc, query_sets, k):
    from sentence_transformers import SentenceTransformer
    from langchain_text_splitters import RecursiveCharacterTextSplitter
    from transformers import AutoTokenizer

    model = SentenceTransformer(model_name)
    tok = AutoTokenizer.from_pretrained(model_name)
    splitter = RecursiveCharacterTextSplitter.from_huggingface_tokenizer(
        tok, chunk_size=chunk_size, chunk_overlap=max(1, int(chunk_size * 0.15)))
    texts, owners = [], []
    for r in inc.itertuples():
        for ch in splitter.split_text(f"Title: {r.title}\nDescription: {r.description}\nResolution: {r.resolution_notes}"):
            texts.append(ch); owners.append(int(r.id))
    C = model.encode(texts, normalize_embeddings=True, batch_size=64)
    owners = np.array(owners)
    rows = []
    for set_name, queries in query_sets.items():
        if not queries:
            continue
        Q = model.encode([q for q, _ in queries], normalize_embeddings=True, batch_size=64)
        sims = Q @ C.T
        agg = [[], [], []]
        for qi, (_, relevant) in enumerate(queries):
            best = {}
            for ci in np.argsort(-sims[qi])[: k * 20]:  # best chunk per incident
                best.setdefault(int(owners[ci]), sims[qi, ci])
            ranked = sorted(best, key=best.get, reverse=True)
            for a, v in zip(agg, rank_metrics(ranked, relevant, k)):
                a.append(v)
        rows.append({"model": model_name.split("/")[-1], "chunk_size": chunk_size, "query_set": set_name,
                     "n_queries": len(queries), "max_seq_tokens": model.max_seq_length,
                     f"hit@{k}": round(float(np.mean(agg[0])), 3), f"precision@{k}": round(float(np.mean(agg[1])), 3),
                     "mrr": round(float(np.mean(agg[2])), 3)})
    return rows


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--models", default="sentence-transformers/all-MiniLM-L6-v2")
    ap.add_argument("--chunk-sizes", default="200,800")
    ap.add_argument("--pairs")
    ap.add_argument("--k", type=int, default=5)
    ap.add_argument("--max-queries", type=int, default=150)
    a = ap.parse_args()

    from app.db import query_df

    df = query_df("SELECT id,title,description,resolution_notes,category,created_at FROM incidents "
                  "WHERE resolved_at IS NOT NULL ORDER BY created_at")
    cut = int(len(df) * 0.8)
    inc, held = df[:cut], df[cut:].head(a.max_queries)
    by_cat = inc.groupby("category").id.apply(lambda s: set(map(int, s))).to_dict()
    sets = {"same-language (held-out incidents)": [(f"{r.title}. {r.description}", by_cat.get(r.category, set()))
                                                   for r in held.itertuples()]}
    for lang in ("es", "de", "fr"):
        sets[f"cross-lingual {lang}"] = [(q, by_cat.get(c, set())) for l, q, c in MULTI if l == lang]
    if a.pairs:
        import csv
        sets["labelled pairs"] = [(r["query"], {int(x) for x in r["relevant_incident_ids"].split(";") if x})
                                  for r in csv.DictReader(open(a.pairs, encoding="utf-8"))]
    rows = []
    for m in a.models.split(","):
        for cs in map(int, a.chunk_sizes.split(",")):
            rows += evaluate(m.strip(), cs, inc, sets, a.k)
    Path("reports").mkdir(exist_ok=True)
    Path("reports/retrieval_eval.json").write_text(json.dumps(rows, indent=2))
    for r in rows:
        print(r)


if __name__ == "__main__":
    main()
