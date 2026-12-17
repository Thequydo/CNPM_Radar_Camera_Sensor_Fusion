# -*- coding: utf-8 -*-
"""
label_fusion_pairs.py
Công cụ gắn nhãn nhanh cặp (Radar target - YOLO box) từ phiên đo thực tế (.mp4 + .csv)
đã ghi bằng SessionRecorder trong ứng dụng.

Cách dùng:
    python tools/label_fusion_pairs.py --video captures/recorded_sessions/rec_xxx.mp4 --csv captures/recorded_sessions/rec_xxx.csv

Phím tắt khi gắn nhãn:
    0..9   : Chọn khung YOLO #0..#9 tương ứng với mục tiêu Radar đang highlight
             (Tự động tạo 1 nhãn khớp=1 và các nhãn cặp còn lại trong khung=0)
    n      : Không có khung YOLO nào khớp với mục tiêu Radar này (tất cả=0)
    space  : Bỏ qua khung hiện tại
    q / ESC: Lưu CSV và thoát
"""

from __future__ import annotations

import argparse
import csv
import math
import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import cv2
import numpy as np

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from ai_association_model import FEATURE_NAMES, extract_pair_features
from config import config_manager
from detector_worker import YOLOv8Detector, Detection
from fusion_engine import project_radar_to_camera_x
from radar_parser import RadarTarget


@dataclass
class _SimRadarPoint:
    id: int
    x: float
    y: float
    distance: float
    speed_kmh: float
    closing_speed_mps: float


def load_radar_timeline(csv_path: str, fps: float) -> Dict[int, List[_SimRadarPoint]]:
    timeline: Dict[int, List[_SimRadarPoint]] = {}
    eff_fps = max(5.0, float(fps or 30.0))
    with open(csv_path, mode="r", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        for row in reader:
            t_ms = float(row.get("t_ms", 0.0))
            frame_idx = int(round(t_ms / (1000.0 / eff_fps)))
            tid = int(float(row.get("id", 1)))
            xm = float(row.get("x_m", 0.0))
            ym = float(row.get("y_m", 0.0))
            spd_kmh = float(row.get("speed_kmh", 0.0))
            dist = math.hypot(xm, ym)
            pt = _SimRadarPoint(
                id=tid,
                x=xm,
                y=ym,
                distance=dist,
                speed_kmh=spd_kmh,
                closing_speed_mps=spd_kmh / 3.6,
            )
            timeline.setdefault(frame_idx, []).append(pt)
    return timeline


def compute_maha_sq(
    r: _SimRadarPoint,
    px: float,
    det: Detection,
    hfov_deg: float,
    frame_w: float,
    offset_x_m: float,
    offset_y_m: float,
) -> float:
    fx = (frame_w / 2.0) / math.tan(math.radians(hfov_deg / 2.0))
    tan_sigma = math.tan(math.radians(3.5))
    cam_y = max(0.3, float(r.y) - offset_y_m)
    cam_x = -float(r.x) - offset_x_m
    sigma_rad = max(22.0, fx * (1.0 + (cam_x / cam_y) ** 2) * tan_sigma)
    sigma_cam = max(32.0, 0.38 * max(1.0, det.width))
    diff = abs(px - det.cx)
    return (diff * diff) / (sigma_rad * sigma_rad + sigma_cam * sigma_cam)


def main() -> int:
    parser = argparse.ArgumentParser(description="Gắn nhãn cặp Radar–Camera cho PairwiseAssociationMLP")
    parser.add_argument("--video", required=True, help="Đường dẫn file .mp4 ghi từ SessionRecorder")
    parser.add_argument("--csv", required=True, help="Đường dẫn file .csv đồng bộ với video")
    parser.add_argument("--output", default=str(PROJECT_ROOT / "captures" / "labeled_fusion_pairs.csv"), help="File CSV đầu ra")
    parser.add_argument("--stride", type=int, default=3, help="Số khung nhảy bước mỗi lần gắn nhãn (mặc định: 3)")
    default_model_rel = str(config_manager.get("detector_model_path", "models/yolov8n.onnx"))
    parser.add_argument("--model", default=str(PROJECT_ROOT / default_model_rel), help="Đường dẫn YOLOv8n ONNX")
    args = parser.parse_args()

    if not os.path.exists(args.video):
        print(f"[Lỗi] Không tìm thấy video: {args.video}")
        return 1
    if not os.path.exists(args.csv):
        print(f"[Lỗi] Không tìm thấy radar CSV: {args.csv}")
        return 1

    cap = cv2.VideoCapture(args.video)
    if not cap.isOpened():
        print(f"[Lỗi] Không mở được video: {args.video}")
        return 1

    fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
    timeline = load_radar_timeline(args.csv, fps)
    detector = YOLOv8Detector(args.model, conf_thresh=0.40, iou_thresh=0.45)

    hfov_deg = float(config_manager.get("camera_hfov_deg", 65.0))
    off_x = float(config_manager.get("offset_x_m", 0.0))
    off_y = float(config_manager.get("offset_y_m", 0.0))
    yaw_deg = float(config_manager.get("yaw_offset_deg", 0.0))

    clip_name = Path(args.video).stem
    out_path = Path(args.output)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    write_header = not out_path.exists()

    rows_saved = 0
    frame_idx = 0
    stop_all = False

    with open(out_path, mode="a", encoding="utf-8", newline="") as f_out:
        writer = csv.writer(f_out)
        if write_header:
            writer.writerow(
                ["clip_name", "frame_idx", "radar_id", "det_idx", "label"]
                + list(FEATURE_NAMES)
                + ["maha_sq", "proj_px", "det_cx"]
            )

        while not stop_all:
            ret, frame = cap.read()
            if not ret:
                break

            if frame_idx % max(1, args.stride) != 0:
                frame_idx += 1
                continue

            radar_pts = timeline.get(frame_idx, [])
            if not radar_pts:
                frame_idx += 1
                continue

            fh, fw = frame.shape[:2]
            dets, _ = detector.detect(frame)
            if not dets:
                frame_idx += 1
                continue

            # Sắp xếp khung YOLO từ trái sang phải để dễ đọc số #0..#9
            dets = sorted(dets, key=lambda d: d.cx)[:10]

            for r in radar_pts:
                px = project_radar_to_camera_x(
                    r.x, r.y, fw, hfov_deg=hfov_deg,
                    offset_x_m=off_x, offset_y_m=off_y,
                    yaw_offset_deg=yaw_deg, invert_radar_x=True,
                )
                if px is None or not (-50 <= px <= fw + 50):
                    continue

                vis = frame.copy()
                for idx, det in enumerate(dets):
                    x1, y1, x2, y2 = det.as_xyxy()
                    cv2.rectangle(vis, (x1, y1), (x2, y2), (0, 220, 120), 2)
                    cv2.putText(vis, f"#{idx} {det.class_name}", (x1, max(20, y1 - 8)),
                                cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 255, 140), 2)

                px_int = int(round(px))
                cv2.line(vis, (px_int, 0), (px_int, fh), (0, 180, 255), 2)
                cv2.putText(
                    vis,
                    f"Radar R{r.id}: d={r.distance:.2f}m x={r.x:+.2f}m y={r.y:.2f}m",
                    (16, 32), cv2.FONT_HERSHEY_SIMPLEX, 0.72, (0, 210, 255), 2,
                )
                cv2.putText(
                    vis,
                    "Nhan 0..9 ghep khung | N: khong khop | Space: bo qua | Q: luu & thoat",
                    (16, fh - 18), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (255, 255, 255), 2,
                )

                cv2.imshow("Gan nhan Radar-Camera (Pairwise MLP)", vis)
                key = cv2.waitKey(0) & 0xFF
                if key in (ord("q"), 27):
                    stop_all = True
                    break
                if key == ord(" "):
                    continue

                chosen_idx: Optional[int] = None
                if ord("0") <= key <= ord("9"):
                    cand = key - ord("0")
                    if cand < len(dets):
                        chosen_idx = cand
                elif key in (ord("n"), ord("N")):
                    chosen_idx = -1
                else:
                    continue

                for d_idx, det in enumerate(dets):
                    label = 1 if (chosen_idx is not None and chosen_idx >= 0 and d_idx == chosen_idx) else 0
                    feat = extract_pair_features(r, px, det, fw, fh)
                    maha_sq = compute_maha_sq(r, px, det, hfov_deg, fw, off_x, off_y)
                    writer.writerow(
                        [clip_name, frame_idx, r.id, d_idx, label]
                        + [f"{val:.6f}" for val in feat]
                        + [f"{maha_sq:.6f}", f"{px:.2f}", f"{det.cx:.2f}"]
                    )
                    rows_saved += 1

            frame_idx += 1

    cap.release()
    cv2.destroyAllWindows()
    print(f"[Hoan tat] Da luu {rows_saved} cap du lieu vao: {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
