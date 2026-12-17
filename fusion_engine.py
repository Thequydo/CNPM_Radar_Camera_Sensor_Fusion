# -*- coding: utf-8 -*-
"""
Module Kết hợp Dữ liệu Radar & Camera (Sensor Fusion Engine)
- Ánh xạ tọa độ không gian 2D của Radar (X, Y mét) lên mặt phẳng ảnh Camera (pixel)
  bằng mô hình quang học Pin-hole với góc mở ngang camera_hfov_deg.
- Ghép cặp 1-1 (Greedy / Gating) giữa vật cản nhận diện YOLO và mục tiêu bám vết Radar.
- Mục tiêu ghép cặp thành công: hiển thị Bounding Box kèm tên loại xe/người, khoảng cách,
  tốc độ, TTC và màu cảnh báo (Xanh / Vàng / Đỏ).
- Mục tiêu Radar không ghép được: chỉ hiển thị trên Radar Canvas, không vẽ hộp ảo lên Camera.
- Mục tiêu Camera không ghép được: vẽ viền xám mờ "Chưa có số đo khoảng cách".
"""

import math
import os
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple
import cv2
import numpy as np

try:
    from PIL import Image, ImageDraw, ImageFont
    font_paths = [
        "C:/Windows/Fonts/segoeuib.ttf",
        "C:/Windows/Fonts/arialbd.ttf",
        "C:/Windows/Fonts/segoeui.ttf",
        "C:/Windows/Fonts/arial.ttf",
        "C:/Windows/Fonts/tahoma.ttf",
    ]
    _TTF_FONT = None
    for fp in font_paths:
        if os.path.exists(fp):
            _TTF_FONT = ImageFont.truetype(fp, 22)
            break
except Exception:
    _TTF_FONT = None

from detector_worker import Detection
from radar_parser import TrackedTarget
from ai_association_model import PairwiseAssociationMLP


@dataclass
class FusedObject:
    """Đối tượng sau khi kết hợp dữ liệu giữa Camera và Radar"""
    id: int                                # ID từ radar (nếu có) hoặc -1
    detection: Optional[Detection]         # Nhận diện hình ảnh YOLO
    radar_target: Optional[TrackedTarget]  # Dữ liệu mục tiêu Radar đã lọc & bám vết
    projected_px: Optional[float]          # Tọa độ X chiếu trên ảnh (pixel)
    is_associated: bool                    # Đã ghép cặp thành công giữa 2 cảm biến
    threat_level: str = "SAFE"             # SAFE | WARN | DANGER
    threat_color_bgr: Tuple[int, int, int] = (60, 200, 60) # Mặc định xanh lá
    display_label: str = ""                # Nhãn hiển thị
    sensor_mode: str = "FUSED"             # FUSED | RADAR_ONLY | CAMERA_ONLY | RCS_ASSIST
    angular_vel_deg_s: float = 0.0         # Tốc độ góc phương vị (độ/giây)
    assoc_confidence: Optional[float] = None  # Xác suất ghép cặp MLP (nếu chạy ai_mlp)


def project_radar_to_camera_x(
    x_m: float,
    y_m: float,
    frame_width: int,
    hfov_deg: float = 65.0,
    offset_x_m: float = 0.0,
    offset_y_m: float = 0.0,
    invert_radar_x: bool = True,
    yaw_offset_deg: float = 0.0
) -> Optional[float]:
    """
    Chiếu tọa độ Radar (x_m, y_m) sang hoành độ pixel (px) trên ảnh Camera theo mô hình Pin-hole.
    - x_m > 0: bên phải tâm radar, x_m < 0: bên trái tâm radar.
    - y_m > 0: khoảng cách thẳng phía trước.
    - invert_radar_x: đảo dấu X nếu góc nhìn ngược chiều.
    - yaw_offset_deg: bù sai lệch góc xoay (extrinsic yaw) giữa trục Radar và Camera.
    """
    adj_x = -x_m if invert_radar_x else x_m
    if yaw_offset_deg != 0.0:
        rad = math.radians(float(yaw_offset_deg))
        cos_a = math.cos(rad)
        sin_a = math.sin(rad)
        rot_x = adj_x * cos_a - y_m * sin_a
        rot_y = adj_x * sin_a + y_m * cos_a
    else:
        rot_x, rot_y = adj_x, y_m

    cam_x = rot_x - offset_x_m
    cam_y = rot_y - offset_y_m

    # Nếu vật cản ở sau hoặc quá sát ống kính (<= 10cm) -> không chiếu được
    if cam_y <= 0.10:
        return None

    # Tiêu cự tính theo hoành độ f_x = (w / 2) / tan(hfov / 2)
    half_fov_rad = math.radians(hfov_deg / 2.0)
    fx = (frame_width / 2.0) / math.tan(half_fov_rad)

    # Chiếu hoành độ pixel
    px = (frame_width / 2.0) + (cam_x / cam_y) * fx
    return px


def compensate_radar_motion(
    radar_targets: List[TrackedTarget],
    dt_sec: float,
    max_dt_sec: float = 0.15
) -> List[TrackedTarget]:
    """
    Bù trễ đồng bộ thời gian giữa Radar (10 Hz) và Camera (30 FPS) bằng ngoại suy vận tốc hướng tâm.
    """
    if dt_sec <= 0.005 or not radar_targets:
        return list(radar_targets)

    dt = min(max(0.0, float(dt_sec)), float(max_dt_sec))
    compensated: List[TrackedTarget] = []
    for r in radar_targets:
        if not getattr(r, "valid", True):
            compensated.append(r)
            continue
        d = float(getattr(r, "distance_m", getattr(r, "distance", 0.0)))
        v_kmh = float(getattr(r, "speed_kmh", 0.0))
        v_mps = v_kmh / 3.6
        if d <= 0.15 or abs(v_mps) < 0.3:
            compensated.append(r)
            continue

        new_d = max(0.15, d + v_mps * dt)
        scale = new_d / d
        rx = float(getattr(r, "x_m", getattr(r, "x", 0.0)))
        ry = float(getattr(r, "y_m", getattr(r, "y", 0.0)))
        new_x = rx * scale
        new_y = ry * scale
        c_mps = float(getattr(r, "closing_speed_mps", -v_mps))
        new_ttc = (new_d / c_mps) if c_mps > 0.3 else getattr(r, "ttc_sec", getattr(r, "ttc_s", None))

        compensated.append(TrackedTarget(
            target_id=int(getattr(r, "target_id", getattr(r, "id", 0))),
            x_m=new_x,
            y_m=new_y,
            speed_kmh=v_kmh,
            valid=True,
            resolution=int(getattr(r, "resolution", 0)),
            closing_speed_mps=c_mps,
            ttc_sec=new_ttc,
            age_frames=int(getattr(r, "age_frames", 1)),
        ))
    return compensated


def assess_camera_visibility(
    frame: Optional[np.ndarray],
    blur_thresh: float = 45.0,
    dark_thresh: float = 32.0
) -> Tuple[str, float, float]:
    """
    Đánh giá chất lượng tầm nhìn của Camera:
    - NORMAL: ảnh rõ nét, đủ sáng
    - FOG_BLUR: sương mù / mờ ống kính (phương sai Laplacian thấp)
    - LOW_LIGHT: quá tối / ngược sáng mạnh (độ sáng trung bình thấp)
    """
    if frame is None or frame.size == 0:
        return ("LOW_LIGHT", 0.0, 0.0)

    h, w = frame.shape[:2]
    sample = cv2.resize(frame, (320, 180), interpolation=cv2.INTER_AREA) if (w > 320 or h > 180) else frame
    gray = cv2.cvtColor(sample, cv2.COLOR_BGR2GRAY) if sample.ndim == 3 else sample
    sharpness = float(cv2.Laplacian(gray, cv2.CV_64F).var())
    brightness = float(gray.mean())

    if brightness < dark_thresh:
        return ("LOW_LIGHT", sharpness, brightness)
    if sharpness < blur_thresh:
        return ("FOG_BLUR", sharpness, brightness)
    return ("NORMAL", sharpness, brightness)


def apply_fog_simulation(frame: np.ndarray) -> np.ndarray:
    """Tạo hiệu ứng sương mù / mờ ống kính (dùng kiểm thử chế độ dự phòng ưu tiên Radar)."""
    if frame is None or frame.size == 0:
        return frame
    blurred = cv2.GaussianBlur(frame, (31, 31), 0)
    veil = np.full_like(frame, (175, 182, 190))
    return cv2.addWeighted(blurred, 0.42, veil, 0.58, 0)


def _hungarian_assign_fusion(cost_matrix: np.ndarray, max_valid_cost: float = 1e5) -> List[Tuple[int, int]]:
    """Thuật toán Hungarian tối ưu ghép cặp 1-1 toàn cục cho Sensor Fusion."""
    cost = np.asarray(cost_matrix, dtype=np.float64)
    if cost.size == 0 or cost.shape[0] == 0 or cost.shape[1] == 0:
        return []

    n_rows, n_cols = cost.shape
    transposed = False
    if n_rows > n_cols:
        cost = cost.T
        n_rows, n_cols = cost.shape
        transposed = True

    u = np.zeros(n_rows + 1, dtype=np.float64)
    v = np.zeros(n_cols + 1, dtype=np.float64)
    p = np.zeros(n_cols + 1, dtype=np.int32)
    way = np.zeros(n_cols + 1, dtype=np.int32)

    for i in range(1, n_rows + 1):
        p[0] = i
        j0 = 0
        minv = np.full(n_cols + 1, np.inf, dtype=np.float64)
        used = np.zeros(n_cols + 1, dtype=bool)
        row_i = cost[i - 1]
        while True:
            used[j0] = True
            i0 = int(p[j0])
            delta = np.inf
            j1 = 0
            cur_row = cost[i0 - 1] if i0 > 0 else row_i
            for j in range(1, n_cols + 1):
                if not used[j]:
                    cur = float(cur_row[j - 1]) - u[i0] - v[j]
                    if cur < minv[j]:
                        minv[j] = cur
                        way[j] = j0
                    if minv[j] < delta:
                        delta = minv[j]
                        j1 = j
            for j in range(n_cols + 1):
                if used[j]:
                    u[p[j]] += delta
                    v[j] -= delta
                else:
                    minv[j] -= delta
            j0 = j1
            if p[j0] == 0:
                break
        while True:
            j1 = int(way[j0])
            p[j0] = p[j1]
            j0 = j1
            if j0 == 0:
                break

    pairs: List[Tuple[int, int]] = []
    for j in range(1, n_cols + 1):
        if p[j] > 0:
            r_idx = int(p[j] - 1)
            c_idx = int(j - 1)
            if float(cost[r_idx, c_idx]) < max_valid_cost:
                if transposed:
                    pairs.append((c_idx, r_idx))
                else:
                    pairs.append((r_idx, c_idx))
    return pairs


class IAssociator(ABC):
    """Giao diện Strategy Pattern cho bước tính ma trận chi phí ghép cặp Radar–Camera."""

    @property
    @abstractmethod
    def mode_name(self) -> str:
        """Tên chế độ ghép cặp đang sử dụng."""

    @abstractmethod
    def build_cost_matrix(
        self,
        projected_radar: List[Tuple[TrackedTarget, Optional[float]]],
        detections: List[Detection],
        frame_w: float,
        frame_h: float,
        inf_cost: float = 1e6,
    ) -> Tuple[np.ndarray, Optional[np.ndarray]]:
        """Trả về (cost_mat, prob_mat) phục vụ giải ghép cặp 1-1 Hungarian."""


class MahalanobisAssociator(IAssociator):
    """Chiến lược ghép cặp mặc định dựa trên khoảng cách Mahalanobis chuẩn hóa."""

    def __init__(
        self,
        hfov_deg: float = 65.0,
        offset_x_m: float = 0.0,
        offset_y_m: float = 0.0,
        invert_radar_x: bool = True,
    ):
        self.hfov_deg = float(hfov_deg)
        self.offset_x_m = float(offset_x_m)
        self.offset_y_m = float(offset_y_m)
        self.invert_radar_x = bool(invert_radar_x)

    @property
    def mode_name(self) -> str:
        return "mahalanobis"

    def update_calibration(
        self,
        hfov_deg: float,
        offset_x_m: float,
        offset_y_m: float,
        invert_radar_x: bool,
    ) -> None:
        self.hfov_deg = float(hfov_deg)
        self.offset_x_m = float(offset_x_m)
        self.offset_y_m = float(offset_y_m)
        self.invert_radar_x = bool(invert_radar_x)

    def build_cost_matrix(
        self,
        projected_radar: List[Tuple[TrackedTarget, Optional[float]]],
        detections: List[Detection],
        frame_w: float,
        frame_h: float,
        inf_cost: float = 1e6,
    ) -> Tuple[np.ndarray, Optional[np.ndarray]]:
        n_r = len(projected_radar)
        n_d = len(detections)
        cost_mat = np.full((n_r, n_d), inf_cost, dtype=np.float64)
        if n_r == 0 or n_d == 0:
            return cost_mat, None

        half_fov_rad = math.radians(max(10.0, self.hfov_deg) / 2.0)
        fx = (frame_w / 2.0) / math.tan(half_fov_rad)
        tan_sigma_theta = math.tan(math.radians(3.5))  # ~3.5 độ sai số góc HLK-LD2450

        for r_idx, (r, px) in enumerate(projected_radar):
            if px is None or not (-50 <= px <= frame_w + 50):
                continue

            cam_y = max(0.3, float(r.y) - self.offset_y_m)
            cam_x = (-float(r.x) if self.invert_radar_x else float(r.x)) - self.offset_x_m
            sigma_rad = max(22.0, fx * (1.0 + (cam_x / cam_y) ** 2) * tan_sigma_theta)

            for d_idx, det in enumerate(detections):
                cx = det.cx
                w_box = det.width
                sigma_cam = max(32.0, 0.38 * w_box)
                var_tot = sigma_rad * sigma_rad + sigma_cam * sigma_cam

                diff = abs(px - cx)
                maha_sq = (diff * diff) / var_tot
                gate_px = max(0.6 * w_box, 80.0)

                if (det.x1 - 45 <= px <= det.x2 + 45) and (maha_sq <= 4.5 or diff <= gate_px):
                    cost_mat[r_idx, d_idx] = maha_sq + 0.002 * diff

        return cost_mat, None


class MLPAssociator(IAssociator):
    """Chiến lược ghép cặp AI dùng PairwiseAssociationMLP, tự lùi về Mahalanobis khi lỗi."""

    def __init__(
        self,
        model: Optional[PairwiseAssociationMLP],
        fallback: MahalanobisAssociator,
    ):
        self.model = model
        self.fallback = fallback

    @property
    def mode_name(self) -> str:
        return "ai_mlp" if self.model is not None else self.fallback.mode_name

    def build_cost_matrix(
        self,
        projected_radar: List[Tuple[TrackedTarget, Optional[float]]],
        detections: List[Detection],
        frame_w: float,
        frame_h: float,
        inf_cost: float = 1e6,
    ) -> Tuple[np.ndarray, Optional[np.ndarray]]:
        if self.model is None:
            return self.fallback.build_cost_matrix(
                projected_radar, detections, frame_w, frame_h, inf_cost=inf_cost
            )
        try:
            return self.model.build_cost_matrix(
                projected_radar, detections, frame_w, frame_h, inf_cost=inf_cost
            )
        except Exception:
            return self.fallback.build_cost_matrix(
                projected_radar, detections, frame_w, frame_h, inf_cost=inf_cost
            )


class FusionEngine:
    """Bộ máy kết hợp đa cảm biến Radar + Camera (Strategy Pattern IAssociator + Hungarian 1-1)"""

    VEHICLE_CLASSES = {2, 3, 5, 7}  # Ô tô, Xe máy, Xe buýt, Xe tải

    def __init__(
        self,
        hfov_deg: float = 65.0,
        offset_x_m: float = 0.0,
        offset_y_m: float = 0.0,
        invert_radar_x: bool = True,
        yaw_offset_deg: float = 0.0,
        assoc_mode: str = "mahalanobis"
    ):
        self.hfov_deg = hfov_deg
        self.offset_x_m = offset_x_m
        self.offset_y_m = offset_y_m
        self.invert_radar_x = invert_radar_x
        self.yaw_offset_deg = float(yaw_offset_deg)
        self.assoc_mlp: Optional[PairwiseAssociationMLP] = PairwiseAssociationMLP.load_default()
        self._mahalanobis_associator = MahalanobisAssociator(
            hfov_deg=hfov_deg,
            offset_x_m=offset_x_m,
            offset_y_m=offset_y_m,
            invert_radar_x=invert_radar_x,
        )
        self._mlp_associator = MLPAssociator(
            model=self.assoc_mlp,
            fallback=self._mahalanobis_associator,
        )
        self.associator: IAssociator = self._mahalanobis_associator
        self.assoc_mode = "mahalanobis"
        self.set_assoc_mode(assoc_mode)
        self._last_assoc_conf: Dict[int, float] = {}
        self._threat_hold: Dict[int, Tuple[str, float]] = {}
        self._angle_hist: Dict[int, Tuple[float, float, float]] = {}
        self._person_rcs_memory: Dict[int, dict] = {}

    def set_assoc_mode(self, mode: str) -> None:
        """Chuyển đổi trực tiếp giữa 'ai_mlp' (MLPAssociator) và 'mahalanobis' (MahalanobisAssociator)."""
        want_ai = str(mode).lower() == "ai_mlp"
        if want_ai and self.assoc_mlp is not None:
            self.associator = self._mlp_associator
            self.assoc_mode = "ai_mlp"
        else:
            self.associator = self._mahalanobis_associator
            self.assoc_mode = "mahalanobis"

    def get_target_assoc_confidence(self, target_id: int) -> Optional[float]:
        return self._last_assoc_conf.get(target_id)

    def update_calibration(
        self,
        hfov_deg: float,
        offset_x_m: float,
        offset_y_m: float,
        invert_radar_x: bool,
        yaw_offset_deg: float = 0.0
    ):
        self.hfov_deg = float(hfov_deg)
        self.offset_x_m = float(offset_x_m)
        self.offset_y_m = float(offset_y_m)
        self.invert_radar_x = bool(invert_radar_x)
        self.yaw_offset_deg = float(yaw_offset_deg)
        self._mahalanobis_associator.update_calibration(
            hfov_deg=self.hfov_deg,
            offset_x_m=self.offset_x_m,
            offset_y_m=self.offset_y_m,
            invert_radar_x=self.invert_radar_x,
        )

    def _compute_angular_velocity(self, r: TrackedTarget, now: float) -> float:
        """Tính tốc độ góc phương vị (độ/giây) qua bộ lọc EMA để nhận biết mục tiêu cắt ngang."""
        rx = float(getattr(r, "x_m", getattr(r, "x", 0.0)))
        ry = float(getattr(r, "y_m", getattr(r, "y", 0.0)))
        ang = math.degrees(math.atan2(rx, max(0.05, ry)))

        prev = self._angle_hist.get(r.id)
        if prev is None:
            self._angle_hist[r.id] = (ang, now, 0.0)
            return 0.0

        last_ang, last_ts, last_omega = prev
        dt = now - last_ts
        if 0.01 <= dt <= 1.5:
            inst_omega = max(-180.0, min(180.0, (ang - last_ang) / dt))
            omega = 0.35 * inst_omega + 0.65 * last_omega
        elif dt > 1.5:
            omega = 0.0
        else:
            omega = last_omega

        self._angle_hist[r.id] = (ang, now, omega)
        return omega

    def get_angular_velocity(self, target_id: int) -> float:
        entry = self._angle_hist.get(target_id)
        return float(entry[2]) if entry is not None else 0.0

    def fuse(
        self,
        radar_targets: List[TrackedTarget],
        detections: List[Detection],
        frame_shape: Tuple[int, int],  # (h, w)
        warn_dist_m: float = 3.5,
        warn_ttc_s: float = 3.0,
        danger_dist_m: float = 1.8,
        danger_ttc_s: float = 1.8,
        radar_dt_sec: float = 0.0,
        now_ts: Optional[float] = None
    ) -> List[FusedObject]:
        """
        Thực hiện ghép cặp tối ưu toàn cục 1-1 bằng Mahalanobis + Hungarian Assignment,
        đồng bộ bù trễ chuyển động, giữ dấu người đi bộ khi bị che khuất RCS,
        và khử phản xạ radar trùng lặp trên cùng một thân xe.
        """
        now = float(now_ts) if now_ts is not None else time.monotonic()
        self._last_assoc_conf.clear()

        # Dọn bộ nhớ theo dõi cũ
        for k in [k for k, mem in self._person_rcs_memory.items() if now - mem["ts"] > 3.0]:
            del self._person_rcs_memory[k]
        for k in [k for k, (_, ts, _) in self._angle_hist.items() if now - ts > 4.0]:
            del self._angle_hist[k]

        if radar_dt_sec > 0.005 and radar_targets:
            radar_targets = compensate_radar_motion(radar_targets, radar_dt_sec)

        frame_h, frame_w = frame_shape[:2]
        fused_list: List[FusedObject] = []

        # Bước 1: Tính toán tọa độ chiếu px cho từng mục tiêu radar (có bù Yaw)
        projected_radar = []
        for r in radar_targets:
            px = project_radar_to_camera_x(
                x_m=r.x,
                y_m=r.y,
                frame_width=frame_w,
                hfov_deg=self.hfov_deg,
                offset_x_m=self.offset_x_m,
                offset_y_m=self.offset_y_m,
                invert_radar_x=self.invert_radar_x,
                yaw_offset_deg=self.yaw_offset_deg
            )
            projected_radar.append((r, px))

        # Bước 2: Xây ma trận chi phí qua Strategy Pattern (IAssociator) và giải Hungarian 1-1
        INF_COST = 1e6
        n_r = len(projected_radar)
        n_d = len(detections)
        cost_mat, prob_mat = self.associator.build_cost_matrix(
            projected_radar, detections, frame_w, frame_h, inf_cost=INF_COST
        )

        matched_radar = set()
        matched_det = set()
        associated_objects: List[FusedObject] = []

        if n_r > 0 and n_d > 0:
            for r_idx, d_idx in _hungarian_assign_fusion(cost_mat, max_valid_cost=1e5):
                matched_radar.add(r_idx)
                matched_det.add(d_idx)

                r, px = projected_radar[r_idx]
                det = detections[d_idx]

                # Đánh giá mức độ cảnh báo của đối tượng và tốc độ góc phương vị
                threat, color = self._evaluate_threat(r, warn_dist_m, warn_ttc_s, danger_dist_m, danger_ttc_s)
                omega_deg_s = self._compute_angular_velocity(r, now)

                # Chuẩn hiển thị Người vận hành: chỉ rõ TTC khi xe lên mức Đỏ do thời gian va chạm
                if threat == "DANGER" and r.ttc_s is not None and 0.0 < r.ttc_s <= danger_ttc_s:
                    label = f"{det.class_name} {r.distance:.1f} m | TTC {r.ttc_s:.1f}s"
                else:
                    label = f"{det.class_name} {r.distance:.1f} m"

                assoc_conf: Optional[float] = (
                    float(prob_mat[r_idx, d_idx]) if prob_mat is not None else None
                )
                if assoc_conf is not None:
                    self._last_assoc_conf[r.id] = assoc_conf

                fobj = FusedObject(
                    id=r.id,
                    detection=det,
                    radar_target=r,
                    projected_px=px,
                    is_associated=True,
                    threat_level=threat,
                    threat_color_bgr=color,
                    display_label=label,
                    sensor_mode="FUSED",
                    angular_vel_deg_s=omega_deg_s,
                    assoc_confidence=assoc_conf,
                )
                fused_list.append(fobj)
                associated_objects.append(fobj)

                # Ghi nhớ cự ly người đi bộ để hỗ trợ khi bị xe lớn che khuất phản xạ radar (Big RCS Masking)
                if getattr(det, "class_id", -1) == 0:
                    tid_det = getattr(det, "track_id", -1)
                    mem_key = int(tid_det) if tid_det >= 0 else (-100 - int(r.id))
                    self._person_rcs_memory[mem_key] = {
                        "cx": float(det.cx),
                        "cy": float(det.cy),
                        "distance": float(r.distance),
                        "radar_id": int(r.id),
                        "ts": now,
                        "threat": threat,
                    }

        # Bước 3: Thêm các mục tiêu Radar CHƯA ghép được (lọc bỏ phản xạ kép trên cùng 1 thân xe)
        for r_idx, (r, px) in enumerate(projected_radar):
            if r_idx in matched_radar:
                continue

            # Kiểm tra xem mục tiêu radar dư này có phải phản xạ đa đường từ chính chiếc xe đã ghép không
            is_multipath_dup = False
            if px is not None:
                for assoc in associated_objects:
                    adet = assoc.detection
                    arad = assoc.radar_target
                    if adet is None or arad is None:
                        continue
                    if adet.class_id not in self.VEHICLE_CLASSES:
                        continue
                    if adet.x1 <= px <= adet.x2:
                        dx_m = abs(float(r.x) - float(arad.x))
                        dy_m = abs(float(r.y) - float(arad.y))
                        dv_kmh = abs(float(r.speed_kmh) - float(arad.speed_kmh))
                        if dx_m <= 0.65 and dy_m <= 0.90 and dv_kmh <= 4.5:
                            is_multipath_dup = True
                            break
            if is_multipath_dup:
                continue

            threat, color = self._evaluate_threat(r, warn_dist_m, warn_ttc_s, danger_dist_m, danger_ttc_s)
            omega_deg_s = self._compute_angular_velocity(r, now)
            from config import format_speed_status
            speed_txt = format_speed_status(r.speed_kmh, getattr(r, 'closing_speed_mps', 0.0))
            parts = [f"Vật cản #{r.id}", f"{r.distance:.1f}m"]
            if speed_txt != "Đứng yên":
                parts.append(speed_txt)
            label = " | ".join(parts)
            fused_list.append(FusedObject(
                id=r.id,
                detection=None,
                radar_target=r,
                projected_px=px,
                is_associated=False,
                threat_level=threat,
                threat_color_bgr=color,
                display_label=label,
                sensor_mode="RADAR_ONLY",
                angular_vel_deg_s=omega_deg_s,
            ))

        # Bước 4: Thêm các nhận diện Camera CHƯA ghép được (kích hoạt giữ dấu Big RCS Masking cho Người nếu đứng cạnh xe lớn)
        vehicle_dets = [d for d in detections if getattr(d, "class_id", -1) in self.VEHICLE_CLASSES]
        for d_idx, det in enumerate(detections):
            if d_idx in matched_det:
                continue

            rcs_assist_mem = None
            if getattr(det, "class_id", -1) == 0 and vehicle_dets:
                near_vehicle = any(
                    min(det.x2, v.x2) > max(det.x1, v.x1) - 60.0
                    for v in vehicle_dets
                )
                if near_vehicle:
                    tid_det = getattr(det, "track_id", -1)
                    if tid_det >= 0 and int(tid_det) in self._person_rcs_memory:
                        cand = self._person_rcs_memory[int(tid_det)]
                        if now - cand["ts"] <= 2.0:
                            rcs_assist_mem = cand
                    if rcs_assist_mem is None:
                        best_dist_px = 90.0
                        for cand in self._person_rcs_memory.values():
                            if now - cand["ts"] <= 2.0:
                                dp = math.hypot(det.cx - cand["cx"], det.cy - cand["cy"])
                                if dp < best_dist_px:
                                    best_dist_px = dp
                                    rcs_assist_mem = cand

            if rcs_assist_mem is not None:
                est_d = float(rcs_assist_mem["distance"])
                is_warn = est_d <= warn_dist_m
                fused_list.append(FusedObject(
                    id=int(rcs_assist_mem["radar_id"]),
                    detection=det,
                    radar_target=None,
                    projected_px=None,
                    is_associated=False,
                    threat_level="WARN" if is_warn else "SAFE",
                    threat_color_bgr=(30, 200, 240) if is_warn else (60, 200, 60),
                    display_label=f"Người ~{est_d:.1f} m (Giữ dấu)",
                    sensor_mode="RCS_ASSIST",
                    angular_vel_deg_s=0.0,
                ))
            else:
                label = f"{det.class_name} (Chờ radar)"
                fused_list.append(FusedObject(
                    id=-1,
                    detection=det,
                    radar_target=None,
                    projected_px=None,
                    is_associated=False,
                    threat_level="SAFE",
                    threat_color_bgr=(140, 140, 140), # Xám trung tính
                    display_label=label,
                    sensor_mode="CAMERA_ONLY",
                    angular_vel_deg_s=0.0,
                ))

        return fused_list

    def deduplicate_radar_by_detections(
        self,
        radar_targets: List[TrackedTarget],
        detections: List[Detection],
        frame_shape: Tuple[int, int],
    ) -> List[TrackedTarget]:
        """
        Loại bỏ các phản xạ đa đường (2 chấm radar trên cùng 1 thân xe) khi Camera xác nhận
        chỉ có 1 phương tiện nằm tại vùng đó, giúp đồng bộ đếm giữa Camera và Radar Canvas.
        """
        if len(radar_targets) <= 1 or not detections:
            return list(radar_targets)

        frame_h, frame_w = frame_shape[:2]
        half_fov_rad = math.radians(max(10.0, self.hfov_deg) / 2.0)
        fx = (frame_w / 2.0) / math.tan(half_fov_rad)
        tan_sigma_theta = math.tan(math.radians(3.5))

        proj = [
            project_radar_to_camera_x(
                x_m=r.x, y_m=r.y, frame_width=frame_w,
                hfov_deg=self.hfov_deg, offset_x_m=self.offset_x_m,
                offset_y_m=self.offset_y_m, invert_radar_x=self.invert_radar_x,
                yaw_offset_deg=self.yaw_offset_deg,
            )
            for r in radar_targets
        ]

        INF_COST = 1e6
        cost_mat = np.full((len(radar_targets), len(detections)), INF_COST, dtype=np.float64)
        for r_idx, (r, px) in enumerate(zip(radar_targets, proj)):
            if px is None or not (-50 <= px <= frame_w + 50):
                continue
            cam_y = max(0.3, float(r.y) - self.offset_y_m)
            cam_x = (-float(r.x) if self.invert_radar_x else float(r.x)) - self.offset_x_m
            sigma_rad = max(22.0, fx * (1.0 + (cam_x / cam_y) ** 2) * tan_sigma_theta)
            for d_idx, det in enumerate(detections):
                sigma_cam = max(32.0, 0.38 * det.width)
                diff = abs(px - det.cx)
                maha_sq = (diff * diff) / (sigma_rad * sigma_rad + sigma_cam * sigma_cam)
                if (det.x1 - 45 <= px <= det.x2 + 45) and (maha_sq <= 4.5 or diff <= max(0.6 * det.width, 80.0)):
                    cost_mat[r_idx, d_idx] = maha_sq + 0.002 * diff

        matched = _hungarian_assign_fusion(cost_mat, max_valid_cost=1e5)
        matched_r_map = {r_idx: d_idx for r_idx, d_idx in matched}
        suppressed = set()

        for r_idx, (r, px) in enumerate(zip(radar_targets, proj)):
            if r_idx in matched_r_map or px is None:
                continue
            for mr_idx, md_idx in matched_r_map.items():
                adet = detections[md_idx]
                if adet.class_id not in self.VEHICLE_CLASSES:
                    continue
                if adet.x1 <= px <= adet.x2:
                    arad = radar_targets[mr_idx]
                    if (
                        abs(float(r.x) - float(arad.x)) <= 0.65
                        and abs(float(r.y) - float(arad.y)) <= 0.90
                        and abs(float(r.speed_kmh) - float(arad.speed_kmh)) <= 4.5
                    ):
                        suppressed.add(r_idx)
                        break

        return [r for i, r in enumerate(radar_targets) if i not in suppressed]

    def _evaluate_threat(
        self,
        r: TrackedTarget,
        warn_dist_m: float,
        warn_ttc_s: float,
        danger_dist_m: float,
        danger_ttc_s: float
    ) -> Tuple[str, Tuple[int, int, int]]:
        """Xác định màu và cấp cảnh báo cho từng mục tiêu đơn lẻ (có hysteresis chống nháy Đỏ/Vàng)"""
        # Vật đứng yên (closing_speed_mps <= 0.3): không được ra DANGER, tối đa WARN nếu < 1.8m
        is_closing = r.closing_speed_mps is not None and r.closing_speed_mps > 0.3

        raw_threat = "SAFE"
        raw_color: Tuple[int, int, int] = (60, 200, 60)

        # DANGER (Đỏ): tiến lại gần và (khoảng cách <= danger_dist hoặc TTC <= danger_ttc)
        if is_closing and (r.distance <= danger_dist_m or (r.ttc_s is not None and r.ttc_s <= danger_ttc_s)):
            raw_threat = "DANGER"
            raw_color = (40, 40, 230)
        elif r.distance <= warn_dist_m or (r.ttc_s is not None and r.ttc_s <= warn_ttc_s):
            raw_threat = "WARN"
            raw_color = (30, 200, 240)

        now = time.monotonic()
        # Dọn dẹp trạng thái cũ quá 4s
        if len(self._threat_hold) > 16:
            stale = [k for k, (_, ts) in self._threat_hold.items() if now - ts > 4.0]
            for k in stale:
                del self._threat_hold[k]

        if raw_threat == "DANGER":
            self._threat_hold[r.id] = ("DANGER", now)
            return raw_threat, raw_color

        prev = self._threat_hold.get(r.id)
        if prev is not None:
            prev_lvl, prev_ts = prev
            if prev_lvl == "DANGER" and (now - prev_ts) < 0.8 and r.distance <= warn_dist_m:
                return "DANGER", (40, 40, 230)

        self._threat_hold[r.id] = (raw_threat, now)
        return raw_threat, raw_color


def draw_fused_annotations(
    frame: np.ndarray,
    fused_objects: List[FusedObject],
    selected_target_id: Optional[int] = None,
    camera_degraded: bool = False,
    calibration_overlay: bool = False
) -> np.ndarray:
    """
    Vẽ khung chữ nhật nhận diện và nhãn thông số lên khung hình camera.
    - Ở điều kiện bình thường (camera_degraded=False): không vẽ hộp ảo cho mục tiêu chỉ có trên radar.
    - Khi Camera bị mờ/tối (camera_degraded=True): vẽ tâm định vị & vạch radar dự phòng lên ảnh.
    - Khi bật calibration_overlay=True: vẽ trục tâm 0° và vạch chiếu tọa độ Radar (px) để căn chỉnh HFOV/Offset/Yaw.
    """
    out = frame.copy()
    fh, fw = out.shape[:2]

    if calibration_overlay:
        cx_mid = fw // 2
        for yy in range(0, fh, 18):
            cv2.line(out, (cx_mid, yy), (cx_mid, min(fh - 1, yy + 9)), (148, 163, 184), 1)
        cv2.putText(out, "0 deg", (cx_mid + 6, 22), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (203, 213, 225), 1, cv2.LINE_AA)

        for obj in fused_objects:
            if obj.radar_target is None or obj.projected_px is None:
                continue
            px_i = int(round(obj.projected_px))
            if 0 <= px_i < fw:
                for yy in range(28, fh - 28, 16):
                    cv2.line(out, (px_i, yy), (px_i, min(fh - 28, yy + 8)), (250, 210, 50), 2)
                tag = f"R#{obj.id} ({obj.radar_target.x:+.1f},{obj.radar_target.y:.1f}m)"
                tx = max(6, min(fw - 170, px_i - 65))
                cv2.putText(out, tag, (tx, fh - 12), cv2.FONT_HERSHEY_SIMPLEX, 0.52, (250, 220, 60), 2, cv2.LINE_AA)

    for obj in fused_objects:
        det = obj.detection
        if det is None:
            if not camera_degraded or obj.radar_target is None or obj.projected_px is None:
                continue
            proj_x = int(max(10, min(fw - 10, round(obj.projected_px))))
            cy = int(fh * 0.56)
            color = obj.threat_color_bgr
            # Vẽ trục định vị Radar dự phòng khi tầm nhìn camera suy giảm
            for yy in range(int(fh * 0.28), int(fh * 0.84), 16):
                cv2.line(out, (proj_x, yy), (proj_x, min(int(fh * 0.84), yy + 9)), color, 2)
            cv2.circle(out, (proj_x, cy), 14, color, 2)
            cv2.circle(out, (proj_x, cy), 5, color, -1)
            fallback_lbl = f"Radar #{obj.id}: {obj.radar_target.distance:.1f} m (Dự phòng)"
            if _TTF_FONT is not None:
                try:
                    bbox = _TTF_FONT.getbbox(fallback_lbl)
                    tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
                    pw, ph = tw + 16, th + 10
                    lx1 = max(4, min(fw - pw - 4, proj_x - pw // 2))
                    ly1 = max(4, cy - 24 - ph)
                    patch = Image.new("RGB", (pw, ph), color=(18, 22, 28))
                    ImageDraw.Draw(patch).text((8, 4), fallback_lbl, font=_TTF_FONT, fill=(255, 255, 255))
                    out[ly1:ly1 + ph, lx1:lx1 + pw] = np.array(patch)[:, :, ::-1]
                    cv2.rectangle(out, (lx1, ly1), (lx1 + pw, ly1 + ph), color, 2)
                except Exception:
                    cv2.putText(out, fallback_lbl, (max(8, proj_x - 80), max(24, cy - 22)), cv2.FONT_HERSHEY_SIMPLEX, 0.55, color, 2)
            else:
                cv2.putText(out, fallback_lbl, (max(8, proj_x - 80), max(24, cy - 22)), cv2.FONT_HERSHEY_SIMPLEX, 0.55, color, 2)
            continue

        x1, y1, x2, y2 = det.as_xyxy()
        color = obj.threat_color_bgr
        is_selected = (obj.id == selected_target_id) and (obj.id != -1)

        # Viền hộp nhận diện: nét đứt nếu giữ dấu RCS hoặc liền nét 2-3px
        thickness = 3 if is_selected else 2
        if getattr(obj, "sensor_mode", "FUSED") == "RCS_ASSIST":
            for sx in range(x1, x2, 14):
                cv2.line(out, (sx, y1), (min(x2, sx + 8), y1), color, thickness)
                cv2.line(out, (sx, y2), (min(x2, sx + 8), y2), color, thickness)
            for sy in range(y1, y2, 14):
                cv2.line(out, (x1, sy), (x1, min(y2, sy + 8)), color, thickness)
                cv2.line(out, (x2, sy), (x2, min(y2, sy + 8)), color, thickness)
        else:
            cv2.rectangle(out, (x1, y1), (x2, y2), color, thickness)

        # Dấu hiệu mục tiêu đang được chọn (corner brackets nổi bật)
        if is_selected:
            corner_len = min(20, (x2 - x1) // 4, (y2 - y1) // 4)
            # 4 góc nổi bật màu trắng/cyan
            sel_color = (255, 255, 255)
            cv2.line(out, (x1, y1), (x1 + corner_len, y1), sel_color, 4)
            cv2.line(out, (x1, y1), (x1, y1 + corner_len), sel_color, 4)
            cv2.line(out, (x2, y1), (x2 - corner_len, y1), sel_color, 4)
            cv2.line(out, (x2, y1), (x2, y1 + corner_len), sel_color, 4)
            cv2.line(out, (x1, y2), (x1 + corner_len, y2), sel_color, 4)
            cv2.line(out, (x1, y2), (x1, y2 - corner_len), sel_color, 4)
            cv2.line(out, (x2, y2), (x2 - corner_len, y2), sel_color, 4)
            cv2.line(out, (x2, y2), (x2, y2 - corner_len), sel_color, 4)

        # Thanh tiêu đề nhãn (Pill label) - Chỉ hiển thị khi có nhãn chữ (đã ghép số đo cự ly)
        label = obj.display_label
        if label:
            # Đo kích thước chữ chuẩn xác
            if _TTF_FONT is not None:
                try:
                    bbox = _TTF_FONT.getbbox(label)
                    txt_w = bbox[2] - bbox[0]
                    txt_h = bbox[3] - bbox[1]
                except Exception:
                    font = cv2.FONT_HERSHEY_SIMPLEX
                    (txt_w, txt_h), _ = cv2.getTextSize(label, font, 0.7, 2)
            else:
                font = cv2.FONT_HERSHEY_SIMPLEX
                (txt_w, txt_h), _ = cv2.getTextSize(label, font, 0.7, 2)

            pill_h = txt_h + 10
            pill_w = txt_w + 18

            if y1 - pill_h < 0:
                label_y1 = y1
                label_y2 = y1 + pill_h
            else:
                label_y1 = y1 - pill_h
                label_y2 = y1
            label_x1 = x1
            label_x2 = min(frame.shape[1], x1 + pill_w)

            patch_w = max(10, label_x2 - label_x1)
            patch_h = max(10, label_y2 - label_y1)

            # Chữ nhãn: ưu tiên TrueType Font Bold nếu có để hiển thị sắc nét rõ ràng
            if _TTF_FONT is not None and patch_w > 0 and patch_h > 0:
                try:
                    patch = Image.new('RGB', (patch_w, patch_h), color=(18, 22, 28))
                    draw = ImageDraw.Draw(patch)
                    draw.text((8, 4), label, font=_TTF_FONT, fill=(255, 255, 255))
                    patch_bgr = np.array(patch)[:, :, ::-1]
                    out[label_y1:label_y2, label_x1:label_x2] = patch_bgr
                    cv2.rectangle(out, (label_x1, label_y1), (label_x2, label_y2), color, 2)
                except Exception:
                    cv2.rectangle(out, (label_x1, label_y1), (label_x2, label_y2), (18, 22, 28), -1)
                    cv2.rectangle(out, (label_x1, label_y1), (label_x2, label_y2), color, 2)
                    cv2.putText(out, label, (label_x1 + 6, label_y2 - 6), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (255, 255, 255), 2, cv2.LINE_AA)
            else:
                cv2.rectangle(out, (label_x1, label_y1), (label_x2, label_y2), (18, 22, 28), -1)
                cv2.rectangle(out, (label_x1, label_y1), (label_x2, label_y2), color, 2)
                cv2.putText(out, label, (label_x1 + 6, label_y2 - 6), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (255, 255, 255), 2, cv2.LINE_AA)

        # Nếu có điểm chiếu radar px, vẽ chấm định vị nhỏ ở đáy hộp để kiểm tra trực quan
        if obj.projected_px is not None and obj.is_associated:
            proj_x = int(round(obj.projected_px))
            if 0 <= proj_x < frame.shape[1]:
                cv2.circle(out, (proj_x, y2), 4, color, -1)
                cv2.circle(out, (proj_x, y2), 5, (255, 255, 255), 1)

    return out
