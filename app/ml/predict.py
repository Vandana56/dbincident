from functools import lru_cache
from pathlib import Path

import joblib
import pandas as pd

from ..config import settings
from .features import FEATURES


@lru_cache(maxsize=1)
def _bundle():
    p = Path(settings.breach_model_path)
    return joblib.load(p) if p.exists() else None


def predict_breach(features: dict) -> dict:
    b = _bundle()
    if b is None:  # no trained model yet -> transparent heuristic, clearly labelled
        p = min(0.98, max(0.02, 0.6 * features["pressure_ratio"]))
        return {"probability": round(p, 3), "high_risk": p >= 0.7, "source": "heuristic_fallback"}
    p = float(b["model"].predict_proba(pd.DataFrame([features])[b["features"]])[:, 1][0])
    return {"probability": round(p, 3), "high_risk": p >= b["threshold"], "threshold": round(b["threshold"], 3),
            "source": "xgboost_calibrated"}
