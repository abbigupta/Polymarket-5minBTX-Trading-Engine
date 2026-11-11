from __future__ import annotations

import math

import numpy as np


def metrics(labels: np.ndarray, probabilities: np.ndarray, bins: int = 10) -> dict[str, float]:
    probabilities = np.clip(probabilities, 1e-9, 1.0 - 1e-9)
    brier = float(np.mean((probabilities - labels) ** 2))
    log_loss = float(-np.mean(labels * np.log(probabilities) + (1 - labels) * np.log(1 - probabilities)))
    edges = np.linspace(0.0, 1.0, bins + 1)
    calibration_error = 0.0
    for low, high in zip(edges[:-1], edges[1:], strict=True):
        selected = (probabilities >= low) & (probabilities < high)
        if selected.any():
            calibration_error += float(selected.mean()) * abs(
                float(probabilities[selected].mean() - labels[selected].mean())
            )
    return {"brier_score": brier, "log_loss": log_loss, "calibration_error": calibration_error}
