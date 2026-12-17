# -*- coding: utf-8 -*-
"""Mô hình Camera mô phỏng (chiếu pinhole, nhiễu khung bao, bỏ sót khi che khuất, dương tính giả)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, List, Optional
import math
import numpy as np

from detector_worker import Detection
from fusion_engine import project_radar_to_camera_x
from sim.scenario import NOISE_PROFILES, NoiseLevel, ScenarioFrame


@dataclass
class SimCameraOutput:
    detections: List[Detection]
    det_to_gt: Dict[int, Optional[int]]  # index in detections -> gt_id (None nếu dương tính giả)


def simulate_camera_frame(
    frame: ScenarioFrame,
    rng: np.random.Generator,
    frame_w: int = 1280,
    frame_h: int = 720,
    hfov_deg: float = 65.0,
    noise_level: Optional[NoiseLevel] = None,
) -> SimCameraOutput:
    """Chiếu ground-truth sang bbox Camera có nhiễu và mô phỏng che khuất/miss."""
    prof = NOISE_PROFILES[noise_level or frame.noise_level]
    fx = (frame_w / 2.0) / math.tan(math.radians(hfov_deg / 2.0))
    fy = fx

    detections: List[Detection] = []
    det_to_gt: Dict[int, Optional[int]] = {}

    for obj in frame.objects:
        # Bị che khuất hoặc miss ngẫu nhiên
        if obj.occluded:
            continue
        if rng.random() < prof["cam_miss_prob"]:
            continue

        cx = project_radar_to_camera_x(
            x_m=obj.x_m,
            y_m=obj.y_m,
            frame_width=frame_w,
            hfov_deg=hfov_deg,
            invert_radar_x=False,
        )
        if cx is None or not (-30.0 <= cx <= frame_w + 30.0):
            continue

        y_dist = max(0.6, obj.y_m)
        bw = max(28.0, (obj.real_width_m / y_dist) * fx)
        bh = max(45.0, (obj.real_height_m / y_dist) * fy)
        cy = frame_h * 0.56

        sig = prof["cam_sigma_px"]
        cx_n = cx + float(rng.normal(0.0, sig))
        bw_n = max(20.0, bw + float(rng.normal(0.0, sig * 0.6)))
        bh_n = max(30.0, bh + float(rng.normal(0.0, sig * 0.8)))

        x1 = max(0.0, cx_n - bw_n * 0.5)
        x2 = min(float(frame_w), cx_n + bw_n * 0.5)
        y1 = max(0.0, cy - bh_n * 0.5)
        y2 = min(float(frame_h), cy + bh_n * 0.5)
        if x2 - x1 < 10.0 or y2 - y1 < 15.0:
            continue

        det_idx = len(detections)
        detections.append(
            Detection(
                x1=x1,
                y1=y1,
                x2=x2,
                y2=y2,
                confidence=float(np.clip(rng.normal(0.84, 0.08), 0.45, 0.98)),
                class_id=obj.class_id,
                class_name=obj.class_name,
            )
        )
        det_to_gt[det_idx] = obj.gt_id

    # Khung bao dương tính giả
    if rng.random() < prof["cam_fp_prob"]:
        fx_cx = float(rng.uniform(120.0, frame_w - 120.0))
        fw = float(rng.uniform(55.0, 130.0))
        fh = float(rng.uniform(90.0, 200.0))
        fy_cy = float(frame_h * 0.55)
        det_idx = len(detections)
        detections.append(
            Detection(
                x1=max(0.0, fx_cx - fw * 0.5),
                y1=max(0.0, fy_cy - fh * 0.5),
                x2=min(float(frame_w), fx_cx + fw * 0.5),
                y2=min(float(frame_h), fy_cy + fh * 0.5),
                confidence=float(rng.uniform(0.45, 0.65)),
                class_id=0,
                class_name="Người",
            )
        )
        det_to_gt[det_idx] = None

    return SimCameraOutput(detections=detections, det_to_gt=det_to_gt)
