# -*- coding: utf-8 -*-
"""Đánh giá và (tùy chọn) huấn luyện lại PairwiseAssociationMLP trên tập mô phỏng đa mức nhiễu chia theo kịch bản."""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from ai_association_model import DEFAULT_MODEL_PATH, PairwiseAssociationMLP
from sim.dataset import (
    build_scenario_split_dataset,
    evaluate_associators_multinoise,
    export_dataset_npz,
)
from tools.train_association_mlp import train_mlp_adam


def main() -> int:
    parser = argparse.ArgumentParser(description="Multi-noise scenario-split evaluation for Radar-Camera association")
    parser.add_argument("--retrain", action="store_true", help="Huấn luyện lại MLP trên tập sim đa nhiễu chia theo kịch bản")
    parser.add_argument("--epochs", type=int, default=140, help="Số epoch Adam khi --retrain")
    parser.add_argument("--seed", type=int, default=42)
    args = parser.parse_args()

    t0 = time.perf_counter()
    dataset = build_scenario_split_dataset(n_per_combo=16, seed=args.seed)
    npz_path = export_dataset_npz(PROJECT_ROOT / "sim" / "sim_assoc_dataset.npz", dataset)

    if args.retrain:
        mlp = train_mlp_adam(dataset["X_train"], dataset["y_train"], epochs=args.epochs, seed=args.seed)
        mlp.save(DEFAULT_MODEL_PATH)
    else:
        mlp = PairwiseAssociationMLP.load_default()

    out_json = PROJECT_ROOT / "models" / "multinoise_eval.json"
    report = evaluate_associators_multinoise(dataset["test_frames"], mlp_model=mlp, out_json=out_json)
    elapsed = time.perf_counter() - t0

    print("=" * 92)
    print(f"MULTI-NOISE SCENARIO-SPLIT BENCHMARK (elapsed={elapsed:.2f}s | dataset={npz_path.name})")
    print(f"Train pairs={len(dataset['X_train'])} | Val pairs={len(dataset['X_val'])} | Test pairs={len(dataset['X_test'])}")
    print("-" * 92)
    print(f"{'Scenario/Noise':<14} | {'Method':<12} | {'Match%':>7} | {'Mismatch%':>9} | {'Miss%':>7} | {'TTC_MAE(s)':>10} | {'ms/frame':>8}")
    print("-" * 92)
    for bucket, res in report.items():
        for mname in ("mahalanobis", "ai_mlp"):
            r = res[mname]
            print(
                f"{bucket:<14} | {mname:<12} | {r['match_rate']*100:6.2f}% | "
                f"{r['mismatch_rate']*100:8.2f}% | {r['miss_rate']*100:6.2f}% | "
                f"{r['ttc_mae_s']:10.4f} | {r['latency_ms']:8.4f}"
            )
        print("-" * 92)
    print(f"Saved report: {out_json}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
