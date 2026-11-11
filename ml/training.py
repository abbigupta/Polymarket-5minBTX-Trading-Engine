from __future__ import annotations

import json
import math
from datetime import UTC, datetime
from pathlib import Path

import numpy as np

from .evaluation import metrics
from .features import FEATURE_NAMES


def _logit(values: np.ndarray) -> np.ndarray:
    values = np.clip(values, 1e-6, 1.0 - 1e-6)
    return np.log(values / (1.0 - values))


def train(database_path: str, output_path: str) -> dict[str, object]:
    import joblib
    import lightgbm as lgb
    from sklearn.isotonic import IsotonicRegression

    from storage import Database

    database = Database(database_path)
    rows = database.prediction_dataset()
    database.close()
    if len(rows) < 100:
        raise ValueError("at least 100 labeled prediction rows are required")

    markets = []
    for row in rows:
        if row["market_id"] not in markets:
            markets.append(row["market_id"])
    if len(markets) < 5:
        raise ValueError("at least five completed markets are required")
    train_end = max(1, int(len(markets) * 0.6))
    validation_end = max(train_end + 1, int(len(markets) * 0.8))
    groups = {
        "train": set(markets[:train_end]),
        "validation": set(markets[train_end:validation_end]),
        "test": set(markets[validation_end:]),
    }

    def arrays(selected: set[str]) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        subset = [row for row in rows if row["market_id"] in selected]
        x = np.asarray([[float(row[name]) for name in FEATURE_NAMES] for row in subset])
        baseline = np.asarray([float(row["baseline_probability"]) for row in subset])
        labels = np.asarray([float(row["outcome"]) for row in subset])
        return x, baseline, labels

    x_train, baseline_train, y_train = arrays(groups["train"])
    x_validation, baseline_validation, y_validation = arrays(groups["validation"])
    x_test, baseline_test, y_test = arrays(groups["test"])
    smoothed_label = (y_train + 0.01) / 1.02
    residual_target = _logit(smoothed_label) - _logit(baseline_train)

    model = lgb.LGBMRegressor(
        n_estimators=300,
        learning_rate=0.03,
        num_leaves=15,
        max_depth=5,
        subsample=0.8,
        colsample_bytree=0.8,
        random_state=7,
        verbosity=-1,
    )
    model.fit(x_train, residual_target)
    validation_raw = 1.0 / (1.0 + np.exp(-(
        _logit(baseline_validation) + model.predict(x_validation)
    )))
    calibrator = IsotonicRegression(out_of_bounds="clip").fit(validation_raw, y_validation)
    test_raw = 1.0 / (1.0 + np.exp(-(_logit(baseline_test) + model.predict(x_test))))
    test_probability = calibrator.predict(test_raw)
    report = metrics(y_test, test_probability)
    report.update({
        "train_markets": len(groups["train"]),
        "validation_markets": len(groups["validation"]),
        "test_markets": len(groups["test"]),
        "train_rows": len(x_train),
        "test_rows": len(x_test),
    })
    version = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    artifact = {
        "version": version,
        "feature_names": FEATURE_NAMES,
        "model": model,
        "calibrator": calibrator,
        "metrics": report,
        "split_markets": {name: sorted(value) for name, value in groups.items()},
    }
    output = Path(output_path)
    output.parent.mkdir(parents=True, exist_ok=True)
    joblib.dump(artifact, output)
    output.with_suffix(".json").write_text(json.dumps({
        "version": version, "metrics": report, "feature_names": FEATURE_NAMES,
    }, indent=2))
    return {"version": version, "output": str(output), "metrics": report}
