"""Trained severity classifier (TF-IDF text + category + environment + log users -> XGBoost).
Train: python -m app.ml.severity_model     Chronological 80/20 split; compared with the rule baseline."""
import json
from functools import lru_cache
from pathlib import Path

from ..config import settings

SEVS = ["P1", "P2", "P3", "P4"]


def _frame(text, category, environment, users):
    import numpy as np
    import pandas as pd

    return pd.DataFrame([{"text": text, "category": category or "unknown",
                          "environment": (environment or "production").lower(), "log_users": float(np.log1p(users))}])


@lru_cache(maxsize=1)
def _load():
    import joblib

    p = Path(settings.severity_model_path)
    return joblib.load(p) if p.exists() else None


def predict(text, category, environment, users) -> dict | None:
    pipe = _load()
    if pipe is None:
        return None
    proba = pipe.predict_proba(_frame(text, category, environment, users))[0]
    return {"severity": SEVS[int(proba.argmax())], "probabilities": {s: round(float(p), 3) for s, p in zip(SEVS, proba)}}


def main():
    import joblib
    import numpy as np
    from sklearn.compose import ColumnTransformer
    from sklearn.feature_extraction.text import TfidfVectorizer
    from sklearn.metrics import accuracy_score, confusion_matrix, f1_score
    from sklearn.pipeline import Pipeline
    from sklearn.preprocessing import OneHotEncoder
    from xgboost import XGBClassifier

    from ..db import query_df
    from ..severity import rule_severity

    df = query_df("SELECT title, description, category, environment, affected_users, severity, created_at "
                  "FROM incidents WHERE source = 'manual' ORDER BY created_at")
    df["text"] = df.title + ". " + df.description
    df["log_users"] = np.log1p(df.affected_users)
    df["category"] = df.category.fillna("unknown")
    df["environment"] = df.environment.str.lower()
    y = df.severity.map({s: i for i, s in enumerate(SEVS)}).values
    cut = int(len(df) * 0.8)
    assert len(df) >= 100 and set(y[:cut]) == {0, 1, 2, 3}, "Need >=100 incidents covering all of P1-P4"

    cols = ["text", "category", "environment", "log_users"]
    pre = ColumnTransformer([("t", TfidfVectorizer(max_features=300, ngram_range=(1, 2), stop_words="english"), "text"),
                             ("c", OneHotEncoder(handle_unknown="ignore"), ["category", "environment"]),
                             ("n", "passthrough", ["log_users"])])
    pipe = Pipeline([("pre", pre), ("clf", XGBClassifier(objective="multi:softprob", n_estimators=200,
                                                         learning_rate=0.08, max_depth=4, random_state=42))])
    pipe.fit(df[cols][:cut], y[:cut])
    te, yt = df[cut:], y[cut:]
    pred = pipe.predict(te[cols])
    rule_pred = np.array([SEVS.index(rule_severity(r.text, r.environment, int(r.affected_users), r.category)["severity"])
                          for r in te.itertuples()])

    def m(p):
        return {"accuracy": float(accuracy_score(yt, p)), "macro_f1": float(f1_score(yt, p, average="macro")),
                "within_one_level": float((abs(p - yt) <= 1).mean())}
    metrics = {"n_train": cut, "n_test": len(te), "labels": SEVS,
               "xgboost": m(pred), "rule_baseline": m(rule_pred),
               "majority_class_accuracy": float((yt == np.bincount(y[:cut]).argmax()).mean()),
               "confusion_matrix": confusion_matrix(yt, pred, labels=range(4)).tolist()}
    Path(settings.severity_model_path).parent.mkdir(exist_ok=True)
    Path("reports").mkdir(exist_ok=True)
    joblib.dump(pipe, settings.severity_model_path)
    Path("reports/severity_metrics.json").write_text(json.dumps(metrics, indent=2))
    print(json.dumps(metrics, indent=2))


if __name__ == "__main__":
    main()
