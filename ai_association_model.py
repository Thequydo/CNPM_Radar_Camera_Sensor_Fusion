"""
ai_association_model.py
Mô hình học máy Pairwise Association MLP (thuần NumPy) cho bước ghép cặp Radar–Camera.
Kiến trúc: 10 -> 32 -> 16 -> 1 (LeakyReLU 0.01 + Sigmoid), chuẩn hóa Z-score.
Dự đoán xác suất p(match | radar_target, yolo_detection) trong [0, 1] và sinh ma trận chi phí
-log(p) cho thuật toán phân công tối ưu Hungarian 1-1.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np


FEATURE_NAMES: Tuple[str, ...] = (
    "norm_dx",
    "signed_dx_norm",
    "inside_box",
    "dist_m",
    "speed_mps",
    "box_w_norm",
    "box_h_norm",
    "box_y2_norm",
    "depth_height_product",
    "det_conf",
)

DEFAULT_MODEL_PATH = Path(__file__).resolve().parent / "models" / "ai_assoc_mlp.npz"
DEFAULT_METRICS_PATH = Path(__file__).resolve().parent / "models" / "ai_assoc_metrics.json"


def _leaky_relu(x: np.ndarray, alpha: float = 0.01) -> np.ndarray:
    return np.where(x > 0.0, x, alpha * x)


def _sigmoid(x: np.ndarray) -> np.ndarray:
    x_clip = np.clip(x, -40.0, 40.0)
    return 1.0 / (1.0 + np.exp(-x_clip))


def extract_pair_features(
    radar_target: Any,
    proj_px: float,
    detection: Any,
    frame_w: float,
    frame_h: float,
) -> np.ndarray:
    """
    Trích xuất vector 10 đặc trưng ghép cặp cho 1 cặp (Mục tiêu Radar, Khung YOLO).

    Hỗ trợ cả object (TrackedTarget / Detection) và dict.
    """
    fw = max(float(frame_w), 1.0)
    fh = max(float(frame_h), 1.0)

    # Lấy thông số Detection
    if isinstance(detection, dict):
        x1 = float(detection.get("x1", 0.0))
        y1 = float(detection.get("y1", 0.0))
        x2 = float(detection.get("x2", 0.0))
        y2 = float(detection.get("y2", 0.0))
        conf = float(detection.get("confidence", 0.5))
        cx = 0.5 * (x1 + x2)
        w_box = max(1.0, x2 - x1)
        h_box = max(1.0, y2 - y1)
    else:
        x1 = float(detection.x1)
        y1 = float(detection.y1)
        x2 = float(detection.x2)
        y2 = float(detection.y2)
        conf = float(getattr(detection, "confidence", 0.5))
        cx = float(getattr(detection, "cx", 0.5 * (x1 + x2)))
        w_box = max(1.0, float(getattr(detection, "width", x2 - x1)))
        h_box = max(1.0, float(getattr(detection, "height", y2 - y1)))

    # Lấy thông số Radar
    if isinstance(radar_target, dict):
        dist_val = radar_target.get("distance", radar_target.get("y", 0.0))
        dist_m = max(0.1, float(dist_val))
        if "closing_speed_mps" in radar_target and radar_target["closing_speed_mps"] is not None:
            speed_mps = float(radar_target["closing_speed_mps"])
        else:
            speed_mps = float(radar_target.get("speed_kmh", 0.0)) / 3.6
    else:
        dist_val = getattr(radar_target, "distance", None)
        if dist_val is None or dist_val <= 0.0:
            dist_val = getattr(radar_target, "y", 0.5)
        dist_m = max(0.1, float(dist_val))
        if hasattr(radar_target, "closing_speed_mps") and getattr(radar_target, "closing_speed_mps") is not None:
            speed_mps = float(getattr(radar_target, "closing_speed_mps"))
        else:
            speed_mps = float(getattr(radar_target, "speed_kmh", 0.0)) / 3.6

    denom_w = max(w_box, 20.0)
    signed_dx_norm = (float(proj_px) - cx) / denom_w
    norm_dx = abs(signed_dx_norm)
    inside_box = 1.0 if (x1 - 45.0 <= float(proj_px) <= x2 + 45.0) else 0.0

    box_w_norm = w_box / fw
    box_h_norm = h_box / fh
    box_y2_norm = y2 / fh
    depth_height_product = dist_m * box_h_norm

    return np.array(
        [
            norm_dx,
            signed_dx_norm,
            inside_box,
            dist_m,
            speed_mps,
            box_w_norm,
            box_h_norm,
            box_y2_norm,
            depth_height_product,
            conf,
        ],
        dtype=np.float64,
    )


class PairwiseAssociationMLP:
    """
    Mạng Neural MLP 3 lớp (10 -> 32 -> 16 -> 1) viết thuần bằng NumPy
    dùng để ước lượng xác suất ghép cặp đúng giữa mục tiêu Radar và khung YOLO.
    """

    def __init__(
        self,
        W1: np.ndarray,
        b1: np.ndarray,
        W2: np.ndarray,
        b2: np.ndarray,
        W3: np.ndarray,
        b3: np.ndarray,
        mean: np.ndarray,
        std: np.ndarray,
        metrics: Optional[Dict[str, Any]] = None,
    ) -> None:
        self.W1 = np.asarray(W1, dtype=np.float64)
        self.b1 = np.asarray(b1, dtype=np.float64)
        self.W2 = np.asarray(W2, dtype=np.float64)
        self.b2 = np.asarray(b2, dtype=np.float64)
        self.W3 = np.asarray(W3, dtype=np.float64)
        self.b3 = np.asarray(b3, dtype=np.float64)
        self.mean = np.asarray(mean, dtype=np.float64)
        self.std = np.where(np.asarray(std, dtype=np.float64) < 1e-6, 1.0, np.asarray(std, dtype=np.float64))
        self.metrics: Dict[str, Any] = dict(metrics) if metrics else {}

    @classmethod
    def create_heuristic_fallback(cls) -> "PairwiseAssociationMLP":
        """Khởi tạo bộ trọng số mặc định an toàn nếu chưa có tệp .npz trên đĩa."""
        # Nếu không có tệp trọng số, ưu tiên norm_dx nhỏ & inside_box = 1
        W1 = np.zeros((10, 32), dtype=np.float64)
        b1 = np.zeros(32, dtype=np.float64)
        W1[0, 0] = -2.5   # norm_dx nhỏ -> tích cực
        W1[2, 0] = 2.0    # inside_box = 1 -> tích cực
        b1[0] = 1.0
        W2 = np.zeros((32, 16), dtype=np.float64)
        b2 = np.zeros(16, dtype=np.float64)
        W2[0, 0] = 1.5
        W3 = np.zeros((16, 1), dtype=np.float64)
        b3 = np.array([-0.5], dtype=np.float64)
        W3[0, 0] = 2.0
        mean = np.zeros(10, dtype=np.float64)
        std = np.ones(10, dtype=np.float64)
        return cls(
            W1, b1, W2, b2, W3, b3, mean, std,
            metrics={"data_source": "heuristic_fallback", "is_trained": False},
        )

    def predict_proba(self, features: np.ndarray) -> np.ndarray:
        """
        Dự đoán xác suất ghép cặp đúng cho batch vector 10 chiều.

        Args:
            features: Mảng (10,) hoặc (N, 10).

        Returns:
            Mảng xác suất (N,) trong khoảng (0, 1).
        """
        X = np.asarray(features, dtype=np.float64)
        if X.ndim == 1:
            X = X.reshape(1, -1)
        if X.shape[0] == 0:
            return np.empty((0,), dtype=np.float64)

        X_norm = (X - self.mean) / self.std
        h1 = _leaky_relu(X_norm @ self.W1 + self.b1, alpha=0.01)
        h2 = _leaky_relu(h1 @ self.W2 + self.b2, alpha=0.01)
        logits = (h2 @ self.W3 + self.b3).reshape(-1)
        return _sigmoid(logits)

    def build_cost_matrix(
        self,
        projected_radar: Sequence[Tuple[Any, Optional[float]]],
        detections: Sequence[Any],
        frame_w: float,
        frame_h: float,
        inf_cost: float = 1e6,
        prob_threshold: float = 0.25,
    ) -> Tuple[np.ndarray, np.ndarray]:
        """
        Tạo ma trận chi phí `-log(p)` kích thước (N_radar, N_det) phục vụ Hungarian 1-1.

        Returns:
            (cost_mat, prob_mat) cùng shape (n_r, n_d).
        """
        n_r = len(projected_radar)
        n_d = len(detections)
        cost_mat = np.full((n_r, n_d), inf_cost, dtype=np.float64)
        prob_mat = np.zeros((n_r, n_d), dtype=np.float64)

        if n_r == 0 or n_d == 0:
            return cost_mat, prob_mat

        cand_indices: List[Tuple[int, int, float]] = []
        cand_features: List[np.ndarray] = []

        for r_idx, (r, px) in enumerate(projected_radar):
            if px is None or not (-50.0 <= float(px) <= float(frame_w) + 50.0):
                continue

            for d_idx, det in enumerate(detections):
                cx = float(det.cx)
                w_box = max(1.0, float(det.width))
                diff = abs(float(px) - cx)
                # Gating không gian nới rộng để MLP xử lý trường hợp người cắt ngang / nhiễu phương vị
                spatial_gate = max(0.95 * w_box, 120.0)
                if (det.x1 - 75.0 <= float(px) <= det.x2 + 75.0) or diff <= spatial_gate:
                    feat = extract_pair_features(r, float(px), det, frame_w, frame_h)
                    cand_indices.append((r_idx, d_idx, diff))
                    cand_features.append(feat)

        if not cand_features:
            return cost_mat, prob_mat

        probs = self.predict_proba(np.vstack(cand_features))
        for (r_idx, d_idx, diff), p in zip(cand_indices, probs):
            p_val = float(p)
            prob_mat[r_idx, d_idx] = p_val
            if p_val >= prob_threshold:
                p_safe = float(np.clip(p_val, 1e-4, 1.0 - 1e-4))
                # Chi phí âm log-likelihood + tie-breaker nhẹ theo sai lệch pixel
                cost_mat[r_idx, d_idx] = -np.log(p_safe) + 0.0005 * diff

        return cost_mat, prob_mat

    def save(
        self,
        model_path: str | Path = DEFAULT_MODEL_PATH,
        metrics_path: Optional[str | Path] = DEFAULT_METRICS_PATH,
    ) -> None:
        """Lưu trọng số ra file .npz và thông số đánh giá ra .json."""
        m_path = Path(model_path)
        m_path.parent.mkdir(parents=True, exist_ok=True)
        np.savez(
            m_path,
            W1=self.W1,
            b1=self.b1,
            W2=self.W2,
            b2=self.b2,
            W3=self.W3,
            b3=self.b3,
            mean=self.mean,
            std=self.std,
            feature_names=np.array(FEATURE_NAMES),
        )
        if metrics_path is not None and self.metrics:
            j_path = Path(metrics_path)
            j_path.parent.mkdir(parents=True, exist_ok=True)
            with open(j_path, "w", encoding="utf-8") as f:
                json.dump(self.metrics, f, ensure_ascii=False, indent=2)

    @classmethod
    def load(
        cls,
        model_path: str | Path = DEFAULT_MODEL_PATH,
        metrics_path: Optional[str | Path] = DEFAULT_METRICS_PATH,
    ) -> "PairwiseAssociationMLP":
        """Nạp mô hình đã huấn luyện từ tệp .npz."""
        data = np.load(str(model_path), allow_pickle=False)
        metrics: Dict[str, Any] = {}
        if metrics_path is not None and os.path.exists(str(metrics_path)):
            try:
                with open(str(metrics_path), "r", encoding="utf-8") as f:
                    metrics = json.load(f)
            except Exception:
                metrics = {}
        return cls(
            W1=data["W1"],
            b1=data["b1"],
            W2=data["W2"],
            b2=data["b2"],
            W3=data["W3"],
            b3=data["b3"],
            mean=data["mean"],
            std=data["std"],
            metrics=metrics,
        )

    @classmethod
    def load_default(cls) -> "PairwiseAssociationMLP":
        """Nạp mô hình mặc định trong `models/ai_assoc_mlp.npz`, fallback nếu chưa tồn tại."""
        candidates: List[Tuple[Path, Path]] = []
        if getattr(sys, "frozen", False):
            exe_dir = Path(sys.executable).resolve().parent
            candidates.append((
                exe_dir / "models" / "ai_assoc_mlp.npz",
                exe_dir / "models" / "ai_assoc_metrics.json",
            ))
        if hasattr(sys, "_MEIPASS"):
            mei_dir = Path(getattr(sys, "_MEIPASS"))
            candidates.append((
                mei_dir / "models" / "ai_assoc_mlp.npz",
                mei_dir / "models" / "ai_assoc_metrics.json",
            ))
        candidates.append((DEFAULT_MODEL_PATH, DEFAULT_METRICS_PATH))

        for m_path, j_path in candidates:
            if m_path.exists():
                try:
                    return cls.load(m_path, j_path)
                except Exception:
                    pass
        return cls.create_heuristic_fallback()

    def summary_dict(self) -> Dict[str, Any]:
        """Trả về thông tin tóm tắt để hiển thị lên màn hình Chẩn đoán."""
        return {
            "architecture": "MLP 10→32→16→1 (NumPy)",
            "features": len(FEATURE_NAMES),
            "data_source": self.metrics.get("data_source", "unknown"),
            "f1": self.metrics.get("mlp_f1", self.metrics.get("f1", None)),
            "maha_f1": self.metrics.get("maha_f1", None),
            "latency_ms": self.metrics.get("mlp_latency_ms", None),
            "is_trained": bool(self.metrics.get("is_trained", DEFAULT_MODEL_PATH.exists())),
        }
