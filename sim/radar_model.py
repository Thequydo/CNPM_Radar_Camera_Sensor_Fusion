# -*- coding: utf-8 -*-
"""Mô hình cảm biến Radar HLK-LD2450 mô phỏng (nhiễu, mất gói, mục tiêu ảo, nền tĩnh)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple
import numpy as np

from radar_parser import TrackedTarget
from sim.scenario import NOISE_PROFILES, NoiseLevel, ScenarioFrame


@dataclass
class SimRadarOutput:
    targets: List[TrackedTarget]
    radar_to_gt: Dict[int, Optional[int]]  # radar_target_id -> gt_id (None nếu là mục tiêu ảo)


def simulate_radar_frame(
    frame: ScenarioFrame,
    rng: np.random.Generator,
    noise_level: Optional[NoiseLevel] = None,
) -> SimRadarOutput:
    """Sinh danh sách TrackedTarget tối đa 3 slot giống HLK-LD2450 cùng ánh xạ ground truth."""
    prof = NOISE_PROFILES[noise_level or frame.noise_level]
    targets: List[TrackedTarget] = []
    radar_to_gt: Dict[int, Optional[int]] = {}

    next_id = 1
    for obj in frame.objects:
        if len(targets) >= 3:
            break
        if rng.random() < prof["radar_drop_prob"]:
            continue

        nx = float(obj.x_m + rng.normal(0.0, prof["radar_sigma_x_m"]))
        ny = float(max(0.4, obj.y_m + rng.normal(0.0, prof["radar_sigma_y_m"])))
        v_close = float(obj.closing_speed_mps + rng.normal(0.0, prof["radar_sigma_v_mps"]))
        speed_kmh = float(-v_close * 3.6)

        tid = next_id
        next_id += 1
        targets.append(
            TrackedTarget(
                target_id=tid,
                x_m=nx,
                y_m=ny,
                speed_kmh=speed_kmh,
                valid=True,
                closing_speed_mps=v_close,
                age_frames=5,
            )
        )
        radar_to_gt[tid] = obj.gt_id

    # Mục tiêu ảo (nhiễu đa đường / phản xạ nền tĩnh) nếu còn slot trống
    if len(targets) < 3 and rng.random() < prof["radar_ghost_prob"]:
        gx = float(rng.uniform(-1.8, 1.8))
        gy = float(rng.uniform(1.5, 5.5))
        tid = next_id
        targets.append(
            TrackedTarget(
                target_id=tid,
                x_m=gx,
                y_m=gy,
                speed_kmh=0.0,
                valid=True,
                closing_speed_mps=0.0,
                age_frames=2,
            )
        )
        radar_to_gt[tid] = None

    return SimRadarOutput(targets=targets, radar_to_gt=radar_to_gt)
