# -*- coding: utf-8 -*-
"""Tạo tập dữ liệu chia theo kịch bản (.npz) và đánh giá đa mức nhiễu (low/medium/high, crossing, occlusion)."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
import numpy as np

from ai_association_model import PairwiseAssociationMLP, extract_pair_features
from fusion_engine import (
    MahalanobisAssociator,
    MLPAssociator,
    _hungarian_assign_fusion,
    project_radar_to_camera_x,
)
from sim.camera_model import simulate_camera_frame
from sim.radar_model import simulate_radar_frame
from sim.scenario import ScenarioFrame, generate_scenarios


def build_scenario_split_dataset(
    n_per_combo: int = 12,
    seed: int = 42,
    frame_w: int = 1280,
    frame_h: int = 720,
    hfov_deg: float = 65.0,
) -> Dict[str, Any]:
    """Sinh và chia train/val/test theo KỊCH BẢN (70/15/15) để tránh rò rỉ dữ liệu giữa các khung hình."""
    scenarios = generate_scenarios(n_per_combo=n_per_combo, seed=seed)
    rng = np.random.default_rng(seed)

    # Chia theo từng nhóm (kind, noise_level) để cả train/val/test đều đủ đại diện
    grouped: Dict[Tuple[str, str], List[List[ScenarioFrame]]] = {}
    for sc in scenarios:
        key = (sc[0].kind, sc[0].noise_level)
        grouped.setdefault(key, []).append(sc)

    train_scs, val_scs, test_scs = [], [], []
    for key in sorted(grouped.keys()):
        items = grouped[key]
        n = len(items)
        if n >= 3:
            n_tr = max(1, min(n - 2, int(round(0.70 * n))))
            n_va = max(1, min(n - n_tr - 1, int(round(0.15 * n))))
        else:
            n_tr = max(1, n - 1)
            n_va = 0
        train_scs.extend(items[:n_tr])
        val_scs.extend(items[n_tr:n_tr + n_va])
        test_scs.extend(items[n_tr + n_va:])

    def _extract_split(scs: List[List[ScenarioFrame]]):
        X_list, y_list = [], []
        sim_frames = []
        for sc in scs:
            for fr in sc:
                r_out = simulate_radar_frame(fr, rng)
                c_out = simulate_camera_frame(fr, rng, frame_w=frame_w, frame_h=frame_h, hfov_deg=hfov_deg)
                sim_frames.append((fr, r_out, c_out))
                for r in r_out.targets:
                    px = project_radar_to_camera_x(r.x, r.y, frame_w, hfov_deg=hfov_deg, invert_radar_x=False)
                    if px is None:
                        continue
                    gt_r = r_out.radar_to_gt.get(r.id)
                    for d_idx, det in enumerate(c_out.detections):
                        gt_d = c_out.det_to_gt.get(d_idx)
                        label = 1.0 if (gt_r is not None and gt_r == gt_d) else 0.0
                        X_list.append(extract_pair_features(r, px, det, float(frame_w), float(frame_h)))
                        y_list.append(label)
        X = np.vstack(X_list) if X_list else np.zeros((0, 10), dtype=np.float64)
        y = np.array(y_list, dtype=np.float64)
        return X, y, sim_frames

    X_train, y_train, _ = _extract_split(train_scs)
    X_val, y_val, _ = _extract_split(val_scs)
    X_test, y_test, test_sim_frames = _extract_split(test_scs)

    return {
        "X_train": X_train,
        "y_train": y_train,
        "X_val": X_val,
        "y_val": y_val,
        "X_test": X_test,
        "y_test": y_test,
        "test_frames": test_sim_frames,
    }


def export_dataset_npz(out_path: Path, dataset: Dict[str, Any]) -> Path:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    np.savez_compressed(
        out_path,
        X_train=dataset["X_train"],
        y_train=dataset["y_train"],
        X_val=dataset["X_val"],
        y_val=dataset["y_val"],
        X_test=dataset["X_test"],
        y_test=dataset["y_test"],
    )
    return out_path


def _eval_subset(
    sim_frames: List[Tuple[ScenarioFrame, Any, Any]],
    associator,
    frame_w: float = 1280.0,
    frame_h: float = 720.0,
    hfov_deg: float = 65.0,
) -> Dict[str, float]:
    tp = 0
    mismatch = 0
    fn = 0
    total_gt_pairs = 0
    ttc_errors: List[float] = []
    t0 = time.perf_counter()

    for fr, r_out, c_out in sim_frames:
        gt_by_id = {o.gt_id: o for o in fr.objects}
        # Các cặp thực tế cùng hiện diện ở cả 2 cảm biến
        present_r = {r_out.radar_to_gt[r.id]: r for r in r_out.targets if r_out.radar_to_gt.get(r.id) is not None}
        present_d = {c_out.det_to_gt[d_idx]: d_idx for d_idx in range(len(c_out.detections)) if c_out.det_to_gt.get(d_idx) is not None}
        valid_gt_ids = set(present_r.keys()) & set(present_d.keys())
        total_gt_pairs += len(valid_gt_ids)

        projected = [
            (r, project_radar_to_camera_x(r.x, r.y, int(frame_w), hfov_deg=hfov_deg, invert_radar_x=False))
            for r in r_out.targets
        ]
        cost_mat, _ = associator.build_cost_matrix(projected, c_out.detections, frame_w, frame_h)
        pairs = _hungarian_assign_fusion(cost_mat, max_valid_cost=1e5)

        matched_gt_ids = set()
        for r_idx, d_idx in pairs:
            r = r_out.targets[r_idx]
            gt_r = r_out.radar_to_gt.get(r.id)
            gt_d = c_out.det_to_gt.get(d_idx)
            if gt_r is not None and gt_r == gt_d:
                tp += 1
                matched_gt_ids.add(gt_r)
                gt_obj = gt_by_id.get(gt_r)
                if gt_obj and gt_obj.true_ttc_s is not None and r.ttc_s is not None:
                    ttc_errors.append(abs(float(r.ttc_s) - float(gt_obj.true_ttc_s)))
            else:
                mismatch += 1

        fn += len(valid_gt_ids - matched_gt_ids)

    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    n_frames = max(1, len(sim_frames))
    denom = max(1, total_gt_pairs)
    return {
        "n_frames": len(sim_frames),
        "gt_pairs": total_gt_pairs,
        "tp": tp,
        "mismatch": mismatch,
        "fn": fn,
        "match_rate": round(tp / denom, 4),
        "mismatch_rate": round(mismatch / max(1, tp + mismatch), 4),
        "miss_rate": round(fn / denom, 4),
        "ttc_mae_s": round(float(np.mean(ttc_errors)), 4) if ttc_errors else 0.0,
        "latency_ms": round(elapsed_ms / n_frames, 4),
    }


def evaluate_associators_multinoise(
    test_frames: List[Tuple[ScenarioFrame, Any, Any]],
    mlp_model: Optional[PairwiseAssociationMLP] = None,
    out_json: Optional[Path] = None,
) -> Dict[str, Any]:
    """So sánh MahalanobisAssociator vs MLPAssociator trên từng mức nhiễu và tình huống khó."""
    if mlp_model is None:
        mlp_model = PairwiseAssociationMLP.load_default()

    maha = MahalanobisAssociator(hfov_deg=65.0, invert_radar_x=False)
    mlp_assoc = MLPAssociator(model=mlp_model, fallback=maha)

    buckets: Dict[str, List[Tuple[ScenarioFrame, Any, Any]]] = {
        "overall": test_frames,
        "noise_low": [x for x in test_frames if x[0].noise_level == "low"],
        "noise_medium": [x for x in test_frames if x[0].noise_level == "medium"],
        "noise_high": [x for x in test_frames if x[0].noise_level == "high"],
        "crossing": [x for x in test_frames if x[0].kind == "crossing"],
        "occlusion": [x for x in test_frames if x[0].kind == "occlusion"],
    }

    report: Dict[str, Any] = {}
    for bucket_name, subset in buckets.items():
        if not subset:
            continue
        report[bucket_name] = {
            "mahalanobis": _eval_subset(subset, maha),
            "ai_mlp": _eval_subset(subset, mlp_assoc),
        }

    if out_json is not None:
        out_json.parent.mkdir(parents=True, exist_ok=True)
        out_json.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")

    return report
