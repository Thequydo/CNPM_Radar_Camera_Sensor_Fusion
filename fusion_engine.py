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
from functools import lru_cache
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
try:
    from depth_worker import sample_box_relative_depth
except Exception:
    sample_box_relative_depth = None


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
    assoc_confidence: Optional[float] = None  # Xác suất ghép cặp (nếu có)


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
        depth_map: Optional[np.ndarray] = None,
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
        self._last_det_z_rel: List[Optional[float]] = []
        self._last_overlap_host_persons: set = set()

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
        depth_map: Optional[np.ndarray] = None,
        track_history: Optional[Dict[int, dict]] = None,
    ) -> Tuple[np.ndarray, Optional[np.ndarray]]:
        n_r = len(projected_radar)
        n_d = len(detections)
        cost_mat = np.full((n_r, n_d), inf_cost, dtype=np.float64)
        self._last_det_z_rel = [None] * n_d
        self._last_overlap_host_persons = set()
        if n_r == 0 or n_d == 0:
            return cost_mat, None

        half_fov_rad = math.radians(max(10.0, self.hfov_deg) / 2.0)
        fx = (frame_w / 2.0) / math.tan(half_fov_rad)
        tan_sigma_theta = math.tan(math.radians(3.5))  # ~3.5 độ sai số góc HLK-LD2450

        # Lấy độ sâu tương đối (Depth Anything V2: z_rel càng lớn = càng gần) cho từng khung bao
        # CHỈ dùng để phân biệt thứ tự trước – sau, TUYỆT ĐỐI không quy đổi thành số mét ảo.
        # Khi một khung lớn (vd: Người) bị khung nhỏ chồng lên (vd: Sách/Cặp giơ phía trước),
        # loại trừ vùng khung nhỏ để đo đúng độ sâu bề mặt thật của chủ thể phía sau.
        det_z_rel: List[Optional[float]] = [None] * n_d
        if depth_map is not None and sample_box_relative_depth is not None:
            ih, iw = int(frame_h), int(frame_w)
            areas = [max(1.0, d.width * d.height) for d in detections]
            for d_idx, det in enumerate(detections):
                excl: List[Tuple[float, float, float, float]] = []
                for o_idx, odet in enumerate(detections):
                    if o_idx == d_idx or areas[o_idx] > 0.85 * areas[d_idx]:
                        continue
                    ix1 = max(det.x1, odet.x1)
                    iy1 = max(det.y1, odet.y1)
                    ix2 = min(det.x2, odet.x2)
                    iy2 = min(det.y2, odet.y2)
                    if ix2 > ix1 and iy2 > iy1:
                        inter = (ix2 - ix1) * (iy2 - iy1)
                        if (inter / areas[o_idx]) >= 0.25:
                            excl.append((odet.x1, odet.y1, odet.x2, odet.y2))
                det_z_rel[d_idx] = sample_box_relative_depth(
                    depth_map,
                    (det.x1, det.y1, det.x2, det.y2),
                    (ih, iw),
                    percentile=50.0 if excl else 70.0,
                    exclude_boxes_xyxy=excl or None,
                )
        self._last_det_z_rel = det_z_rel

        # Phân tách rõ 2 tập vật chồng lên khung Người:
        # - overlap_fg_to_hosts: chồng hình học lên Người (chưa chắc trước hay sau)
        # - verified_fg_to_hosts: được Depth Anything V2 xác nhận thực sự ở TRƯỚC Người (z_fg >= 1.05 * z_p)
        core_traffic_ids = {0, 1, 2, 3, 5, 7}
        person_indices = [i for i, d in enumerate(detections) if getattr(d, "class_id", -1) == 0]
        overlap_fg_to_hosts: Dict[int, List[int]] = {}
        verified_fg_to_hosts: Dict[int, List[int]] = {}
        confirmed_bg_behind_person: set = set()
        for d_idx, det in enumerate(detections):
            if getattr(det, "class_id", -1) in core_traffic_ids:
                continue
            d_area = max(1.0, det.width * det.height)
            if max(det.width, det.height) < 24.0 or min(det.width, det.height) < 10.0:
                continue
            ov_hosts: List[int] = []
            ver_hosts: List[int] = []
            for p_idx in person_indices:
                pdet = detections[p_idx]
                p_area = max(1.0, pdet.width * pdet.height)
                ix1 = max(det.x1, pdet.x1)
                iy1 = max(det.y1, pdet.y1)
                ix2 = min(det.x2, pdet.x2)
                iy2 = min(det.y2, pdet.y2)
                if ix2 > ix1 and iy2 > iy1:
                    inter = (ix2 - ix1) * (iy2 - iy1)
                    if (inter / d_area) >= 0.25 and d_area <= 0.85 * p_area:
                        ov_hosts.append(p_idx)
                        z_fg = det_z_rel[d_idx]
                        z_p = det_z_rel[p_idx]
                        if z_fg is not None and z_p is not None:
                            if z_fg >= z_p * 1.05:
                                ver_hosts.append(p_idx)
                            elif z_fg <= z_p * 0.95:
                                confirmed_bg_behind_person.add(d_idx)
            if ov_hosts:
                overlap_fg_to_hosts[d_idx] = ov_hosts
                self._last_overlap_host_persons.update(ov_hosts)
            if ver_hosts:
                verified_fg_to_hosts[d_idx] = ver_hosts

        def _normalized_ranks(pairs_idx_val: List[Tuple[int, float]], reverse: bool = False) -> Dict[int, float]:
            ordered = sorted(pairs_idx_val, key=lambda kv: kv[1], reverse=reverse)
            k = len(ordered)
            if k <= 1:
                return {ordered[0][0]: 0.0} if k == 1 else {}
            return {idx: rank_pos / float(k - 1) for rank_pos, (idx, _) in enumerate(ordered)}

        for r_idx, (r, px) in enumerate(projected_radar):
            if px is None or not (-50 <= px <= frame_w + 50):
                continue

            cam_y = max(0.3, float(r.y) - self.offset_y_m)
            cam_x = (-float(r.x) if self.invert_radar_x else float(r.x)) - self.offset_x_m
            sigma_rad = max(22.0, fx * (1.0 + (cam_x / cam_y) ** 2) * tan_sigma_theta)
            d_now = float(r.distance)
            closing_now = float(getattr(r, "closing_speed_mps", 0.0) or 0.0)
            prev_hist = (track_history or {}).get(int(r.id))

            # Kiểm tra ràng buộc thứ tự gần – xa khi có >= 2 mục tiêu Radar và >= 2 đối tượng Camera
            # cùng nằm trên một hành lang góc phương vị (bất biến 100% theo thứ tự mảng đầu vào!).
            beam_radars = [
                j for j, (rj, pxj) in enumerate(projected_radar)
                if pxj is not None and abs(pxj - px) <= 130.0
            ]
            beam_dets_z = [
                d for d, det in enumerate(detections)
                if det_z_rel[d] is not None and (det.x1 - 45.0) <= px <= (det.x2 + 45.0)
            ]
            use_rank_coupling = False
            r_rank_val = 0.0
            d_rank_map: Dict[int, float] = {}
            if len(beam_radars) >= 2 and len(beam_dets_z) >= 2:
                r_dists = [float(projected_radar[j][0].distance) for j in beam_radars]
                d_zs = [float(det_z_rel[d]) for d in beam_dets_z]
                if (max(r_dists) - min(r_dists)) >= 0.25 and (max(d_zs) / max(1e-6, min(d_zs))) >= 1.05:
                    use_rank_coupling = True
                    r_rank_map = _normalized_ranks(
                        [(j, float(projected_radar[j][0].distance)) for j in beam_radars],
                        reverse=False,  # cự ly nhỏ nhất -> rank 0.0 (gần nhất)
                    )
                    d_rank_map = _normalized_ranks(
                        [(d, float(det_z_rel[d])) for d in beam_dets_z],
                        reverse=True,   # z_rel lớn nhất -> rank 0.0 (gần nhất)
                    )
                    r_rank_val = r_rank_map[r_idx]

            # Quyết định chế độ ghép đơn mục tiêu dựa trên bằng chứng vật lý (KHÔNG cướp cự ly mù quáng):
            # Dùng mốc tích lũy host_person_dist_m (không bị trượt dần theo EMA nhiều khung) để phát hiện bước nhảy cự ly >= 0.25m.
            fg_mode = "NEUTRAL"
            if not use_rank_coupling:
                if prev_hist is not None:
                    prev_cls = int(prev_hist.get("class_id", -1))
                    prev_dist = float(prev_hist.get("dist_m", d_now))
                    host_p_dist = prev_hist.get("host_person_dist_m")
                    ref_person_dist = float(host_p_dist) if host_p_dist is not None else prev_dist
                    if prev_cls == 0:
                        if (ref_person_dist - d_now) >= 0.25 and d_now <= 2.2:
                            fg_mode = "ALLOW_FG"
                        else:
                            fg_mode = "KEEP_PERSON"
                    else:
                        if host_p_dist is not None and abs(d_now - float(host_p_dist)) <= 0.20 and (d_now - prev_dist) >= 0.25:
                            fg_mode = "KEEP_PERSON"
                        elif d_now <= 2.2 and (host_p_dist is None or d_now <= float(host_p_dist) - 0.20):
                            fg_mode = "ALLOW_FG"
                else:
                    # Khung khởi tạo (chưa có lịch sử track): chỉ cho phép ưu tiên vật tiền cảnh khi thực sự ở gần
                    has_ver_fg_on_beam = any(
                        (detections[fi].x1 - 30.0) <= px <= (detections[fi].x2 + 30.0)
                        for fi in verified_fg_to_hosts
                    )
                    has_ov_fg_on_beam = any(
                        (detections[fi].x1 - 30.0) <= px <= (detections[fi].x2 + 30.0)
                        for fi in overlap_fg_to_hosts
                        if fi not in confirmed_bg_behind_person
                    )
                    if has_ver_fg_on_beam and d_now <= 1.5:
                        fg_mode = "ALLOW_FG"
                    elif has_ov_fg_on_beam and depth_map is None and d_now <= 1.1 and closing_now >= 0.30:
                        fg_mode = "ALLOW_FG"

            # Xác định tập vật tiền cảnh hợp lệ và tập Người đứng sau tương ứng khi ALLOW_FG
            allowed_fg_indices = set()
            penalized_persons = set()
            if fg_mode == "ALLOW_FG":
                fg_source = verified_fg_to_hosts if depth_map is not None else overlap_fg_to_hosts
                for fg_idx, hosts in fg_source.items():
                    if fg_idx in confirmed_bg_behind_person:
                        continue
                    fg_det = detections[fg_idx]
                    if (fg_det.x1 - 30.0) <= px <= (fg_det.x2 + 30.0):
                        allowed_fg_indices.add(fg_idx)
                        penalized_persons.update(hosts)

            # Đối với chế độ đơn mục tiêu NEUTRAL (không có vật tiền cảnh được phép cướp cự ly):
            # chỉ dùng Depth để phạt nền phía sau (vd: Ghế sau Người), KHÔNG phạt chủ thể Người bởi vật cầm tay chưa được phép.
            non_fg_beam_z = [
                det_z_rel[i]
                for i, det in enumerate(detections)
                if det_z_rel[i] is not None
                and (det.x1 - 35.0) <= px <= (det.x2 + 35.0)
                and (i not in overlap_fg_to_hosts or i in allowed_fg_indices)
            ]
            max_non_fg_z = max(non_fg_beam_z) if len(non_fg_beam_z) >= 2 else None

            for d_idx, det in enumerate(detections):
                cx = det.cx
                w_box = det.width
                sigma_cam = max(32.0, 0.38 * w_box)
                var_tot = sigma_rad * sigma_rad + sigma_cam * sigma_cam

                diff = abs(px - cx)
                maha_sq = (diff * diff) / var_tot
                gate_px = max(0.8 * w_box, 120.0)

                if (det.x1 - 95 <= px <= det.x2 + 95) and (maha_sq <= 6.5 or diff <= gate_px):
                    base_cost = maha_sq + 0.002 * diff
                    if use_rank_coupling and d_idx in d_rank_map:
                        # Ràng buộc nhất quán thứ tự gần – xa giữa Radar và Depth Anything V2 (bất biến thứ tự đầu vào)
                        base_cost = base_cost + 5.0 * abs(r_rank_val - d_rank_map[d_idx])
                    elif fg_mode == "KEEP_PERSON":
                        if getattr(det, "class_id", -1) == 0:
                            base_cost = base_cost * 0.55
                        elif d_idx in overlap_fg_to_hosts:
                            base_cost = base_cost + 2.5
                    elif fg_mode == "ALLOW_FG":
                        if d_idx in allowed_fg_indices:
                            base_cost = base_cost * 0.30
                        elif d_idx in penalized_persons:
                            base_cost = base_cost + 2.2
                    else:
                        # NEUTRAL: không cho vật chồng nhỏ ở cự ly > 1.5m tự cướp số đo của Người;
                        # đồng thời vẫn phạt vật ở nền phía sau (vd: Ghế phía sau Người).
                        if d_idx in overlap_fg_to_hosts and d_now > 1.5:
                            base_cost = base_cost + 1.5
                        elif d_idx in confirmed_bg_behind_person:
                            base_cost = base_cost + 1.8
                        elif max_non_fg_z is not None and det_z_rel[d_idx] is not None and (det.x1 - 35.0) <= px <= (det.x2 + 35.0):
                            if det_z_rel[d_idx] < max_non_fg_z * 0.85:
                                base_cost = base_cost + 1.6
                            elif det_z_rel[d_idx] >= max_non_fg_z * 0.97:
                                base_cost = max(0.0, base_cost - 0.35)

                    # Duy trì liên kết liên tục theo cặp (radar_id, detection.track_id) khi không mâu thuẫn vật lý
                    if prev_hist is not None and fg_mode != "ALLOW_FG":
                        prev_tid = int(prev_hist.get("det_track_id", -1))
                        det_tid = int(getattr(det, "track_id", -1))
                        if prev_tid >= 0 and det_tid >= 0 and int(getattr(det, "class_id", -1)) == int(prev_hist.get("class_id", -1)):
                            if det_tid == prev_tid:
                                base_cost = max(0.0, base_cost - 0.45)
                            else:
                                base_cost = base_cost + 0.45
                    cost_mat[r_idx, d_idx] = base_cost

        return cost_mat, None


class FusionEngine:
    """Bộ máy kết hợp đa cảm biến Radar + Camera (Mahalanobis + Hungarian 1-1)"""

    VEHICLE_CLASSES = {2, 3, 5, 7}  # Ô tô, Xe máy, Xe buýt, Xe tải

    def __init__(
        self,
        hfov_deg: float = 65.0,
        offset_x_m: float = 0.0,
        offset_y_m: float = 0.0,
        invert_radar_x: bool = True,
        yaw_offset_deg: float = 0.0,
    ):
        self.hfov_deg = hfov_deg
        self.offset_x_m = offset_x_m
        self.offset_y_m = offset_y_m
        self.invert_radar_x = invert_radar_x
        self.yaw_offset_deg = float(yaw_offset_deg)
        self._mahalanobis_associator = MahalanobisAssociator(
            hfov_deg=hfov_deg,
            offset_x_m=offset_x_m,
            offset_y_m=offset_y_m,
            invert_radar_x=invert_radar_x,
        )
        self.associator: IAssociator = self._mahalanobis_associator
        self._last_assoc_conf: Dict[int, float] = {}
        self._threat_hold: Dict[int, Tuple[str, float]] = {}
        self._angle_hist: Dict[int, Tuple[float, float, float]] = {}
        self._person_rcs_memory: Dict[int, dict] = {}
        self._radar_assoc_history: Dict[int, dict] = {}

    def reset_tracking(self):
        """Xóa liên kết giữa hai phiên đo hoặc sau khi radar mất tín hiệu."""
        self._radar_assoc_history.clear()
        self._person_rcs_memory.clear()
        self._threat_hold.clear()
        self._angle_hist.clear()
        self._last_assoc_conf.clear()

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
        now_ts: Optional[float] = None,
        depth_map: Optional[np.ndarray] = None,
        depth_ts: Optional[float] = None,
        det_ts: Optional[float] = None,
        radar_ts: Optional[float] = None,
        max_radar_age_sec: float = 0.30,
        max_det_age_sec: float = 0.35,
        max_depth_age_sec: float = 0.45,
        max_depth_det_skew_sec: float = 0.35,
    ) -> List[FusedObject]:
        """
        Thực hiện ghép cặp tối ưu toàn cục 1-1 bằng Mahalanobis + Hungarian Assignment,
        kiểm soát thời hạn dữ liệu của cả 3 luồng (Radar <= 300ms, YOLO <= 350ms, Depth <= 450ms),
        ràng buộc thứ tự gần–xa, từ chối ghép khi mơ hồ (kể cả hoán vị 2-2 cùng phương vị),
        duy trì track_id, giữ dấu người đi bộ khi bị che khuất RCS, và khử phản xạ trùng trên thân xe.
        """
        now = float(now_ts) if now_ts is not None else time.monotonic()
        self._last_assoc_conf.clear()

        # Dọn bộ nhớ theo dõi cũ
        for k in [k for k, mem in self._person_rcs_memory.items() if now - mem["ts"] > 3.0]:
            del self._person_rcs_memory[k]
        for k in [k for k, (_, ts, _) in self._angle_hist.items() if now - ts > 4.0]:
            del self._angle_hist[k]
        for k in [k for k, h in self._radar_assoc_history.items() if now - h["ts"] > 4.0]:
            del self._radar_assoc_history[k]

        # 1. Kiểm soát thời hạn dữ liệu Radar (loại bỏ mục tiêu quá cũ -> chuyển Camera về Chưa đo)
        effective_radar = [r for r in radar_targets
                           if getattr(r, "valid", True) and not getattr(r, "missed_frames", 0)]
        if effective_radar:
            radar_stale = False
            if radar_ts is not None:
                if float(radar_ts) <= 0.0 or (now - float(radar_ts)) > max_radar_age_sec:
                    radar_stale = True
            elif radar_dt_sec > max_radar_age_sec:
                radar_stale = True
            if radar_stale:
                effective_radar = []

        # 2. Kiểm soát thời hạn dữ liệu YOLO (loại bỏ khung bao quá cũ -> không ghép với Radar mới)
        effective_detections = [d for d in detections if not getattr(d, "missed_frames", 0)]
        if effective_detections and det_ts is not None:
            if float(det_ts) <= 0.0 or (now - float(det_ts)) > max_det_age_sec:
                effective_detections = []

        # 3. Kiểm soát độ lệch thời gian giữa Radar và YOLO nếu cả hai cùng có timestamp
        radar_det_skewed = False
        if effective_radar and effective_detections and radar_ts is not None and det_ts is not None:
            if abs(float(radar_ts) - float(det_ts)) > max(max_radar_age_sec, max_det_age_sec):
                radar_det_skewed = True

        # 4. Loại bỏ bản đồ độ sâu quá cũ hoặc lệch mốc thời gian quá xa so với khung nhận diện YOLO
        effective_depth_map = depth_map
        if effective_depth_map is not None and depth_ts is not None:
            depth_ts_f = float(depth_ts)
            if depth_ts_f <= 0.0 or (now - depth_ts_f) > max_depth_age_sec:
                effective_depth_map = None
            elif det_ts is not None and float(det_ts) > 0.0 and abs(depth_ts_f - float(det_ts)) > max_depth_det_skew_sec:
                effective_depth_map = None

        if radar_dt_sec > 0.005 and effective_radar:
            effective_radar = compensate_radar_motion(effective_radar, radar_dt_sec)

        frame_h, frame_w = frame_shape[:2]
        fused_list: List[FusedObject] = []

        # Bước 1: Tính toán tọa độ chiếu px cho từng mục tiêu radar (có bù Yaw)
        projected_radar = []
        for r in effective_radar:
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
        n_d = len(effective_detections)
        det_z_rel: List[Optional[float]] = [None] * n_d
        overlap_host_persons: set = set()
        if isinstance(self.associator, MahalanobisAssociator):
            cost_mat, prob_mat = self.associator.build_cost_matrix(
                projected_radar,
                effective_detections,
                frame_w,
                frame_h,
                inf_cost=INF_COST,
                depth_map=effective_depth_map,
                track_history=self._radar_assoc_history,
            )
            det_z_rel = list(self.associator._last_det_z_rel)
            overlap_host_persons = set(self.associator._last_overlap_host_persons)
        else:
            cost_mat, prob_mat = self.associator.build_cost_matrix(
                projected_radar, effective_detections, frame_w, frame_h, inf_cost=INF_COST
            )

        matched_radar = set()
        matched_det = set()
        associated_objects: List[FusedObject] = []

        if n_r > 0 and n_d > 0 and not radar_det_skewed:
            raw_pairs = _hungarian_assign_fusion(cost_mat, max_valid_cost=1e5)
            assigned_det_set = {d for _, d in raw_pairs}
            unused_radars = set(range(n_r)) - {r for r, _ in raw_pairs}

            # Cổng 2A: Kiểm tra mơ hồ hoán vị 2-2 (vd: 2 Người ID 11 và ID 33 cùng phương vị, không có Depth/lịch sử track)
            # Nếu đổi chéo (r1->d2, r2->d1) cho tổng chi phí gần bằng (<= 0.25), lời giải phụ thuộc thứ tự mảng -> TỪ CHỐI cả hai!
            swap_ambiguous_pair_idxs: set = set()
            for i in range(len(raw_pairs)):
                r1, d1 = raw_pairs[i]
                for j in range(i + 1, len(raw_pairs)):
                    r2, d2 = raw_pairs[j]
                    c12 = float(cost_mat[r1, d2])
                    c21 = float(cost_mat[r2, d1])
                    if c12 >= 1e5 or c21 >= 1e5:
                        continue
                    c_keep = float(cost_mat[r1, d1]) + float(cost_mat[r2, d2])
                    c_swap = c12 + c21
                    if (c_swap - c_keep) <= 0.25:
                        swap_ambiguous_pair_idxs.add(i)
                        swap_ambiguous_pair_idxs.add(j)

            # Cổng 2B: Kiểm tra mơ hồ 1-vs-2 với các ứng viên chưa được ghép (xét cả track_id thay vì chỉ class_id)
            accepted_pairs: List[Tuple[int, int]] = []
            for p_i, (r_idx, d_idx) in enumerate(raw_pairs):
                if p_i in swap_ambiguous_pair_idxs:
                    continue
                r, _ = projected_radar[r_idx]
                det = effective_detections[d_idx]
                prev_hist = self._radar_assoc_history.get(int(r.id))
                det_tid = int(getattr(det, "track_id", -1))
                prev_tid = int(prev_hist.get("det_track_id", -1)) if prev_hist else -1
                if prev_hist is not None and det_tid >= 0 and prev_tid >= 0:
                    locked_by_history = (
                        prev_tid == det_tid
                        and int(prev_hist.get("class_id", -1)) == int(getattr(det, "class_id", -1))
                    )
                else:
                    locked_by_history = (
                        prev_hist is not None
                        and int(prev_hist.get("class_id", -1)) == int(getattr(det, "class_id", -1))
                    )

                is_ambiguous = False
                chosen_cost = float(cost_mat[r_idx, d_idx])
                # Hai điểm radar cạnh tranh một khung hình. Không lấy thứ tự
                # đầu vào làm bằng chứng gán cự ly khi chi phí gần như bằng nhau.
                if any(float(cost_mat[alt, d_idx]) <= chosen_cost + 0.12
                       for alt in unused_radars):
                    continue
                z_d = det_z_rel[d_idx] if d_idx < len(det_z_rel) else None
                for alt_d in range(n_d):
                    if alt_d == d_idx or alt_d in assigned_det_set:
                        continue
                    alt_cost = float(cost_mat[r_idx, alt_d])
                    if alt_cost >= 1e5 or (alt_cost - chosen_cost) > 0.12:
                        continue
                    alt_det = effective_detections[alt_d]
                    # Nếu cùng lớp nhưng chưa khóa theo track_id riêng biệt thì không cho locked_by_history bỏ qua mơ hồ
                    if locked_by_history and (
                        (det_tid >= 0 and prev_tid == det_tid)
                        or int(getattr(alt_det, "class_id", -1)) != int(getattr(det, "class_id", -1))
                    ):
                        continue
                    if abs(float(alt_det.cx) - float(det.cx)) > 30.0:
                        continue
                    if int(getattr(det, "class_id", -1)) in self.VEHICLE_CLASSES and int(getattr(alt_det, "class_id", -1)) == 0:
                        continue
                    z_alt = det_z_rel[alt_d] if alt_d < len(det_z_rel) else None
                    depth_separated = (
                        z_d is not None
                        and z_alt is not None
                        and (max(z_d, z_alt) / max(1e-6, min(z_d, z_alt))) >= 1.06
                    )
                    if not depth_separated:
                        is_ambiguous = True
                        break
                if not is_ambiguous:
                    accepted_pairs.append((r_idx, d_idx))

            for r_idx, d_idx in accepted_pairs:
                matched_radar.add(r_idx)
                matched_det.add(d_idx)

                r, px = projected_radar[r_idx]
                det = effective_detections[d_idx]

                # Cập nhật lịch sử liên kết theo (radar_id, class_id, track_id) và đóng băng mốc cự ly Người
                # khi có vật tiền cảnh đang chồng lên để phát hiện đúng bước tụt cự ly tích lũy qua nhiều khung hình.
                prev_hist = self._radar_assoc_history.get(int(r.id))
                if int(getattr(det, "class_id", -1)) == 0:
                    if d_idx in overlap_host_persons and prev_hist is not None and prev_hist.get("host_person_dist_m") is not None:
                        host_person_dist = float(prev_hist["host_person_dist_m"])
                    else:
                        host_person_dist = float(r.distance)
                else:
                    host_person_dist = prev_hist.get("host_person_dist_m") if prev_hist else None

                self._radar_assoc_history[int(r.id)] = {
                    "class_id": int(getattr(det, "class_id", -1)),
                    "class_name": str(getattr(det, "class_name", "")),
                    "det_track_id": int(getattr(det, "track_id", -1)),
                    "dist_m": float(r.distance),
                    "ts": now,
                    "host_person_dist_m": host_person_dist,
                }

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
        vehicle_dets = [d for d in effective_detections if getattr(d, "class_id", -1) in self.VEHICLE_CLASSES]
        for d_idx, det in enumerate(effective_detections):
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
                # Chưa có số đo cự ly từ Radar: khung xám trung tính chỉ hiển thị tên vật, không bịa khoảng cách
                label = f"{det.class_name}"
                fused_list.append(FusedObject(
                    id=-1,
                    detection=det,
                    radar_target=None,
                    projected_px=None,
                    is_associated=False,
                    threat_level="UNMEASURED",
                    threat_color_bgr=(168, 155, 140),  # Xám trung tính (phân biệt rõ với SAFE xanh lá đã đo)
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


@lru_cache(maxsize=256)
def _render_label_pill_bgr(label: str, color_bgr: Tuple[int, int, int]) -> Optional[np.ndarray]:
    """Cache ảnh nhãn chữ TrueType (pill BGR đã vẽ viền) để tránh khởi tạo PIL/Font ở 30-180 lần/giây."""
    if _TTF_FONT is None or not label:
        return None
    try:
        bbox = _TTF_FONT.getbbox(label)
        tw = max(4, bbox[2] - bbox[0])
        th = max(8, bbox[3] - bbox[1])
        pw = tw + 18
        ph = th + 10
        patch = Image.new("RGB", (pw, ph), color=(18, 22, 28))
        ImageDraw.Draw(patch).text((8, 4), label, font=_TTF_FONT, fill=(255, 255, 255))
        arr_bgr = np.ascontiguousarray(np.array(patch)[:, :, ::-1])
        cv2.rectangle(arr_bgr, (0, 0), (pw - 1, ph - 1), color_bgr, 2)
        return arr_bgr
    except Exception:
        return None


def _blit_label_pill(
    out: np.ndarray,
    label: str,
    color_bgr: Tuple[int, int, int],
    anchor_x: int,
    anchor_y_bottom: int,
    centered: bool = False,
) -> None:
    """Dán nhãn pill từ cache lên ảnh nhanh O(1); tự fallback sang cv2.putText nếu thiếu font."""
    fh, fw = out.shape[:2]
    pill = _render_label_pill_bgr(label, (int(color_bgr[0]), int(color_bgr[1]), int(color_bgr[2])))
    if pill is not None:
        ph, pw = pill.shape[:2]
        if centered:
            x1 = max(4, min(fw - pw - 4, anchor_x - pw // 2))
        else:
            x1 = max(0, min(fw - 10, anchor_x))
        y1 = anchor_y_bottom - ph
        if y1 < 0:
            y1 = max(0, min(fh - ph, anchor_y_bottom))
        x2 = min(fw, x1 + pw)
        y2 = min(fh, y1 + ph)
        cw = x2 - x1
        ch = y2 - y1
        if cw > 0 and ch > 0:
            out[y1:y2, x1:x2] = pill[:ch, :cw]
        return

    (tw, th), _ = cv2.getTextSize(label, cv2.FONT_HERSHEY_SIMPLEX, 0.65, 2)
    pw, ph = tw + 14, th + 10
    x1 = max(4, min(fw - pw - 4, (anchor_x - pw // 2) if centered else anchor_x))
    y1 = max(0, anchor_y_bottom - ph)
    x2 = min(fw, x1 + pw)
    y2 = min(fh, y1 + ph)
    cv2.rectangle(out, (x1, y1), (x2, y2), (18, 22, 28), -1)
    cv2.rectangle(out, (x1, y1), (x2, y2), color_bgr, 2)
    cv2.putText(out, label, (x1 + 6, y2 - 6), cv2.FONT_HERSHEY_SIMPLEX, 0.65, (255, 255, 255), 2, cv2.LINE_AA)


def draw_fused_annotations(
    frame: np.ndarray,
    fused_objects: List[FusedObject],
    selected_target_id: Optional[int] = None,
    camera_degraded: bool = False,
    calibration_overlay: bool = False,
    show_camera_only: bool = True,
    show_radar_only_obstacles: bool = False,
) -> np.ndarray:
    """
    Vẽ khung chữ nhật nhận diện và nhãn thông số lên khung hình camera.
    - Khi show_radar_only_obstacles=True: vẽ khung định vị nét đứt & nhãn 'Vật cản (Radar)' cho vật cản lạ không có trong COCO (cột điện, cây cối, rào chắn).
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
            if (not camera_degraded and not show_radar_only_obstacles) or obj.radar_target is None or obj.projected_px is None:
                continue
            if not (0.0 <= obj.projected_px <= float(fw)):
                if not camera_degraded:
                    continue
            proj_x = int(max(10, min(fw - 10, round(obj.projected_px))))
            cy = int(fh * 0.56)
            color = obj.threat_color_bgr
            if camera_degraded:
                cv2.circle(out, (proj_x, cy), 12, color, 2)
                cv2.circle(out, (proj_x, cy), 4, color, -1)
                fallback_lbl = f"Radar #{obj.id}: {obj.radar_target.distance:.1f} m (Dự phòng)"
                lbl_anchor_y = cy - 24
            else:
                # Vật cản lạ không thuộc tập COCO (cột điện, gốc cây, tường rào...): vẽ khung định vị nét đứt + tâm radar
                dist_m = max(0.5, float(obj.radar_target.distance))
                bw = int(max(72, min(200, round(210.0 / dist_m))))
                bh = int(max(96, min(int(fh * 0.62), round(bw * 1.45))))
                rx1 = max(6, proj_x - bw // 2)
                rx2 = min(fw - 6, proj_x + bw // 2)
                ry1 = max(28, cy - bh // 2)
                ry2 = min(fh - 10, cy + bh // 2)
                for sx in range(rx1, rx2, 14):
                    cv2.line(out, (sx, ry1), (min(rx2, sx + 8), ry1), color, 2)
                    cv2.line(out, (sx, ry2), (min(rx2, sx + 8), ry2), color, 2)
                for sy in range(ry1, ry2, 14):
                    cv2.line(out, (rx1, sy), (rx1, min(ry2, sy + 8)), color, 2)
                    cv2.line(out, (rx2, sy), (rx2, min(ry2, sy + 8)), color, 2)
                cv2.drawMarker(out, (proj_x, cy), color, cv2.MARKER_CROSS, 18, 2)
                ttc_s = getattr(obj.radar_target, "ttc_s", getattr(obj.radar_target, "ttc_sec", None))
                if obj.threat_level == "DANGER" and ttc_s is not None and 0.0 < ttc_s <= 3.0:
                    fallback_lbl = f"Vật cản (Radar) {dist_m:.1f} m | TTC {ttc_s:.1f}s"
                else:
                    fallback_lbl = f"Vật cản (Radar) {dist_m:.1f} m"
                lbl_anchor_y = ry1 - 6

            _blit_label_pill(out, fallback_lbl, color, proj_x, lbl_anchor_y, centered=True)
            continue

        if not show_camera_only and getattr(obj, "sensor_mode", "") == "CAMERA_ONLY":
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

        # Thanh tiêu đề nhãn (Pill label) dùng LRU cache bitmap -> cực nhanh trên luồng GUI
        label = obj.display_label
        if label:
            _blit_label_pill(out, label, color, x1, y1, centered=False)

        # Nếu có điểm chiếu radar px, vẽ chấm định vị nhỏ ở đáy hộp để kiểm tra trực quan
        if obj.projected_px is not None and obj.is_associated:
            proj_x = int(round(obj.projected_px))
            if 0 <= proj_x < frame.shape[1]:
                cv2.circle(out, (proj_x, y2), 4, color, -1)
                cv2.circle(out, (proj_x, y2), 5, (255, 255, 255), 1)

    return out
