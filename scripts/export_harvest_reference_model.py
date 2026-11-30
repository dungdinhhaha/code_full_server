"""Export the repo's Ridge harvest model as safe JSON (no pickle at runtime).

Usage:
  python scripts/export_harvest_reference_model.py <path-to-melon_harvest_dataset.csv>

The reference generator creates generated/simulated rows. Do not use its published
metrics as expected accuracy for real SMIOT harvests.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pandas as pd
from sklearn.linear_model import Ridge
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import StandardScaler


FEATURES = [
    "days_since_fruit_set", "cumulative_gdd", "daily_gdd", "mean_air_temp",
    "temp_amplitude", "mean_air_hum", "mean_soil_temp", "mean_soil_hum",
    "rolling_3d_temp", "rolling_7d_temp", "rolling_3d_gdd", "rolling_7d_gdd",
    "rolling_7d_hum",
]
TARGET = "target_days_to_harvest"
OUTPUT = Path(__file__).resolve().parents[1] / "service" / "models" / "harvest_ridge_reference.json"


def main() -> int:
    if len(sys.argv) != 2:
        print("Usage: python scripts/export_harvest_reference_model.py <dataset.csv>", file=sys.stderr)
        return 2
    path = Path(sys.argv[1])
    frame = pd.read_csv(path).dropna(subset=[TARGET, *FEATURES]).reset_index(drop=True)
    if "crop_cycle_id" not in frame or frame.empty:
        raise SystemExit("Dataset must contain crop_cycle_id and usable labeled rows.")

    cycles = sorted(frame["crop_cycle_id"].astype(str).unique())
    test_count = max(1, int(len(cycles) * 0.3))
    held_out = set(cycles[-test_count:])
    train = frame[~frame["crop_cycle_id"].astype(str).isin(held_out)]
    if train["crop_cycle_id"].nunique() < 2:
        raise SystemExit("Need at least 3 distinct crop cycles for the grouped reference split.")

    estimator = Pipeline([
        ("scaler", StandardScaler()),
        ("regressor", Ridge(alpha=10.0)),
    ])
    estimator.fit(train[FEATURES].values, train[TARGET].values)
    scaler = estimator.named_steps["scaler"]
    regressor = estimator.named_steps["regressor"]
    payload = {
        "model_name": "Ridge reference model",
        "model_version": "ridge-reference-v1",
        "features": FEATURES,
        "target": TARGET,
        "mean": [float(value) for value in scaler.mean_],
        "scale": [float(value) for value in scaler.scale_],
        "coefficients": [float(value) for value in regressor.coef_],
        "intercept": float(regressor.intercept_),
        "training_cycle_count": int(train["crop_cycle_id"].nunique()),
        "training_row_count": int(len(train)),
        "held_out_cycle_count": int(len(held_out)),
        "training_data_source": "Thuloan081026/IOT Dự đoán reference dataset",
        "training_data_is_generated": True,
        "validation_note": "Generated reference data only; validation scores are not a real-farm accuracy claim.",
    }
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Exported JSON model to {OUTPUT}; {len(train)} rows / {len(cycles) - len(held_out)} train cycles.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
