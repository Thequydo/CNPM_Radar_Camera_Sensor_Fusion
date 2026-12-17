# -*- coding: utf-8 -*-
"""
train_association_mlp.py
Huấn luyện PairwiseAssociationMLP (10 -> 32 -> 16 -> 1) thuần NumPy bằng Adam + BCE
và đối chiếu hiệu năng ghép cặp 1-1 Hungarian trên tập kiểm thử cắt ngang (Crossing-Path Hold-Out):
    - Baseline: Mahalanobis + Hungarian
    - AI Model: PairwiseAssociationMLP + Hungarian

Chế độ chạy:
    1) Bootstrap bằng kịch bản mô phỏng cắt ngang đa mục tiêu (HLK-LD2450 + Webcam 65°):
       python tools/train_association_mlp.py
    2) Huấn luyện và đánh giá trên dữ liệu thực đã gắn nhãn từ `tools/label_fusion_pairs.py`:
       python tools/train_association_mlp.py --labels captures/labeled_fusion_pairs.csv
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from ai_association_model import (
    DEFAULT_METRICS_PATH,
    DEFAULT_MODEL_PATH,
    FEATURE_NAMES,
    PairwiseAssociationMLP,
    extract_pair_features,
)
from fusion_engine import _hungarian_assign_fusion, project_radar_to_camera_x


@dataclass
class _SynthDet:
    x1: float
    y1: float
    x2: float
    y2: float
    confidence: float
    class_id: int = 0
    class_name: str = "Người"
    track_id: int = -1

    @property
    def cx(self) -> float:
        return 0.5 * (self.x1 + self.x2)

    @property
    def width(self) -> float:
        return max(1.0, self.x2 - self.x1)

    @property
    def height(self) -> float:
        return max(1.0, self.y2 - self.y1)


@dataclass
class _SynthRadar:
    id: int
    x: float
    y: float
    distance: float
    speed_kmh: float
    closing_speed_mps: float


@dataclass
class _FrameSample:
    episode_id: str
    frame_idx: int
    radars: List[Tuple[_SynthRadar, float]]  # (radar, proj_px)
    dets: List[_SynthDet]
    gt_pairs: Dict[int, int]  # radar_idx -> det_idx
    frame_w: float
    frame_h: float


def _maha_cost_matrix(
    projected_radar: Sequence[Tuple[_SynthRadar, Optional[float]]],
    detections: Sequence[_SynthDet],
    frame_w: float = 1280.0,
    hfov_deg: float = 65.0,
) -> np.ndarray:
    INF_COST = 1e6
    n_r = len(projected_radar)
    n_d = len(detections)
    cost_mat = np.full((n_r, n_d), INF_COST, dtype=np.float64)
    fx = (frame_w / 2.0) / math.tan(math.radians(hfov_deg / 2.0))
    tan_sigma = math.tan(math.radians(3.5))

    for r_idx, (r, px) in enumerate(projected_radar):
        if px is None or not (-50.0 <= px <= frame_w + 50.0):
            continue
        cam_y = max(0.3, float(r.y))
        cam_x = -float(r.x)
        sigma_rad = max(22.0, fx * (1.0 + (cam_x / cam_y) ** 2) * tan_sigma)

        for d_idx, det in enumerate(detections):
            w_box = det.width
            sigma_cam = max(32.0, 0.38 * w_box)
            var_tot = sigma_rad * sigma_rad + sigma_cam * sigma_cam
            diff = abs(px - det.cx)
            maha_sq = (diff * diff) / var_tot
            gate_px = max(0.6 * w_box, 80.0)
            if (det.x1 - 45.0 <= px <= det.x2 + 45.0) and (maha_sq <= 4.5 or diff <= gate_px):
                cost_mat[r_idx, d_idx] = maha_sq + 0.002 * diff
    return cost_mat


def generate_crossing_episodes(
    n_episodes: int = 240,
    frames_per_ep: int = 50,
    seed: int = 42,
) -> List[_FrameSample]:
    """
    Sinh dữ liệu mô phỏng vật lý LD2450 (24 GHz) + Webcam 65° HFOV (1280x720)
    với đa số tình huống 2-3 người đi ngang / cắt mặt nhau ở các cự ly khác nhau.
    """
    rng = np.random.default_rng(seed)
    fw, fh = 1280.0, 720.0
    hfov = 65.0
    vfov = math.degrees(2.0 * math.atan(math.tan(math.radians(hfov / 2.0)) * (fh / fw)))
    fx = (fw / 2.0) / math.tan(math.radians(hfov / 2.0))
    fy = (fh / 2.0) / math.tan(math.radians(vfov / 2.0))

    samples: List[_FrameSample] = []

    for ep in range(n_episodes):
        ep_id = f"synth_ep_{ep:03d}"
        # 75% tình huống 2-3 người cắt ngang/chéo nhau, 25% 1-2 người đi thẳng
        is_crossing = rng.random() < 0.75
        n_actors = 2 if is_crossing and rng.random() < 0.7 else (3 if is_crossing else int(rng.integers(1, 3)))

        actors = []
        for a_idx in range(n_actors):
            # Phân tầng chiều sâu rõ: người gần ~1.6-2.7m, người xa ~3.5-5.8m
            if is_crossing and n_actors >= 2:
                y0 = rng.uniform(1.6, 2.7) if a_idx == 0 else rng.uniform(3.5, 5.8)
                x0 = rng.uniform(-1.3, -0.4) if a_idx % 2 == 0 else rng.uniform(0.4, 1.3)
                vx = rng.uniform(0.55, 1.25) if x0 < 0 else -rng.uniform(0.55, 1.25)
                vy = rng.uniform(-0.25, 0.25)
            else:
                y0 = rng.uniform(1.6, 5.8)
                x0 = rng.uniform(-1.2, 1.2)
                vx = rng.uniform(-0.35, 0.35)
                vy = rng.uniform(-1.1, 0.2)

            # Đa dạng tỷ lệ vật thể (người đi thẳng/nghiêng, xe máy, ô tô con) để không overfit box_w
            obj_kind = rng.random()
            if obj_kind < 0.72:
                phys_h = rng.uniform(1.50, 1.85)
                phys_w = rng.uniform(0.35, 0.72)
            elif obj_kind < 0.88:
                phys_h = rng.uniform(1.35, 1.65)
                phys_w = rng.uniform(0.65, 0.95)
            else:
                phys_h = rng.uniform(1.40, 1.75)
                phys_w = rng.uniform(1.50, 1.90)
            cam_h_off = rng.uniform(0.75, 1.35)  # cao độ camera so với mặt đất
            actors.append({"id": a_idx + 1, "x0": x0, "y0": y0, "vx": vx, "vy": vy,
                           "phys_h": phys_h, "phys_w": phys_w, "cam_h": cam_h_off})

        for f_idx in range(frames_per_ep):
            t = f_idx / 20.0
            radars: List[Tuple[_SynthRadar, float]] = []
            dets: List[_SynthDet] = []
            gt_pairs: Dict[int, int] = {}

            # Vị trí thật của từng actor tại thời điểm t
            true_states = []
            for act in actors:
                tx = act["x0"] + act["vx"] * t
                ty = max(0.8, min(6.0, act["y0"] + act["vy"] * t))
                true_cx = project_radar_to_camera_x(tx, ty, fw, hfov_deg=hfov, invert_radar_x=True)
                if true_cx is None or not (40.0 <= true_cx <= fw - 40.0):
                    continue
                box_h = float(np.clip(fy * (act["phys_h"] / ty) * rng.uniform(0.94, 1.06), 65.0, fh * 0.88))
                box_w = float(np.clip(fx * (act["phys_w"] / ty) * rng.uniform(0.92, 1.08), 28.0, fw * 0.38))
                # Chân người ở dưới tâm ảnh theo phối cảnh
                y_bottom = float(np.clip(fh * 0.50 + fy * (act["cam_h"] / ty) + rng.normal(0.0, 5.0),
                                         box_h + 10.0, fh - 6.0))
                cx_noisy = true_cx + rng.normal(0.0, 5.0)
                det = _SynthDet(
                    x1=max(0.0, cx_noisy - box_w / 2.0),
                    y1=max(0.0, y_bottom - box_h),
                    x2=min(fw, cx_noisy + box_w / 2.0),
                    y2=y_bottom,
                    confidence=float(np.clip(rng.normal(0.82, 0.08), 0.45, 0.98)),
                )
                true_states.append((act, tx, ty, det))

            if not true_states:
                continue

            # Xáo trộn thứ tự dets để bài toán ghép cặp không dựa vào thứ tự
            det_perm = rng.permutation(len(true_states))
            act_to_det_idx: Dict[int, int] = {}
            for d_pos, s_idx in enumerate(det_perm):
                act, _, _, det = true_states[s_idx]
                dets.append(det)
                act_to_det_idx[act["id"]] = d_pos

            # Thêm 0-1 khung YOLO nhiễu ngẫu nhiên ngoài radar (người xa >6m hoặc biển báo)
            if rng.random() < 0.15:
                bg_cx = rng.uniform(100.0, fw - 100.0)
                bg_h = rng.uniform(60.0, 110.0)
                bg_w = bg_h * 0.42
                bg_y2 = rng.uniform(fh * 0.54, fh * 0.68)
                dets.append(_SynthDet(
                    x1=bg_cx - bg_w / 2, y1=bg_y2 - bg_h,
                    x2=bg_cx + bg_w / 2, y2=bg_y2,
                    confidence=float(rng.uniform(0.45, 0.68)),
                ))

            # Tạo đo đạc Radar HLK-LD2450 với nhiễu phương vị thực tế (+/- 3.0..4.0 độ)
            for act, tx, ty, _ in true_states:
                true_r = math.hypot(tx, ty)
                true_az = math.atan2(tx, ty)
                # Nhiễu phương vị lớn hơn khi hai người gần nhau hoặc di chuyển ngang nhanh
                sigma_az_rad = math.radians(3.4 if is_crossing else 2.2)
                meas_r = max(0.5, true_r + rng.normal(0.0, 0.08))
                meas_az = true_az + rng.normal(0.0, sigma_az_rad)
                mx = meas_r * math.sin(meas_az)
                my = max(0.5, meas_r * math.cos(meas_az))

                # Vận tốc hướng tâm
                radial_v = (tx * act["vx"] + ty * act["vy"]) / max(true_r, 0.3)
                closing_mps = -radial_v + rng.normal(0.0, 0.08)

                px_meas = project_radar_to_camera_x(mx, my, fw, hfov_deg=hfov, invert_radar_x=True)
                if px_meas is None:
                    continue

                r_obj = _SynthRadar(
                    id=act["id"], x=mx, y=my, distance=math.hypot(mx, my),
                    speed_kmh=closing_mps * 3.6, closing_speed_mps=closing_mps,
                )
                r_idx = len(radars)
                radars.append((r_obj, float(px_meas)))
                if act["id"] in act_to_det_idx:
                    gt_pairs[r_idx] = act_to_det_idx[act["id"]]

            if radars and dets:
                samples.append(_FrameSample(ep_id, f_idx, radars, dets, gt_pairs, fw, fh))

    return samples


def build_pairwise_dataset(samples: Sequence[_FrameSample]) -> Tuple[np.ndarray, np.ndarray]:
    X_list: List[np.ndarray] = []
    y_list: List[float] = []
    for s in samples:
        for r_idx, (r, px) in enumerate(s.radars):
            gt_d = s.gt_pairs.get(r_idx, -1)
            for d_idx, det in enumerate(s.dets):
                feat = extract_pair_features(r, px, det, s.frame_w, s.frame_h)
                X_list.append(feat)
                y_list.append(1.0 if d_idx == gt_d else 0.0)
    return np.vstack(X_list), np.array(y_list, dtype=np.float64)


def load_real_csv_dataset(csv_paths: Sequence[str]) -> Tuple[List[_FrameSample], np.ndarray, np.ndarray]:
    """
    Nạp dữ liệu đã gắn nhãn từ tools/label_fusion_pairs.py.
    Trả về (frame_groups_for_hungarian_eval, X, y).
    """
    rows_by_frame: Dict[Tuple[str, int], List[dict]] = {}
    X_list: List[np.ndarray] = []
    y_list: List[float] = []

    for p in csv_paths:
        with open(p, mode="r", encoding="utf-8-sig") as f:
            reader = csv.DictReader(f)
            for row in reader:
                clip = str(row.get("clip_name", Path(p).stem))
                fidx = int(float(row.get("frame_idx", 0)))
                label = float(row.get("label", 0))
                feat = np.array([float(row[k]) for k in FEATURE_NAMES], dtype=np.float64)
                X_list.append(feat)
                y_list.append(label)
                rows_by_frame.setdefault((clip, fidx), []).append({
                    "radar_id": int(float(row.get("radar_id", 0))),
                    "det_idx": int(float(row.get("det_idx", 0))),
                    "label": int(round(label)),
                    "feat": feat,
                    "maha_sq": float(row.get("maha_sq", 10.0)),
                    "proj_px": float(row.get("proj_px", 640.0)),
                    "det_cx": float(row.get("det_cx", 640.0)),
                })

    if not X_list:
        raise ValueError("Tệp nhãn CSV rỗng, không có cặp dữ liệu nào.")

    # Trả về dict metadata thô qua custom wrapper nếu cần đánh giá trên CSV thực
    return rows_by_frame, np.vstack(X_list), np.array(y_list, dtype=np.float64)


def train_mlp_adam(
    X_train: np.ndarray,
    y_train: np.ndarray,
    epochs: int = 140,
    batch_size: int = 256,
    lr: float = 2.0e-3,
    l2_reg: float = 2.0e-3,
    seed: int = 42,
) -> PairwiseAssociationMLP:
    rng = np.random.default_rng(seed)
    mean = X_train.mean(axis=0)
    std = np.where(X_train.std(axis=0) < 1e-6, 1.0, X_train.std(axis=0))
    Xn = (X_train - mean) / std

    # He / Xavier initialization cho 10 -> 32 -> 16 -> 1
    W1 = rng.normal(0.0, math.sqrt(2.0 / 10.0), size=(10, 32))
    b1 = np.zeros(32, dtype=np.float64)
    W2 = rng.normal(0.0, math.sqrt(2.0 / 32.0), size=(32, 16))
    b2 = np.zeros(16, dtype=np.float64)
    W3 = rng.normal(0.0, math.sqrt(1.0 / 16.0), size=(16, 1))
    b3 = np.zeros(1, dtype=np.float64)

    params = [W1, b1, W2, b2, W3, b3]
    m_adam = [np.zeros_like(p) for p in params]
    v_adam = [np.zeros_like(p) for p in params]

    pos_cnt = max(1.0, float((y_train > 0.5).sum()))
    neg_cnt = max(1.0, float((y_train <= 0.5).sum()))
    pos_weight = min(4.0, neg_cnt / pos_cnt)

    n = Xn.shape[0]
    step = 0
    alpha_lrelu = 0.01

    for _ in range(epochs):
        perm = rng.permutation(n)
        for start in range(0, n, batch_size):
            idx = perm[start:start + batch_size]
            xb = Xn[idx]
            yb = y_train[idx].reshape(-1, 1)
            bs = float(len(idx))

            # Forward
            z1 = xb @ W1 + b1
            h1 = np.where(z1 > 0.0, z1, alpha_lrelu * z1)
            z2 = h1 @ W2 + b2
            h2 = np.where(z2 > 0.0, z2, alpha_lrelu * z2)
            z3 = np.clip(h2 @ W3 + b3, -40.0, 40.0)
            p = 1.0 / (1.0 + np.exp(-z3))

            # Weighted BCE gradient w.r.t z3
            sample_w = np.where(yb > 0.5, pos_weight, 1.0)
            dz3 = sample_w * (p - yb) / bs

            dW3 = h2.T @ dz3 + l2_reg * W3
            db3 = dz3.sum(axis=0)

            dh2 = dz3 @ W3.T
            dz2 = dh2 * np.where(z2 > 0.0, 1.0, alpha_lrelu)
            dW2 = h1.T @ dz2 + l2_reg * W2
            db2 = dz2.sum(axis=0)

            dh1 = dz2 @ W2.T
            dz1 = dh1 * np.where(z1 > 0.0, 1.0, alpha_lrelu)
            dW1 = xb.T @ dz1 + l2_reg * W1
            db1 = dz1.sum(axis=0)

            grads = [dW1, db1, dW2, db2, dW3, db3]
            step += 1
            b1_t = 1.0 - (0.9 ** step)
            b2_t = 1.0 - (0.999 ** step)

            for i, (param, g) in enumerate(zip(params, grads)):
                m_adam[i] = 0.9 * m_adam[i] + 0.1 * g
                v_adam[i] = 0.999 * v_adam[i] + 0.001 * (g * g)
                m_hat = m_adam[i] / b1_t
                v_hat = v_adam[i] / b2_t
                param -= lr * m_hat / (np.sqrt(v_hat) + 1e-8)

    return PairwiseAssociationMLP(W1, b1, W2, b2, W3, b3, mean, std)


def evaluate_hungarian_methods(
    test_samples: Sequence[_FrameSample],
    mlp: PairwiseAssociationMLP,
) -> Dict[str, Any]:
    """Đo TP / Mismatch / FN / Precision / Recall / F1 / Latency cho cả 2 bộ ghép cặp."""

    def _run_method(use_mlp: bool) -> Dict[str, float]:
        tp = 0
        mismatch = 0
        fp_unmatched = 0
        fn = 0
        total_gt = sum(len(s.gt_pairs) for s in test_samples)

        t0 = time.perf_counter()
        for s in test_samples:
            if use_mlp:
                cost_mat, _ = mlp.build_cost_matrix(s.radars, s.dets, s.frame_w, s.frame_h)
            else:
                cost_mat = _maha_cost_matrix(s.radars, s.dets, s.frame_w)

            pairs = _hungarian_assign_fusion(cost_mat, max_valid_cost=1e5)
            pred_map = {r_i: d_i for r_i, d_i in pairs}

            for r_i, gt_d in s.gt_pairs.items():
                if r_i not in pred_map:
                    fn += 1
                elif pred_map[r_i] == gt_d:
                    tp += 1
                else:
                    mismatch += 1

            for r_i in pred_map:
                if r_i not in s.gt_pairs:
                    fp_unmatched += 1

        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        total_pred = tp + mismatch + fp_unmatched
        prec = tp / max(1, total_pred)
        rec = tp / max(1, total_gt)
        f1 = (2.0 * prec * rec / (prec + rec)) if (prec + rec) > 0 else 0.0
        return {
            "tp": int(tp),
            "mismatch": int(mismatch),
            "fn": int(fn),
            "total_gt": int(total_gt),
            "precision": round(prec, 4),
            "recall": round(rec, 4),
            "f1": round(f1, 4),
            "latency_ms": round(elapsed_ms / max(1, len(test_samples)), 4),
        }

    maha_res = _run_method(use_mlp=False)
    mlp_res = _run_method(use_mlp=True)
    return {
        "n_test_frames": len(test_samples),
        "mahalanobis": maha_res,
        "ai_mlp": mlp_res,
    }


def evaluate_real_csv_hungarian(
    rows_by_frame: Dict[Tuple[str, int], List[dict]],
    eval_keys: Sequence[Tuple[str, int]],
    mlp: PairwiseAssociationMLP,
) -> Dict[str, Any]:
    """Đánh giá Hungarian baseline vs MLP trên các khung hình thật từ CSV đã gắn nhãn."""
    def _run(use_mlp: bool) -> Dict[str, float]:
        tp = mismatch = fn = total_gt = 0
        t0 = time.perf_counter()
        for k in eval_keys:
            rows = rows_by_frame[k]
            rad_ids = sorted({r["radar_id"] for r in rows})
            det_ids = sorted({r["det_idx"] for r in rows})
            r_map = {rid: idx for idx, rid in enumerate(rad_ids)}
            d_map = {did: idx for idx, did in enumerate(det_ids)}

            cost_mat = np.full((len(rad_ids), len(det_ids)), 1e6, dtype=np.float64)
            gt_map: Dict[int, int] = {}

            feats = np.vstack([r["feat"] for r in rows])
            probs = mlp.predict_proba(feats) if use_mlp else np.ones(len(rows))

            for r_row, p in zip(rows, probs):
                ri = r_map[r_row["radar_id"]]
                di = d_map[r_row["det_idx"]]
                if r_row["label"] == 1:
                    gt_map[ri] = di
                if use_mlp:
                    if float(p) >= 0.25:
                        p_safe = float(np.clip(p, 1e-4, 1.0 - 1e-4))
                        cost_mat[ri, di] = -math.log(p_safe) + 0.0005 * abs(r_row["proj_px"] - r_row["det_cx"])
                else:
                    if r_row["maha_sq"] <= 4.5 or abs(r_row["proj_px"] - r_row["det_cx"]) <= 80.0:
                        cost_mat[ri, di] = r_row["maha_sq"] + 0.002 * abs(r_row["proj_px"] - r_row["det_cx"])

            total_gt += len(gt_map)
            pred_map = {ri: di for ri, di in _hungarian_assign_fusion(cost_mat, max_valid_cost=1e5)}
            for ri, gt_d in gt_map.items():
                if ri not in pred_map:
                    fn += 1
                elif pred_map[ri] == gt_d:
                    tp += 1
                else:
                    mismatch += 1

        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        prec = tp / max(1, tp + mismatch)
        rec = tp / max(1, total_gt)
        f1 = (2.0 * prec * rec / (prec + rec)) if (prec + rec) > 0 else 0.0
        return {
            "tp": int(tp),
            "mismatch": int(mismatch),
            "fn": int(fn),
            "total_gt": int(total_gt),
            "precision": round(prec, 4),
            "recall": round(rec, 4),
            "f1": round(f1, 4),
            "latency_ms": round(elapsed_ms / max(1, len(eval_keys)), 4),
        }

    return {
        "n_test_frames": len(eval_keys),
        "mahalanobis": _run(False),
        "ai_mlp": _run(True),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Huấn luyện PairwiseAssociationMLP (Radar-Camera)")
    parser.add_argument("--labels", nargs="*", default=None, help="Danh sách CSV thực từ label_fusion_pairs.py")
    parser.add_argument("--epochs", type=int, default=140, help="Số epoch Adam")
    parser.add_argument("--seed", type=int, default=42, help="Seed cố định tái lập kết quả")
    args = parser.parse_args()

    if args.labels:
        rows_by_frame, X_all, y_all = load_real_csv_dataset(args.labels)
        keys = sorted(rows_by_frame.keys())
        split = max(1, int(len(keys) * 0.7))
        train_keys = set(keys[:split])
        test_keys = keys[split:] if split < len(keys) else keys

        X_tr_l, y_tr_l = [], []
        for k in train_keys:
            for r in rows_by_frame[k]:
                X_tr_l.append(r["feat"])
                y_tr_l.append(float(r["label"]))
        X_train = np.vstack(X_tr_l)
        y_train = np.array(y_tr_l, dtype=np.float64)

        mlp = train_mlp_adam(X_train, y_train, epochs=args.epochs, seed=args.seed)
        eval_res = evaluate_real_csv_hungarian(rows_by_frame, test_keys, mlp)
        data_source = "real_labeled_sessions"
    else:
        episodes = generate_crossing_episodes(n_episodes=240, frames_per_ep=50, seed=args.seed)
        ep_ids = sorted({s.episode_id for s in episodes})
        split = int(len(ep_ids) * 0.7)
        train_eps = set(ep_ids[:split])
        test_eps = set(ep_ids[split:])

        train_samples = [s for s in episodes if s.episode_id in train_eps]
        test_samples = [s for s in episodes if s.episode_id in test_eps]

        X_train, y_train = build_pairwise_dataset(train_samples)
        mlp = train_mlp_adam(X_train, y_train, epochs=args.epochs, seed=args.seed)
        eval_res = evaluate_hungarian_methods(test_samples, mlp)
        data_source = "synthetic_bootstrap_crossing"

    maha = eval_res["mahalanobis"]
    ai = eval_res["ai_mlp"]

    metrics = {
        "is_trained": True,
        "data_source": data_source,
        "architecture": "10-32-16-1 (LeakyReLU + Sigmoid, pure NumPy)",
        "features": list(FEATURE_NAMES),
        "n_train_pairs": int(len(X_train)),
        "n_test_frames": int(eval_res["n_test_frames"]),
        "maha_tp": maha["tp"],
        "maha_mismatch": maha["mismatch"],
        "maha_fn": maha["fn"],
        "maha_precision": maha["precision"],
        "maha_recall": maha["recall"],
        "maha_f1": maha["f1"],
        "maha_latency_ms": maha["latency_ms"],
        "mlp_tp": ai["tp"],
        "mlp_mismatch": ai["mismatch"],
        "mlp_fn": ai["fn"],
        "mlp_precision": ai["precision"],
        "mlp_recall": ai["recall"],
        "mlp_f1": ai["f1"],
        "mlp_latency_ms": ai["latency_ms"],
    }
    mlp.metrics = metrics
    mlp.save(DEFAULT_MODEL_PATH, DEFAULT_METRICS_PATH)

    print("=" * 68)
    print(f"PairwiseAssociationMLP Training Complete ({data_source})")
    print(f"Train pairs: {len(X_train)} | Hold-out test frames: {eval_res['n_test_frames']}")
    print("-" * 68)
    print(f"Mahalanobis + Hungarian : TP={maha['tp']} Mismatch={maha['mismatch']} FN={maha['fn']} "
          f"| P={maha['precision']:.4f} R={maha['recall']:.4f} F1={maha['f1']:.4f} | {maha['latency_ms']:.4f} ms/frame")
    print(f"AI MLP + Hungarian      : TP={ai['tp']} Mismatch={ai['mismatch']} FN={ai['fn']} "
          f"| P={ai['precision']:.4f} R={ai['recall']:.4f} F1={ai['f1']:.4f} | {ai['latency_ms']:.4f} ms/frame")
    print("=" * 68)
    print(f"Saved weights : {DEFAULT_MODEL_PATH}")
    print(f"Saved metrics : {DEFAULT_METRICS_PATH}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
