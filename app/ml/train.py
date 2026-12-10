"""Train + calibrate + evaluate the SLA-breach XGBoost classifier.  Run: python -m app.ml.train
Time-ordered split: train 60% | calibration 20% | test 20% (test is strictly the most recent)."""
import json
from pathlib import Path

import joblib
import matplotlib
import numpy as np
from sklearn.calibration import CalibratedClassifierCV, calibration_curve
from sklearn.frozen import FrozenEstimator
from sklearn.metrics import (average_precision_score, brier_score_loss, log_loss,
                             precision_recall_curve)
from xgboost import XGBClassifier

from ..config import settings
from ..db import query_df
from .features import FEATURES, build_training_frame

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402


def ece(y, p, bins=10):
    frac, mean = calibration_curve(y, p, n_bins=bins, strategy="quantile")
    return float(np.mean(np.abs(frac - mean)))


def pick_threshold(y, p, min_precision=0.8):
    prec, rec, thr = precision_recall_curve(y, p)
    ok = [(r, t) for pr, r, t in zip(prec[:-1], rec[:-1], thr) if pr >= min_precision]
    return float(max(ok)[1]) if ok else 0.5


def report(name, y, p):
    return {f"{name}_avg_precision": float(average_precision_score(y, p)),
            f"{name}_brier": float(brier_score_loss(y, p)),
            f"{name}_log_loss": float(log_loss(y, np.clip(p, 1e-6, 1 - 1e-6))),
            f"{name}_ece": ece(y, p)}


def main():
    inc = query_df("""SELECT id, category, severity, environment, affected_users, team_id,
                      initial_assignee_id, created_at, resolved_at, sla_deadline FROM incidents WHERE source <> 'simulation'""")
    ev = query_df("SELECT incident_id, event_type, at FROM incident_events")
    df = build_training_frame(inc, ev).sort_values("T").reset_index(drop=True)
    n = len(df)
    assert n >= 100, "Need >= 100 resolved incidents (run scripts/seed_data.py for demo data)"
    tr, ca, te = df[: int(n * .6)], df[int(n * .6): int(n * .8)], df[int(n * .8):]

    model = XGBClassifier(n_estimators=300, learning_rate=0.05, max_depth=4, subsample=0.8,
                          colsample_bytree=0.8, eval_metric="aucpr", random_state=42)
    model.fit(tr[FEATURES], tr.label)
    cal = CalibratedClassifierCV(FrozenEstimator(model), method="isotonic" if len(ca) >= 1000 else "sigmoid")
    cal.fit(ca[FEATURES], ca.label)

    p_raw, p_cal = model.predict_proba(te[FEATURES])[:, 1], cal.predict_proba(te[FEATURES])[:, 1]
    thr = pick_threshold(ca.label, cal.predict_proba(ca[FEATURES])[:, 1])  # chosen on calibration set
    pred = p_cal >= thr
    imp = dict(zip(FEATURES, map(float, model.feature_importances_)))
    metrics = {"feature_importance": dict(sorted(imp.items(), key=lambda kv: -kv[1])), "n_train": len(tr), "n_calib": len(ca), "n_test": len(te),
               "test_prevalence": float(te.label.mean()), "threshold": thr,
               "test_precision_at_thr": float((te.label[pred] == 1).mean()) if pred.any() else None,
               "test_recall_at_thr": float(pred[te.label.values == 1].mean()) if te.label.sum() else None,
               **report("raw", te.label, p_raw), **report("calibrated", te.label, p_cal)}

    Path("reports").mkdir(exist_ok=True)
    fig, ax = plt.subplots(1, 2, figsize=(10, 4))
    for name, p in (("raw", p_raw), ("calibrated", p_cal)):
        pr, rc, _ = precision_recall_curve(te.label, p)
        ax[0].plot(rc, pr, label=f"{name} (AP={average_precision_score(te.label, p):.2f})")
        f, m = calibration_curve(te.label, p, n_bins=8, strategy="quantile")
        ax[1].plot(m, f, marker="o", label=name)
    ax[0].axhline(te.label.mean(), ls=":", c="gray", label="prevalence")
    ax[0].set(xlabel="Recall", ylabel="Precision", title="Precision-Recall (test)")
    ax[1].plot([0, 1], [0, 1], ls="--", c="gray")
    ax[1].set(xlabel="Mean predicted probability", ylabel="Observed breach rate", title="Calibration (test)")
    ax[0].legend(); ax[1].legend(); fig.tight_layout(); fig.savefig("reports/sla_breach_eval.png", dpi=120)

    Path(settings.breach_model_path).parent.mkdir(exist_ok=True)
    joblib.dump({"model": cal, "threshold": thr, "features": FEATURES, "metrics": metrics}, settings.breach_model_path)
    Path("reports/sla_breach_metrics.json").write_text(json.dumps(metrics, indent=2))
    print(json.dumps(metrics, indent=2))


if __name__ == "__main__":
    main()
