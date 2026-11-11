from __future__ import annotations

import math
from pathlib import Path
from typing import Any

from .features import FEATURE_NAMES, feature_vector


def _logit(probability: float) -> float:
    probability = min(max(probability, 1e-6), 1.0 - 1e-6)
    return math.log(probability / (1.0 - probability))


def _sigmoid(value: float) -> float:
    if value >= 0:
        return 1.0 / (1.0 + math.exp(-value))
    exponential = math.exp(value)
    return exponential / (1.0 + exponential)


class ResidualProbabilityModel:
    def __init__(self, artifact_path: str | Path = "data/models/current.joblib") -> None:
        self.artifact_path = Path(artifact_path)
        self.artifact: dict[str, Any] | None = None
        self.error = "model file not found"
        if self.artifact_path.exists():
            self.load()

    @property
    def available(self) -> bool:
        return self.artifact is not None

    @property
    def version(self) -> str | None:
        return None if self.artifact is None else str(self.artifact["version"])

    def load(self) -> None:
        try:
            import joblib

            artifact = joblib.load(self.artifact_path)
            if tuple(artifact["feature_names"]) != FEATURE_NAMES:
                raise ValueError("model feature schema does not match the application")
            self.artifact = artifact
            self.error = ""
        except Exception as exc:
            self.artifact = None
            self.error = str(exc)

    def predict(self, features: dict[str, float]) -> tuple[float | None, dict[str, Any]]:
        if self.artifact is None:
            return None, {"status": "unavailable", "reason": self.error}
        vector = feature_vector(features)
        residual = float(self.artifact["model"].predict([vector])[0])
        raw_probability = _sigmoid(_logit(features["baseline_probability"]) + residual)
        calibrator = self.artifact.get("calibrator")
        probability = float(calibrator.predict([raw_probability])[0]) if calibrator else raw_probability
        return probability, {
            "status": "available",
            "version": self.version,
            "features": dict(zip(FEATURE_NAMES, vector, strict=True)),
            "logit_residual": residual,
            "calibrated": calibrator is not None,
        }
