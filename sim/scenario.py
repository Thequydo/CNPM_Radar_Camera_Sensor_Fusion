# -*- coding: utf-8 -*-
"""Định nghĩa kịch bản mô phỏng giao thông đa mục tiêu (crossing, occlusion, normal) với seed cố định."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, List, Literal
import numpy as np


NoiseLevel = Literal["low", "medium", "high"]
ScenarioKind = Literal["normal", "crossing", "occlusion"]


NOISE_PROFILES: Dict[NoiseLevel, Dict[str, float]] = {
    "low": {
        "radar_sigma_x_m": 0.03,
        "radar_sigma_y_m": 0.04,
        "radar_sigma_v_mps": 0.08,
        "radar_drop_prob": 0.02,
        "radar_ghost_prob": 0.03,
        "cam_sigma_px": 5.0,
        "cam_miss_prob": 0.02,
        "cam_fp_prob": 0.02,
    },
    "medium": {
        "radar_sigma_x_m": 0.08,
        "radar_sigma_y_m": 0.12,
        "radar_sigma_v_mps": 0.18,
        "radar_drop_prob": 0.05,
        "radar_ghost_prob": 0.08,
        "cam_sigma_px": 12.0,
        "cam_miss_prob": 0.05,
        "cam_fp_prob": 0.06,
    },
    "high": {
        "radar_sigma_x_m": 0.16,
        "radar_sigma_y_m": 0.24,
        "radar_sigma_v_mps": 0.35,
        "radar_drop_prob": 0.10,
        "radar_ghost_prob": 0.15,
        "cam_sigma_px": 22.0,
        "cam_miss_prob": 0.10,
        "cam_fp_prob": 0.12,
    },
}


@dataclass
class GroundTruthObject:
    gt_id: int
    x_m: float
    y_m: float
    vx_mps: float
    vy_mps: float
    real_width_m: float
    real_height_m: float
    class_id: int
    class_name: str
    occluded: bool = False

    @property
    def distance_m(self) -> float:
        return float(np.hypot(self.x_m, self.y_m))

    @property
    def closing_speed_mps(self) -> float:
        d = max(0.1, self.distance_m)
        # Vận tốc tiến lại gần radar (dương khi tiến về gốc tọa độ)
        radial_v = -(self.x_m * self.vx_mps + self.y_m * self.vy_mps) / d
        return float(radial_v)

    @property
    def true_ttc_s(self) -> float | None:
        v_close = self.closing_speed_mps
        if v_close <= 0.15:
            return None
        return float(self.distance_m / v_close)


@dataclass
class ScenarioFrame:
    scenario_id: str
    kind: ScenarioKind
    noise_level: NoiseLevel
    frame_idx: int
    dt_s: float
    objects: List[GroundTruthObject]


@dataclass
class ScenarioConfig:
    scenario_id: str
    kind: ScenarioKind
    noise_level: NoiseLevel
    n_frames: int = 45
    dt_s: float = 0.05
    seed: int = 42


def _make_class_spec(rng: np.random.Generator) -> tuple[int, str, float, float]:
    pick = int(rng.integers(0, 3))
    if pick == 0:
        return 0, "Người", 0.55, 1.70
    if pick == 1:
        return 3, "Xe máy", 0.78, 1.48
    return 2, "Ô tô", 1.80, 1.52


def generate_scenarios(
    n_per_combo: int = 12,
    seed: int = 42,
    n_frames: int = 45,
) -> List[List[ScenarioFrame]]:
    """Sinh danh sách kịch bản đa dạng theo (kind x noise_level) với seed cố định."""
    rng = np.random.default_rng(seed)
    kinds: List[ScenarioKind] = ["normal", "crossing", "occlusion"]
    noises: List[NoiseLevel] = ["low", "medium", "high"]
    scenarios: List[List[ScenarioFrame]] = []

    idx_counter = 0
    for kind in kinds:
        for noise in noises:
            for _ in range(n_per_combo):
                idx_counter += 1
                sc_id = f"{kind}_{noise}_{idx_counter:03d}"
                frames = _simulate_single_scenario(
                    ScenarioConfig(
                        scenario_id=sc_id,
                        kind=kind,
                        noise_level=noise,
                        n_frames=n_frames,
                        seed=int(rng.integers(1, 1_000_000)),
                    )
                )
                scenarios.append(frames)
    return scenarios


def _simulate_single_scenario(cfg: ScenarioConfig) -> List[ScenarioFrame]:
    rng = np.random.default_rng(cfg.seed)
    frames: List[ScenarioFrame] = []

    if cfg.kind == "crossing":
        # Hai mục tiêu đi cắt ngang nhau ở khoảng cách gần - xa
        cls1 = _make_class_spec(rng)
        cls2 = _make_class_spec(rng)
        y1 = float(rng.uniform(2.0, 3.2))
        y2 = float(rng.uniform(4.0, 5.5))
        x1_0 = float(rng.uniform(-1.4, -0.7))
        x2_0 = float(rng.uniform(0.7, 1.4))
        vx1 = float(rng.uniform(0.8, 1.5))
        vx2 = -float(rng.uniform(0.8, 1.5))
        vy1 = -float(rng.uniform(0.15, 0.55))
        vy2 = -float(rng.uniform(0.10, 0.45))

        for f in range(cfg.n_frames):
            t = f * cfg.dt_s
            o1 = GroundTruthObject(1, x1_0 + vx1 * t, max(0.8, y1 + vy1 * t), vx1, vy1, cls1[2], cls1[3], cls1[0], cls1[1], False)
            o2 = GroundTruthObject(2, x2_0 + vx2 * t, max(1.2, y2 + vy2 * t), vx2, vy2, cls2[2], cls2[3], cls2[0], cls2[1], False)
            frames.append(ScenarioFrame(cfg.scenario_id, cfg.kind, cfg.noise_level, f, cfg.dt_s, [o1, o2]))
        return frames

    if cfg.kind == "occlusion":
        # Mục tiêu 1 (xe gần) đi ngang che khuất một phần/toàn phần mục tiêu 2 (người ở xa) ở giữa kịch bản
        y1 = float(rng.uniform(2.1, 2.9))
        y2 = float(rng.uniform(3.8, 5.2))
        x1_0 = float(rng.uniform(-1.3, -0.9))
        vx1 = float(rng.uniform(1.0, 1.5))
        x2_0 = float(rng.uniform(-0.2, 0.25))
        vx2 = float(rng.uniform(-0.15, 0.15))
        vy2 = -float(rng.uniform(0.35, 0.85))

        for f in range(cfg.n_frames):
            t = f * cfg.dt_s
            x1 = x1_0 + vx1 * t
            x2 = x2_0 + vx2 * t
            y2_cur = max(1.1, y2 + vy2 * t)
            ang1 = np.arctan2(x1, y1)
            ang2 = np.arctan2(x2, y2_cur)
            is_occ = abs(ang1 - ang2) < 0.085 and y1 < y2_cur
            o1 = GroundTruthObject(1, x1, y1, vx1, 0.0, 1.80, 1.52, 2, "Ô tô", False)
            o2 = GroundTruthObject(2, x2, y2_cur, vx2, vy2, 0.55, 1.70, 0, "Người", bool(is_occ))
            frames.append(ScenarioFrame(cfg.scenario_id, cfg.kind, cfg.noise_level, f, cfg.dt_s, [o1, o2]))
        return frames

    # normal: 2 đến 3 mục tiêu tiến/lùi thông thường
    n_obj = int(rng.integers(2, 4))
    specs = [_make_class_spec(rng) for _ in range(n_obj)]
    x_starts = np.linspace(-1.4, 1.4, n_obj) + rng.uniform(-0.2, 0.2, size=n_obj)
    y_starts = rng.uniform(2.2, 5.4, size=n_obj)
    vxs = rng.uniform(-0.35, 0.35, size=n_obj)
    vys = -rng.uniform(0.2, 1.4, size=n_obj)

    for f in range(cfg.n_frames):
        t = f * cfg.dt_s
        objs = []
        for idx in range(n_obj):
            cid, cname, rw, rh = specs[idx]
            objs.append(
                GroundTruthObject(
                    gt_id=idx + 1,
                    x_m=float(x_starts[idx] + vxs[idx] * t),
                    y_m=float(max(0.8, y_starts[idx] + vys[idx] * t)),
                    vx_mps=float(vxs[idx]),
                    vy_mps=float(vys[idx]),
                    real_width_m=rw,
                    real_height_m=rh,
                    class_id=cid,
                    class_name=cname,
                    occluded=False,
                )
            )
        frames.append(ScenarioFrame(cfg.scenario_id, cfg.kind, cfg.noise_level, f, cfg.dt_s, objs))
    return frames
