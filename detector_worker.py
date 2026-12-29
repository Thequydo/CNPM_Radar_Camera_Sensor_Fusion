# -*- coding: utf-8 -*-
"""
Module Nhận diện Đối tượng Giao thông bằng YOLOv8-nano (ONNX Runtime)
- Chạy độc lập trên QThread, tự động bỏ qua khung hình cũ khi GPU/CPU đang bận
- Tiền xử lý Letterbox 640x640 chuẩn xác, giữ nguyên tỉ lệ khung hình
- Lọc 5 lớp giao thông chính: Người (0), Xe đạp (1), Ô tô (2), Xe máy (3), Xe buýt (5), Xe tải (7)
- Áp dụng NMS (Non-Maximum Suppression) với IoU 0.45, độ tin cậy >= 0.50
- Khôi phục tọa độ chính xác về kích thước khung hình gốc
"""

import os
import sys
import json
import time
import math
import subprocess
import threading
from dataclasses import dataclass
from typing import List, Tuple, Optional, Dict, Any
import cv2
import numpy as np
try:
    import onnxruntime as ort
except ImportError:
    ort = None
from PyQt6.QtCore import QThread, pyqtSignal

# Khóa đồng bộ GPU toàn tiến trình: DirectML / Direct3D 12 không thread-safe khi nhiều luồng
# (DetectorWorker + DepthWorker) gọi InferenceSession hoặc session.run() đồng thời trên cùng GPU.
ORT_GPU_LOCK = threading.RLock()

# Từ điển 6 lớp giao thông cốt lõi (giữ mặc định tương thích ngược cho unit test)
TARGET_CLASSES = {
    0: "Người",
    1: "Xe đạp",
    2: "Ô tô",
    3: "Xe máy",
    5: "Xe buýt",
    7: "Xe tải"
}

# Từ điển mở rộng toàn diện 80 lớp COCO (Người, Phương tiện, Hạ tầng đường bộ, Cây cối, Động vật, Đồ vật/Vật cản)
ALL_COCO_CLASSES = {
    0: "Người",
    1: "Xe đạp",
    2: "Ô tô",
    3: "Xe máy",
    4: "Máy bay",
    5: "Xe buýt",
    6: "Tàu hỏa",
    7: "Xe tải",
    8: "Thuyền",
    9: "Đèn giao thông",
    10: "Trụ cứu hỏa",
    11: "Biển báo dừng",
    12: "Trụ đỗ xe",
    13: "Ghế công viên",
    14: "Chim",
    15: "Mèo",
    16: "Chó",
    17: "Ngựa",
    18: "Cừu",
    19: "Bò",
    20: "Voi",
    21: "Gấu",
    22: "Ngựa vằn",
    23: "Hươu cao cổ",
    24: "Cặp / Balo",
    25: "Ô / Dù",
    26: "Túi xách",
    27: "Cà vạt",
    28: "Vali",
    29: "Đĩa bay",
    30: "Ván trượt tuyết",
    31: "Ván trượt",
    32: "Bóng",
    33: "Diều",
    34: "Gậy thể thao",
    35: "Găng tay",
    36: "Ván trượt",
    37: "Ván lướt sóng",
    38: "Vợt thể thao",
    39: "Chai / Bình",
    40: "Ly thủy tinh",
    41: "Cốc / Ly",
    42: "Nĩa",
    43: "Dao",
    44: "Thìa",
    45: "Bát / Tô",
    46: "Chuối",
    47: "Táo",
    48: "Bánh mì kẹp",
    49: "Cam",
    50: "Bông cải",
    51: "Cà rốt",
    52: "Xúc xích",
    53: "Pizza",
    54: "Bánh vòng",
    55: "Bánh ngọt",
    56: "Ghế",
    57: "Ghế sofa",
    58: "Cây cảnh",
    59: "Giường",
    60: "Bàn",
    61: "Thiết bị vệ sinh",
    62: "Màn hình / TV",
    63: "Laptop",
    64: "Chuột máy tính",
    65: "Điều khiển",
    66: "Bàn phím",
    67: "Điện thoại",
    68: "Lò vi sóng",
    69: "Lò nướng",
    70: "Máy nướng bánh",
    71: "Bồn rửa",
    72: "Tủ lạnh",
    73: "Sách",
    74: "Đồng hồ",
    75: "Bình hoa",
    76: "Kéo",
    77: "Gấu bông",
    78: "Máy sấy tóc",
    79: "Bàn chải",
}

CORE_TRAFFIC_CLASS_IDS = frozenset(TARGET_CLASSES.keys())

# Nhóm lớp đồng nghĩa / loại trừ lẫn nhau: hai khung khác lớp cùng nhóm đè lên nhau sẽ chỉ giữ khung tin cậy cao hơn
_EXCLUSIVE_CLASS_GROUPS = (
    frozenset({"Cột điện", "Cột / Trụ"}),
    frozenset({"Cặp / Balo", "Túi xách", "Vali"}),
    frozenset({"Chai / Bình", "Cốc / Ly"}),
    frozenset({"Ghế", "Ghế sofa", "Ghế công viên", "Bàn", "Giường"}),
    frozenset({"Biển báo", "Biển báo dừng", "Đèn giao thông", "Rào chắn", "Cọc tiêu", "Trụ cứu hỏa", "Trụ đỗ xe"}),
    frozenset({"Xe đạp", "Ô tô", "Xe máy", "Xe buýt", "Xe tải"}),
)

# Phân tầng ngưỡng cho YOLO-World từ vựng mở để triệt tiêu nhiễu nền phòng / tường / bóng đổ
_SMALL_HANDHELD_NAMES = frozenset({"Cái bút", "Cọc tiêu", "Chai / Bình", "Cốc / Ly", "Điện thoại"})
_NOISY_BACKGROUND_NAMES = frozenset({
    "Thùng hộp", "Ghế", "Ghế sofa", "Ghế công viên", "Bàn", "Giường",
    "Chậu cây", "Cây cảnh", "Laptop", "Màn hình / TV", "Cột / Trụ",
})


@dataclass
class Detection:
    x1: float
    y1: float
    x2: float
    y2: float
    confidence: float
    class_id: int
    class_name: str
    track_id: int = -1
    missed_frames: int = 0

    @property
    def cx(self) -> float:
        return (self.x1 + self.x2) / 2.0

    @property
    def cy(self) -> float:
        return (self.y1 + self.y2) / 2.0

    @property
    def width(self) -> float:
        return max(0.0, self.x2 - self.x1)

    @property
    def height(self) -> float:
        return max(0.0, self.y2 - self.y1)

    def as_xyxy(self) -> Tuple[int, int, int, int]:
        return int(round(self.x1)), int(round(self.y1)), int(round(self.x2)), int(round(self.y2))


def letterbox_image(image: np.ndarray, target_size: int = 640) -> Tuple[np.ndarray, float, Tuple[int, int]]:
    """
    Biến đổi hình ảnh sang kích thước 640x640 với padding màu xám (114, 114, 114)
    Trả về: (ảnh_letterbox, tỉ_lệ_scale, (pad_x, pad_y))
    """
    h, w = image.shape[:2]
    scale = min(target_size / h, target_size / w)
    nw, nh = int(round(w * scale)), int(round(h * scale))

    resized = cv2.resize(image, (nw, nh), interpolation=cv2.INTER_LINEAR)
    pad_x = (target_size - nw) // 2
    pad_y = (target_size - nh) // 2

    canvas = np.full((target_size, target_size, 3), 114, dtype=np.uint8)
    canvas[pad_y:pad_y + nh, pad_x:pad_x + nw] = resized
    return canvas, scale, (pad_x, pad_y)


def suppress_duplicate_and_nested_detections(
    detections: List[Detection],
    orig_shape: Tuple[int, int],
    is_custom_vocab: bool = False,
) -> List[Detection]:
    """
    Hậu lọc hình học chống nhiễu khung bao YOLO / YOLO-World:
    1. Loại bỏ mảnh nhiễu quá nhỏ/dẹt sát viền hoặc hộp nền khổng lồ sai thực tế (vd tường bị nhận nhầm là bút/ghế).
    2. Loại bỏ hộp con lồng bên trong hộp lớn cùng lớp (vd: tựa đầu 'Ghế' nằm trong thân 'Ghế').
    3. Loại bỏ hộp trùng lặp khác lớp thuộc cùng nhóm vật lý (vd: 'Cột điện' đè 'Cột / Trụ', 'Cặp' đè 'Túi xách'),
       nhưng vẫn bảo toàn vật cầm tay giơ phía trước 'Người' (class 0).
    """
    if not detections:
        return []

    orig_h, orig_w = int(orig_shape[0]), int(orig_shape[1])
    frame_area = float(max(1, orig_h * orig_w))
    enforce_geom = (orig_h >= 120 and orig_w >= 160)

    valid: List[Detection] = []
    for d in detections:
        bw = d.width
        bh = d.height
        if bw <= 1.0 or bh <= 1.0:
            continue
        if enforce_geom:
            if bw < 12.0 or bh < 12.0:
                continue
            aspect = max(bw / bh, bh / bw)
            if aspect > 11.0:
                continue
            area_frac = (bw * bh) / frame_area
            if d.class_id not in CORE_TRAFFIC_CLASS_IDS and area_frac > 0.72 and d.confidence < 0.55:
                continue
            if is_custom_vocab and d.class_name in _SMALL_HANDHELD_NAMES and area_frac > 0.28 and d.confidence < 0.65:
                continue
        valid.append(d)

    if len(valid) <= 1:
        return valid

    # Bước 1: Khử hộp lồng nhau / trùng lặp CÙNG LỚP (ưu tiên hộp bao trọn vật thể nếu độ tin cậy tương đương)
    by_same_cls: List[Detection] = sorted(
        valid,
        key=lambda d: (d.confidence + min(0.08, ((d.width * d.height) / frame_area) * 0.20)),
        reverse=True,
    )
    after_same: List[Detection] = []
    for cand in by_same_cls:
        c_area = max(1.0, cand.width * cand.height)
        drop = False
        for idx_k, kept in enumerate(after_same):
            if kept.class_id != cand.class_id:
                continue
            ix1 = max(cand.x1, kept.x1)
            iy1 = max(cand.y1, kept.y1)
            ix2 = min(cand.x2, kept.x2)
            iy2 = min(cand.y2, kept.y2)
            iw = max(0.0, ix2 - ix1)
            ih = max(0.0, iy2 - iy1)
            inter = iw * ih
            if inter <= 0.0:
                continue
            k_area = max(1.0, kept.width * kept.height)
            union = c_area + k_area - inter
            iou = inter / max(1.0, union)
            io_min = inter / max(1.0, min(c_area, k_area))
            if iou >= 0.35 or io_min >= 0.62:
                # Nếu cand là hộp bao trọn lớn hơn rõ rệt và conf không kém quá 0.12 -> thay thế hộp con bằng hộp tổng thể
                if c_area > k_area * 1.35 and cand.confidence >= kept.confidence - 0.12:
                    after_same[idx_k] = cand
                drop = True
                break
        if not drop:
            after_same.append(cand)

    if len(after_same) <= 1:
        return after_same

    # Bước 2: Khử hộp đè KHÁC LỚP (chỉ giữ nhãn tin cậy cao nhất trên cùng 1 vật thể, trừ cặp Người + vật cầm tay/xe/ghế)
    def _same_excl_group(name_a: str, name_b: str) -> bool:
        for grp in _EXCLUSIVE_CLASS_GROUPS:
            if name_a in grp and name_b in grp:
                return True
        return False

    ordered = sorted(after_same, key=lambda d: d.confidence, reverse=True)
    final_dets: List[Detection] = []
    for cand in ordered:
        c_area = max(1.0, cand.width * cand.height)
        drop = False
        for kept in final_dets:
            if cand.class_id == kept.class_id:
                continue
            ix1 = max(cand.x1, kept.x1)
            iy1 = max(cand.y1, kept.y1)
            ix2 = min(cand.x2, kept.x2)
            iy2 = min(cand.y2, kept.y2)
            iw = max(0.0, ix2 - ix1)
            ih = max(0.0, iy2 - iy1)
            inter = iw * ih
            if inter <= 0.0:
                continue
            k_area = max(1.0, kept.width * kept.height)
            iou = inter / max(1.0, c_area + k_area - inter)
            io_min = inter / max(1.0, min(c_area, k_area))

            involves_person = (cand.class_id == 0 or kept.class_id == 0)
            if involves_person:
                # Cho phép Người cầm Cặp/Bút/Điện thoại hoặc ngồi trên Ghế/Xe; chỉ chặn nếu 2 hộp trùng khít 88%
                if iou >= 0.88:
                    drop = True
                    break
                continue

            if _same_excl_group(cand.class_name, kept.class_name):
                if iou >= 0.36 or io_min >= 0.72:
                    drop = True
                    break
            elif iou >= 0.55:
                drop = True
                break
        if not drop:
            final_dets.append(cand)

    return final_dets


def postprocess_yolov8(
    output_tensor: np.ndarray,
    orig_shape: Tuple[int, int],
    scale: float,
    pad: Tuple[int, int],
    conf_thresh: float = 0.50,
    iou_thresh: float = 0.45,
    target_classes: Optional[dict] = None,
    extra_class_conf_thresh: Optional[float] = None,
    class_conf_overrides: Optional[Dict[int, float]] = None,
    is_custom_vocab: bool = False,
) -> List[Detection]:
    """
    Giải mã tensor output (1, 84, 8400) của YOLOv8, áp dụng Class-aware NMS và trả về danh sách Detection.
    """
    if target_classes is None:
        target_classes = TARGET_CLASSES

    # output_tensor có shape (1, 84, 8400) -> chuyển về (8400, 84)
    predictions = np.squeeze(output_tensor)
    if predictions.shape[0] < predictions.shape[1]:
        predictions = predictions.T  # (8400, 84)

    boxes = []
    nms_boxes = []
    confidences = []
    class_ids = []

    pad_x, pad_y = pad
    orig_h, orig_w = orig_shape

    # 4 cột đầu: cx, cy, w, h theo tọa độ 640x640
    # 80 cột sau: điểm số cho từng lớp COCO
    scores = predictions[:, 4:]
    max_scores = np.max(scores, axis=1)
    max_classes = np.argmax(scores, axis=1)

    extra_th = float(extra_class_conf_thresh) if extra_class_conf_thresh is not None else float(conf_thresh)
    min_th = min(float(conf_thresh), extra_th)
    if class_conf_overrides:
        min_th = min(min_th, min(float(v) for v in class_conf_overrides.values()))

    # Lọc sơ bộ theo ngưỡng conf nhỏ nhất và các lớp cần phát hiện
    mask = max_scores >= min_th
    filtered_indices = np.where(mask)[0]

    for idx in filtered_indices:
        cls_id = int(max_classes[idx])
        if cls_id not in target_classes:
            continue

        conf = float(max_scores[idx])
        if class_conf_overrides and cls_id in class_conf_overrides:
            req_conf = float(class_conf_overrides[cls_id])
        else:
            req_conf = float(conf_thresh) if cls_id in CORE_TRAFFIC_CLASS_IDS else extra_th
        if conf < req_conf:
            continue

        cx, cy, w, h = predictions[idx, :4]

        # Đưa về tọa độ góc trên trái (x, y) trên ảnh 640x640
        x = cx - w / 2.0
        y = cy - h / 2.0

        ix, iy, iw, ih = int(round(x)), int(round(y)), int(round(w)), int(round(h))
        boxes.append([ix, iy, iw, ih])
        # Class-aware NMS offset: giữ riêng vật thể cầm tay (vd Cặp/Balo) không bị khung Người đè mất
        cls_offset = cls_id * 4096
        nms_boxes.append([ix + cls_offset, iy + cls_offset, iw, ih])
        confidences.append(conf)
        class_ids.append(cls_id)

    if not boxes:
        return []

    # Áp dụng Class-aware Non-Maximum Suppression (NMS)
    indices = cv2.dnn.NMSBoxes(nms_boxes, confidences, min_th, iou_thresh)
    if len(indices) == 0:
        return []

    # cv2.dnn.NMSBoxes trả về mảng 1D hoặc 2D tùy phiên bản OpenCV
    if isinstance(indices, np.ndarray):
        indices = indices.flatten()

    results: List[Detection] = []
    for i in indices:
        bx, by, bw, bh = boxes[i]
        # Khôi phục tọa độ về kích thước ảnh gốc
        x1 = (bx - pad_x) / scale
        y1 = (by - pad_y) / scale
        x2 = (bx + bw - pad_x) / scale
        y2 = (by + bh - pad_y) / scale

        # Bounding clamp
        x1 = max(0.0, min(float(orig_w), x1))
        y1 = max(0.0, min(float(orig_h), y1))
        x2 = max(0.0, min(float(orig_w), x2))
        y2 = max(0.0, min(float(orig_h), y2))

        if x2 > x1 and y2 > y1:
            cls_id = class_ids[i]
            results.append(Detection(
                x1=x1,
                y1=y1,
                x2=x2,
                y2=y2,
                confidence=confidences[i],
                class_id=cls_id,
                class_name=target_classes[cls_id]
            ))

    return suppress_duplicate_and_nested_detections(results, orig_shape, is_custom_vocab=is_custom_vocab)


def enhance_low_light_frame(image: np.ndarray, clahe: Optional[Any] = None) -> Tuple[np.ndarray, float]:
    """
    Tăng cường độ tương phản và độ sáng cục bộ (Gamma + CLAHE trên kênh L-LAB) cho ảnh thiếu sáng / mưa đêm.
    Chỉ kích hoạt khi độ sáng trung bình nằm trong [2.0, 88.0) để không ảnh hưởng ban ngày hay ảnh đen kiểm thử.
    """
    if image is None or image.size == 0:
        return image, 0.0
    sample = image[::4, ::4]
    mean_luma = float(np.mean(cv2.cvtColor(sample, cv2.COLOR_BGR2GRAY)))
    if mean_luma >= 88.0 or mean_luma < 2.0:
        return image, mean_luma

    gamma = max(0.42, min(0.85, 0.42 + (mean_luma / 88.0) * 0.43))
    lut = np.power(np.arange(256, dtype=np.float32) / 255.0, gamma) * 255.0
    lifted = cv2.LUT(image, np.clip(lut, 0, 255).astype(np.uint8))

    lab = cv2.cvtColor(lifted, cv2.COLOR_BGR2LAB)
    l_ch, a_ch, b_ch = cv2.split(lab)
    if clahe is None:
        clahe = cv2.createCLAHE(clipLimit=1.9, tileGridSize=(8, 8))
    l_eq = clahe.apply(l_ch)
    merged = cv2.cvtColor(cv2.merge([l_eq, a_ch, b_ch]), cv2.COLOR_LAB2BGR)
    return merged, mean_luma


_CACHED_GPU_NAME: Optional[str] = None


def detect_gpu_display_name() -> str:
    """Phát hiện tên card đồ họa rời (ưu tiên NVIDIA RTX/GTX) để hiển thị trạng thái tăng tốc GPU."""
    global _CACHED_GPU_NAME
    if _CACHED_GPU_NAME is not None:
        return _CACHED_GPU_NAME
    name = ""
    try:
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        out = subprocess.check_output(
            ["nvidia-smi", "--query-gpu=name", "--format=csv,noheader"],
            stderr=subprocess.DEVNULL,
            timeout=1.5,
            creationflags=creationflags,
        ).decode("utf-8", errors="ignore").strip()
        if out:
            raw_name = out.splitlines()[0].strip()
            # Rút gọn gọn gàng cho thanh trạng thái (vd: "RTX 4060 Laptop GPU")
            name = raw_name.replace("NVIDIA GeForce ", "").replace("NVIDIA ", "").strip()
    except Exception:
        name = ""
    _CACHED_GPU_NAME = name
    return name


class YOLOv8Detector:
    """Bộ nhận diện YOLOv8 hỗ trợ tăng tốc GPU (CUDA / DirectML) hoặc CPU fallback + Low-Light/Rain Enhancement"""

    def __init__(
        self,
        model_path: str,
        conf_thresh: float = 0.50,
        iou_thresh: float = 0.45,
        detect_all_obstacles: bool = False,
        use_gpu: bool = True,
        gpu_device_id: int = 0,
    ):
        self.model_path = model_path
        self.conf_thresh = conf_thresh
        self.iou_thresh = iou_thresh
        self.detect_all_obstacles = bool(detect_all_obstacles)
        self.use_gpu = bool(use_gpu)
        self.gpu_device_id = int(gpu_device_id)
        self.session = None
        self.cv_net = None
        self.input_name = None
        self.output_name = None
        self.is_ready = False
        self.active_provider = "CPUExecutionProvider"
        self.is_gpu_active = False
        self.gpu_name = ""
        self.custom_classes: Optional[Dict[int, str]] = None
        self._clahe = cv2.createCLAHE(clipLimit=1.9, tileGridSize=(8, 8))
        self._load_model()

    def _load_sidecar_classes(self, resolved_model_path: str) -> None:
        """Tự động nạp bản đồ lớp Open-Vocabulary từ tệp <model>.classes.json (nếu dùng YOLO-World)."""
        self.custom_classes = None
        sidecar = os.path.splitext(resolved_model_path)[0] + ".classes.json"
        if not os.path.exists(sidecar):
            return
        try:
            with open(sidecar, "r", encoding="utf-8") as f:
                data = json.load(f)
            raw_map = data.get("classes", data) if isinstance(data, dict) else None
            if isinstance(raw_map, dict) and raw_map:
                self.custom_classes = {int(k): str(v) for k, v in raw_map.items()}
        except Exception:
            self.custom_classes = None

    @property
    def model_short_name(self) -> str:
        base = os.path.basename(self.model_path).lower()
        if "world" in base:
            return "YOLO-World M" if "yolov8m" in base else "YOLO-World"
        return "YOLOv8n"

    def set_model_path(self, model_path: str) -> None:
        if not model_path or model_path == self.model_path and self.is_ready:
            return
        with ORT_GPU_LOCK:
            self.model_path = model_path
            self.session = None
            self.cv_net = None
            self.is_ready = False
            self._load_model()

    @property
    def device_label(self) -> str:
        if self.is_gpu_active:
            backend = "CUDA" if self.active_provider == "CUDAExecutionProvider" else "GPU"
            if self.gpu_name:
                short = self.gpu_name.replace(" Laptop GPU", "").strip()
                return f"{backend} ({short})"
            return f"{backend} (DirectML)"
        return "CPU"

    def set_use_gpu(self, enabled: bool) -> None:
        enabled = bool(enabled)
        if enabled == self.use_gpu and self.is_ready:
            return
        with ORT_GPU_LOCK:
            self.use_gpu = enabled
            self.session = None
            self.cv_net = None
            self.is_ready = False
            self._load_model()

    def _warmup_gpu(self) -> None:
        """Làm nóng shader GPU DirectML/CUDA ngay lúc khởi tạo để khung hình đầu tiên không bị khựng."""
        if self.session is None or not self.is_gpu_active:
            return
        try:
            dummy = np.zeros((1, 3, 640, 640), dtype=np.float32)
            with ORT_GPU_LOCK:
                self.session.run([self.output_name], {self.input_name: dummy})
        except Exception:
            pass

    def _load_model(self):
        if not os.path.exists(self.model_path):
            meipass = getattr(sys, "_MEIPASS", None)
            candidates = [
                os.path.join(meipass, self.model_path) if meipass else "",
                os.path.join(os.path.dirname(os.path.abspath(__file__)), self.model_path),
            ]
            for c in candidates:
                if c and os.path.exists(c):
                    self.model_path = c
                    break
        if not os.path.exists(self.model_path):
            print(f"[CẢNH BÁO] Không tìm thấy tệp mô hình ONNX tại: {self.model_path}")
            return
        self._load_sidecar_classes(self.model_path)

        if ort is not None:
            try:
                avail = set(ort.get_available_providers())
                providers: List[Any] = []
                if self.use_gpu:
                    if "CUDAExecutionProvider" in avail:
                        providers.append(("CUDAExecutionProvider", {"device_id": self.gpu_device_id}))
                    if "DmlExecutionProvider" in avail:
                        providers.append(("DmlExecutionProvider", {"device_id": self.gpu_device_id}))
                providers.append("CPUExecutionProvider")

                opts = ort.SessionOptions()
                opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
                uses_dml = any(
                    (p == "DmlExecutionProvider" or (isinstance(p, tuple) and p[0] == "DmlExecutionProvider"))
                    for p in providers
                )
                if uses_dml:
                    opts.enable_mem_pattern = False
                    opts.enable_cpu_mem_arena = False
                    opts.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
                    opts.inter_op_num_threads = 1
                    opts.intra_op_num_threads = 2
                else:
                    opts.intra_op_num_threads = 4

                with ORT_GPU_LOCK:
                    self.session = ort.InferenceSession(self.model_path, sess_options=opts, providers=providers)
                    self.input_name = self.session.get_inputs()[0].name
                    self.output_name = self.session.get_outputs()[0].name
                    active_list = self.session.get_providers()
                    self.active_provider = active_list[0] if active_list else "CPUExecutionProvider"
                    self.is_gpu_active = self.active_provider in ("CUDAExecutionProvider", "DmlExecutionProvider")
                    self.gpu_name = detect_gpu_display_name() if self.is_gpu_active else ""
                    self.is_ready = True
                    if self.is_gpu_active:
                        self._warmup_gpu()
                return
            except Exception as e:
                print(f"[CẢNH BÁO] ONNX Runtime không khả dụng ({e}), chuyển sang OpenCV DNN.")

        try:
            self.cv_net = cv2.dnn.readNetFromONNX(self.model_path)
            self.active_provider = "OpenCV-DNN-CPU"
            self.is_gpu_active = False
            self.gpu_name = ""
            self.is_ready = True
        except Exception as e:
            print(f"[LỖI] Khởi tạo mô hình YOLOv8 ONNX thất bại: {e}")
            self.is_ready = False

    def _infer_single(self, image: np.ndarray, conf_thresh: float) -> List[Detection]:
        orig_shape = image.shape[:2]
        canvas, scale, pad = letterbox_image(image, 640)

        # Tiền xử lý tốc độ cao bằng OpenCV C++ SIMD: BGR -> RGB, [0, 1], HWC -> CHW, batch (1, 3, 640, 640)
        blob = cv2.dnn.blobFromImage(
            canvas, scalefactor=1.0 / 255.0, size=(640, 640), swapRB=True, crop=False
        )

        if self.session is not None:
            with ORT_GPU_LOCK:
                sess = self.session
                if sess is None:
                    return []
                outputs = sess.run([self.output_name], {self.input_name: blob})
            output_tensor = outputs[0]
        else:
            self.cv_net.setInput(blob)
            output_tensor = self.cv_net.forward()

        class_overrides: Optional[Dict[int, float]] = None
        is_custom = self.custom_classes is not None
        if is_custom:
            active_classes = self.custom_classes if self.detect_all_obstacles else TARGET_CLASSES
            core_conf = max(0.42, min(float(conf_thresh), 0.48))
            extra_conf = max(0.42, core_conf - 0.04) if self.detect_all_obstacles else core_conf
            if self.detect_all_obstacles:
                small_th = max(0.33, core_conf - 0.13)
                bg_th = max(0.54, core_conf + 0.06)
                class_overrides = {}
                for cid, cname in active_classes.items():
                    if cid in CORE_TRAFFIC_CLASS_IDS:
                        class_overrides[cid] = core_conf
                    elif cname in _SMALL_HANDHELD_NAMES:
                        class_overrides[cid] = small_th
                    elif cname in _NOISY_BACKGROUND_NAMES:
                        class_overrides[cid] = bg_th
                    else:
                        class_overrides[cid] = extra_conf
        else:
            active_classes = ALL_COCO_CLASSES if self.detect_all_obstacles else TARGET_CLASSES
            core_conf = float(conf_thresh)
            extra_conf = max(0.42, core_conf - 0.06) if self.detect_all_obstacles else core_conf
            if self.detect_all_obstacles:
                class_overrides = {}
                for cid, cname in active_classes.items():
                    if cid in CORE_TRAFFIC_CLASS_IDS:
                        class_overrides[cid] = core_conf
                    elif cname in _SMALL_HANDHELD_NAMES:
                        class_overrides[cid] = max(0.36, core_conf - 0.12)
                    elif cname in _NOISY_BACKGROUND_NAMES:
                        class_overrides[cid] = max(0.54, core_conf + 0.04)
                    else:
                        class_overrides[cid] = extra_conf
        return postprocess_yolov8(
            output_tensor=output_tensor,
            orig_shape=orig_shape,
            scale=scale,
            pad=pad,
            conf_thresh=core_conf,
            iou_thresh=self.iou_thresh,
            target_classes=active_classes,
            extra_class_conf_thresh=extra_conf,
            class_conf_overrides=class_overrides,
            is_custom_vocab=is_custom,
        )

    @staticmethod
    def filter_road_glitches(detections: List[Detection], orig_h: int, orig_w: int) -> List[Detection]:
        """Lọc nhiễu vạch kẻ đường/bóng phản chiếu quá nhỏ nằm sát vùng tiền cảnh mũi xe."""
        if orig_h < 240 or orig_w < 320 or not detections:
            return detections
        sane: List[Detection] = []
        for d in detections:
            if d.class_id in (2, 5, 7):  # Ô tô, Xe buýt, Xe tải
                w_frac = d.width / float(orig_w)
                h_frac = d.height / float(orig_h)
                cy_frac = d.cy / float(orig_h)
                top_frac = d.y1 / float(orig_h)
                bottom_frac = d.y2 / float(orig_h)
                aspect = d.width / max(1.0, d.height)
                if d.confidence < 0.50 and bottom_frac >= 0.72 and cy_frac >= 0.67:
                    if (w_frac < 0.085 and h_frac < 0.11) or (w_frac * h_frac < 0.0085):
                        continue
                if d.confidence < 0.55 and bottom_frac >= 0.86 and h_frac < 0.16 and w_frac < 0.18:
                    continue
                # Lọc hộp dẹt khổng lồ nằm sát mép dưới (vệt đèn pha chiếu mặt đường / phản chiếu taplo ban đêm)
                if top_frac >= 0.48 and bottom_frac >= 0.90:
                    if (w_frac >= 0.55 and aspect >= 2.35) or w_frac >= 0.85:
                        continue
            sane.append(d)
        return sane

    def detect(self, image: np.ndarray, low_light_adapt: bool = True) -> Tuple[List[Detection], float]:
        """
        Nhận diện đối tượng trên một ảnh OpenCV BGR.
        Tự động tăng cường thiếu sáng + Road-ROI Zoom khi trời tối/mưa.
        Trả về (danh_sách_detections, độ_trễ_ms)
        """
        if not self.is_ready or (self.session is None and self.cv_net is None) or image is None:
            return [], 0.0

        t0 = time.time()
        if low_light_adapt:
            sample = image[::4, ::4]
            raw_luma = float(np.mean(cv2.cvtColor(sample, cv2.COLOR_BGR2GRAY))) if image.size > 0 else 128.0
            # Chỉ kích hoạt nâng sáng CLAHE & hạ nhẹ ngưỡng khi khung cảnh THỰC SỰ tối (< 54),
            # tránh khuếch đại nhiễu hạt webcam trong phòng bình thường (luma ~60-85).
            if 2.0 <= raw_luma < 54.0:
                proc_img, mean_luma = enhance_low_light_frame(image, clahe=self._clahe)
                is_dark = True
                eff_conf = min(self.conf_thresh, max(0.40, self.conf_thresh - 0.06))
            else:
                proc_img = image
                is_dark = False
                eff_conf = self.conf_thresh
        else:
            proc_img = image
            is_dark = False
            eff_conf = self.conf_thresh

        detections = self._infer_single(proc_img, eff_conf)

        # Road-ROI Zoom Fallback: trong đêm tối / mưa nếu quét toàn khung chưa thấy xe ở phía trước,
        # phóng lớn vùng làn đường trung tâm để nhận diện xe ở xa/chìm trong bóng tối.
        if is_dark and not detections:
            h, w = proc_img.shape[:2]
            if h >= 120 and w >= 160:
                x0, y0 = int(w * 0.22), int(h * 0.28)
                x1, y1 = int(w * 0.78), int(h * 0.84)
                roi_dets = self._infer_single(proc_img[y0:y1, x0:x1], eff_conf)
                for rd in roi_dets:
                    detections.append(Detection(
                        x1=rd.x1 + x0,
                        y1=rd.y1 + y0,
                        x2=rd.x2 + x0,
                        y2=rd.y2 + y0,
                        confidence=rd.confidence,
                        class_id=rd.class_id,
                        class_name=rd.class_name,
                        track_id=rd.track_id,
                    ))

        # Lọc hình học phối cảnh: loại bỏ nhiễu mặt đường/vạch kẻ đường quá nhỏ ở vùng tiền cảnh sát mũi xe
        orig_h, orig_w = image.shape[:2]
        detections = self.filter_road_glitches(detections, orig_h, orig_w)

        latency_ms = (time.time() - t0) * 1000.0
        return detections, latency_ms


def _hungarian_assign(cost_matrix: np.ndarray, max_valid_cost: float = 1e5) -> List[Tuple[int, int]]:
    """
    Thuật toán Hungarian (Jonker-Volgenant / Munkres) tối ưu toàn cục 1-1 cho ma trận chi phí (N x M).
    Không phụ thuộc scipy; xử lý chuẩn cho cả N > M và N <= M.
    """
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
            val = float(cost[r_idx, c_idx])
            if val < max_valid_cost:
                if transposed:
                    pairs.append((c_idx, r_idx))
                else:
                    pairs.append((r_idx, c_idx))
    return pairs


class _VisualTrack:
    """
    Trạng thái bám vết Kalman Filter 4 chiều [cx, cy, vx, vy] cho từng đối tượng trên Camera.
    Hỗ trợ Adaptive Measurement Noise R theo YOLO confidence score.
    """
    _F = np.array([
        [1.0, 0.0, 1.0, 0.0],
        [0.0, 1.0, 0.0, 1.0],
        [0.0, 0.0, 0.96, 0.0],
        [0.0, 0.0, 0.0, 0.96],
    ], dtype=np.float64)
    _H = np.array([
        [1.0, 0.0, 0.0, 0.0],
        [0.0, 1.0, 0.0, 0.0],
    ], dtype=np.float64)
    _Q = np.diag([4.0, 4.0, 2.2, 2.2]).astype(np.float64)

    def __init__(self, track_id: int, det: Detection):
        self.track_id = track_id
        self.state = np.array([det.cx, det.cy, 0.0, 0.0], dtype=np.float64)
        self.P = np.diag([36.0, 36.0, 22.0, 22.0]).astype(np.float64)
        self.w = max(8.0, det.width)
        self.h = max(8.0, det.height)
        self.confidence = float(det.confidence)
        self.class_id = int(det.class_id)
        self.class_name = str(det.class_name)
        self._class_scores: Dict[int, Tuple[float, str]] = {
            self.class_id: (max(0.50, self.confidence) * 1.5, self.class_name)
        }
        self.hits = 1
        self.missed = 0
        self.pred_state = self.state.copy()
        self.pred_P = self.P.copy()
        self.disp_cx = float(det.cx)
        self.disp_cy = float(det.cy)
        self.disp_w = float(self.w)
        self.disp_h = float(self.h)

    @property
    def cx(self) -> float:
        return float(self.state[0])

    @property
    def cy(self) -> float:
        return float(self.state[1])

    @property
    def vx(self) -> float:
        return float(self.state[2])

    @property
    def vy(self) -> float:
        return float(self.state[3])

    def predict(self) -> Tuple[np.ndarray, np.ndarray]:
        self.pred_state = self._F @ self.state
        self.pred_P = self._F @ self.P @ self._F.T + self._Q
        return self.pred_state, self.pred_P

    def innovation_cov(self, base_r: float = 55.0) -> np.ndarray:
        return self._H @ self.pred_P @ self._H.T + np.diag([base_r, base_r])

    def update_kf(self, det: Detection, base_pos_var: float = 55.0, size_alpha: float = 0.35):
        # Adaptive R theo YOLO confidence: high conf -> R nhỏ (bám sát nhanh), low conf -> R lớn (tin prediction)
        conf_c = max(0.20, min(0.98, float(det.confidence)))
        # Tại conf=0.78 -> scale ~1.0; conf=0.92 -> scale ~0.42; conf=0.38 -> scale ~2.9
        r_scale = ((1.14 - conf_c) / 0.36) ** 2
        r_var = max(12.0, min(350.0, base_pos_var * r_scale))

        z = np.array([det.cx, det.cy], dtype=np.float64)
        y = z - (self._H @ self.pred_state)
        innov_dist = math.hypot(float(y[0]), float(y[1]))
        cur_spd = math.hypot(float(self.state[2]), float(self.state[3]))
        # Khi vật thể gần như đứng yên (lệch nhỏ), tăng hệ số giảm chấn để triệt tiêu rung viền do nhiễu hạt camera
        is_quasi_static = (innov_dist < 6.0 and cur_spd < 2.0)
        if is_quasi_static:
            r_var = min(420.0, r_var * 2.5)
        R = np.diag([r_var, r_var]).astype(np.float64)
        S = self._H @ self.pred_P @ self._H.T + R
        K = self.pred_P @ self._H.T @ np.linalg.inv(S)

        self.state = self.pred_state + K @ y
        self.state[2] = max(-55.0, min(55.0, self.state[2]))
        self.state[3] = max(-45.0, min(45.0, self.state[3]))
        I4 = np.eye(4, dtype=np.float64)
        self.P = (I4 - K @ self._H) @ self.pred_P

        # Adaptive EMA kích thước khung theo confidence (giảm chấn mạnh hơn khi đối tượng đứng yên)
        eff_sa = max(0.12, min(0.55, size_alpha * max(0.50, min(1.30, conf_c / 0.72))))
        if is_quasi_static:
            eff_sa = min(eff_sa, 0.14)
        self.w = eff_sa * max(8.0, det.width) + (1.0 - eff_sa) * self.w
        self.h = eff_sa * max(8.0, det.height) + (1.0 - eff_sa) * self.h

        # Vùng chết hiển thị (Display Deadband): khóa cứng góc khung bao khi dao động vi mô < 2.5px,
        # nhưng bám mượt tức thì ngay khi đối tượng dịch chuyển thật.
        dc = math.hypot(self.cx - self.disp_cx, self.cy - self.disp_cy)
        ds = max(abs(self.w - self.disp_w), abs(self.h - self.disp_h))
        new_spd = math.hypot(float(self.state[2]), float(self.state[3]))
        if dc < 2.5 and ds < 3.5 and new_spd < 1.8:
            pass
        elif dc < 7.0 and ds < 9.0 and new_spd < 3.0:
            self.disp_cx = 0.45 * self.cx + 0.55 * self.disp_cx
            self.disp_cy = 0.45 * self.cy + 0.55 * self.disp_cy
            self.disp_w = 0.40 * self.w + 0.60 * self.disp_w
            self.disp_h = 0.40 * self.h + 0.60 * self.disp_h
        else:
            self.disp_cx = self.cx
            self.disp_cy = self.cy
            self.disp_w = self.w
            self.disp_h = self.h

        self.confidence = 0.50 * conf_c + 0.50 * self.confidence

        # Class label hysteresis: tích lũy điểm tin cậy để nhãn không bị 1 frame nhiễu (vd: Xe buýt 22%) cướp mất
        for cid in list(self._class_scores.keys()):
            sc, cname = self._class_scores[cid]
            self._class_scores[cid] = (sc * 0.90, cname)
        d_cid = int(det.class_id)
        d_cname = str(det.class_name)
        vote_w = conf_c * (1.2 if d_cid == self.class_id else 1.0)
        prev_sc = self._class_scores.get(d_cid, (0.0, d_cname))[0]
        self._class_scores[d_cid] = (prev_sc + vote_w, d_cname)

        cur_sc = self._class_scores.get(self.class_id, (0.0, self.class_name))[0]
        best_cid, (best_sc, best_cname) = max(self._class_scores.items(), key=lambda kv: kv[1][0])
        if best_cid != self.class_id and ((best_sc > cur_sc * 1.25 and conf_c >= 0.55) or self.hits <= 1):
            self.class_id = best_cid
            self.class_name = best_cname

        self.hits += 1
        self.missed = 0

    def coast(self, orig_w: int, orig_h: int):
        self.missed += 1
        prev_cx, prev_cy = float(self.state[0]), float(self.state[1])
        damp = 0.72 if self.hits >= 5 else 0.45
        nvx = float(self.state[2]) * damp
        nvy = float(self.state[3]) * damp
        self.P = self.pred_P.copy()
        self.state[0] = max(self.w * 0.25, min(float(orig_w) - self.w * 0.25, prev_cx + nvx))
        self.state[1] = max(self.h * 0.25, min(float(orig_h) - self.h * 0.25, prev_cy + nvy))
        self.state[2] = nvx
        self.state[3] = nvy
        self.confidence *= 0.92
        self.disp_cx = self.cx
        self.disp_cy = self.cy


def _box_iou_xywh(ax: float, ay: float, aw: float, ah: float, bx: float, by: float, bw: float, bh: float) -> float:
    ax1, ay1, ax2, ay2 = ax - aw * 0.5, ay - ah * 0.5, ax + aw * 0.5, ay + ah * 0.5
    bx1, by1, bx2, by2 = bx - bw * 0.5, by - bh * 0.5, bx + bw * 0.5, by + bh * 0.5
    ix1, iy1 = max(ax1, bx1), max(ay1, by1)
    ix2, iy2 = min(ax2, bx2), min(ay2, by2)
    iw, ih = max(0.0, ix2 - ix1), max(0.0, iy2 - iy1)
    inter = iw * ih
    if inter <= 0.0:
        return 0.0
    union = (aw * ah) + (bw * bh) - inter
    return inter / union if union > 0.0 else 0.0


class DetectionTracker:
    """
    Bộ bám vết nâng cao (Kalman Filter + Hungarian Assignment + ByteTrack 2-tầng + Adaptive R):
    - Dự đoán trạng thái [cx, cy, vx, vy] bằng Kalman Filter giảm rung khung và giữ quỹ đạo mượt.
    - Ghép cặp tối ưu toàn cục 1-1 bằng Hungarian Algorithm (chống tráo ID khi xe cắt ngang).
    - ByteTrack 2-stage: ưu tiên ghép detection độ tin cậy cao trước, dùng detection thấp hơn để cứu track bị che khuất.
    - Adaptive R theo confidence score YOLO.
    """
    VEHICLE_CLASSES = {1, 2, 3, 5, 7}

    def __init__(
        self,
        iou_thresh: float = 0.20,
        pos_alpha: float = 0.42,
        size_alpha: float = 0.35,
        max_missed: int = 7,
        high_conf_thresh: float = 0.48,
    ):
        self.iou_thresh = float(iou_thresh)
        self.pos_alpha = float(pos_alpha)
        self.size_alpha = float(size_alpha)
        self.max_missed = int(max_missed)
        self.high_conf_thresh = float(high_conf_thresh)
        # Quy đổi pos_alpha sang base_pos_var cho Kalman Filter
        pa = max(0.15, min(0.85, self.pos_alpha))
        self.base_pos_var = 55.0 * ((0.42 / pa) ** 1.3)
        self._tracks: Dict[int, _VisualTrack] = {}
        self._next_id = 1
        self._lock = threading.Lock()

    def reset(self):
        with self._lock:
            self._tracks.clear()
            self._next_id = 1

    @staticmethod
    def _classes_compatible(cls_a: int, cls_b: int) -> bool:
        if cls_a == cls_b:
            return True
        return (cls_a in DetectionTracker.VEHICLE_CLASSES) and (cls_b in DetectionTracker.VEHICLE_CLASSES)

    def _build_cost_matrix(
        self,
        tids: List[int],
        det_indices: List[int],
        detections: List[Detection],
        strict_gate: bool = False,
    ) -> np.ndarray:
        INF_COST = 1e6
        n_t = len(tids)
        n_d = len(det_indices)
        cost = np.full((n_t, n_d), INF_COST, dtype=np.float64)
        if n_t == 0 or n_d == 0:
            return cost

        for r, tid in enumerate(tids):
            tr = self._tracks[tid]
            pred_cx = float(tr.pred_state[0])
            pred_cy = float(tr.pred_state[1])
            diag = max(30.0, math.hypot(tr.w, tr.h))
            tr_area = max(1.0, tr.w * tr.h)
            S_inv = np.linalg.inv(tr.innovation_cov(self.base_pos_var))
            max_dist = max(55.0, diag * (0.45 if strict_gate else 0.60))

            for c, d_idx in enumerate(det_indices):
                det = detections[d_idx]
                if not self._classes_compatible(tr.class_id, det.class_id):
                    continue
                det_w = max(8.0, det.width)
                det_h = max(8.0, det.height)
                area_ratio = (det_w * det_h) / tr_area
                if area_ratio < 0.28 or area_ratio > 3.5:
                    continue

                iou = _box_iou_xywh(pred_cx, pred_cy, tr.w, tr.h, det.cx, det.cy, det_w, det_h)
                center_dist = math.hypot(det.cx - pred_cx, det.cy - pred_cy)
                nu = np.array([det.cx - pred_cx, det.cy - pred_cy], dtype=np.float64)
                maha_sq = float(nu.T @ S_inv @ nu)

                iou_ok = iou >= (max(self.iou_thresh, 0.25) if strict_gate else self.iou_thresh)
                dist_ok = center_dist <= max_dist
                maha_ok = (not strict_gate) and (maha_sq <= 12.25) and (center_dist <= max_dist * 1.4)
                if iou_ok or dist_ok or maha_ok:
                    norm_dist = min(2.0, center_dist / max_dist)
                    maha_term = min(3.0, math.sqrt(max(0.0, maha_sq)) * 0.22)
                    cls_bonus = 0.0 if tr.class_id == det.class_id else 0.18
                    # Chi phí tối ưu: IoU thấp phạt nặng, Mahalanobis + khoảng cách chuẩn hóa
                    cost[r, c] = (1.0 - iou) * 2.2 + norm_dist * 0.8 + maha_term + cls_bonus
        return cost

    def update(self, detections: List[Detection], frame_shape: Tuple[int, int]) -> List[Detection]:
        orig_h, orig_w = int(frame_shape[0]), int(frame_shape[1])
        with self._lock:
            track_ids = list(self._tracks.keys())
            for tid in track_ids:
                self._tracks[tid].predict()

            # Tầng 1 (ByteTrack): ghép với detection độ tin cậy cao trước
            high_idx = [i for i, d in enumerate(detections) if d.confidence >= self.high_conf_thresh]
            low_idx = [i for i, d in enumerate(detections) if d.confidence < self.high_conf_thresh]

            matched_tracks = set()
            matched_dets = set()

            if track_ids and high_idx:
                cost1 = self._build_cost_matrix(track_ids, high_idx, detections, strict_gate=False)
                for r_idx, c_idx in _hungarian_assign(cost1):
                    tid = track_ids[r_idx]
                    d_idx = high_idx[c_idx]
                    self._tracks[tid].update_kf(detections[d_idx], self.base_pos_var, self.size_alpha)
                    matched_tracks.add(tid)
                    matched_dets.add(d_idx)

            # Tầng 2 (ByteTrack): cứu các track đã từng ổn định bị che khuất một phần bằng detection độ tin cậy thấp hơn
            rem_tracks = [
                tid for tid in track_ids
                if tid not in matched_tracks and (self._tracks[tid].hits >= 2 or self._tracks[tid].missed == 0)
            ]
            if rem_tracks and low_idx:
                cost2 = self._build_cost_matrix(rem_tracks, low_idx, detections, strict_gate=True)
                for r_idx, c_idx in _hungarian_assign(cost2):
                    tid = rem_tracks[r_idx]
                    d_idx = low_idx[c_idx]
                    self._tracks[tid].update_kf(detections[d_idx], self.base_pos_var, self.size_alpha)
                    matched_tracks.add(tid)
                    matched_dets.add(d_idx)

            # Cập nhật hoặc xóa các track chưa khớp (giữ mượt khi YOLO mất tạm thời)
            to_del: List[int] = []
            for tid in track_ids:
                if tid in matched_tracks:
                    continue
                tr = self._tracks[tid]
                tr.coast(orig_w, orig_h)
                if tr.hits < 2 and tr.confidence < 0.48:
                    to_del.append(tid)
                elif tr.missed > self.max_missed:
                    to_del.append(tid)

            for tid in to_del:
                del self._tracks[tid]

            # Thêm track mới cho detection độ tin cậy cao chưa ghép (hoặc detection chưa ghép nếu chưa có track)
            for d_idx, det in enumerate(detections):
                if d_idx in matched_dets:
                    continue
                tid = self._next_id
                self._next_id += 1
                self._tracks[tid] = _VisualTrack(tid, det)

            # Xuất danh sách Detection đã ổn định (lọc nháy 1-frame cho lớp phụ, khóa rung góc bằng disp_*)
            out: List[Detection] = []
            for tid in sorted(self._tracks.keys()):
                tr = self._tracks[tid]
                is_core = tr.class_id in CORE_TRAFFIC_CLASS_IDS
                if not is_core and tr.hits < 2 and tr.confidence < 0.68:
                    continue
                if not is_core and tr.missed > 2:
                    continue
                if tr.missed > 0 and tr.hits < 2 and tr.confidence < 0.50:
                    continue
                if tr.hits < 2 and tr.confidence < 0.48:
                    continue
                if tr.missed > 2 and tr.hits < 3:
                    continue
                if tr.missed > 0 and tr.confidence < 0.34:
                    continue
                x1 = max(0.0, min(float(orig_w), tr.disp_cx - tr.disp_w * 0.5))
                y1 = max(0.0, min(float(orig_h), tr.disp_cy - tr.disp_h * 0.5))
                x2 = max(0.0, min(float(orig_w), tr.disp_cx + tr.disp_w * 0.5))
                y2 = max(0.0, min(float(orig_h), tr.disp_cy + tr.disp_h * 0.5))
                if x2 - x1 >= 4.0 and y2 - y1 >= 4.0:
                    out.append(Detection(
                        x1=x1,
                        y1=y1,
                        x2=x2,
                        y2=y2,
                        confidence=min(0.99, max(0.01, tr.confidence)),
                        class_id=tr.class_id,
                        class_name=tr.class_name,
                        track_id=tid,
                        missed_frames=tr.missed,
                    ))
            return out


class DetectorWorker(QThread):
    """
    Luồng chạy nhận diện đối tượng ngầm, nhận khung hình qua push_frame.
    Chỉ xử lý khung hình mới nhất, tự động hủy bỏ khung hình cũ khi quá tải.
    """
    detections_ready = pyqtSignal(list, np.ndarray, float, float)  # detections, frame, latency_ms, frame_ts

    def __init__(
        self,
        model_path: str = "models/yolov8n.onnx",
        conf_thresh: float = 0.50,
        iou_thresh: float = 0.45,
        detect_all_obstacles: bool = False,
        use_gpu: bool = True,
        gpu_device_id: int = 0,
    ):
        super().__init__()
        self.detector = YOLOv8Detector(
            model_path,
            conf_thresh,
            iou_thresh,
            detect_all_obstacles=detect_all_obstacles,
            use_gpu=use_gpu,
            gpu_device_id=gpu_device_id,
        )
        self.tracker = DetectionTracker(iou_thresh=0.20, pos_alpha=0.42, size_alpha=0.35, max_missed=5)
        self.is_running = False
        self._lock = threading.Lock()
        self._infer_lock = threading.Lock()
        self._latest_frame: Optional[np.ndarray] = None
        self._latest_frame_ts: float = 0.0
        self.last_frame_ts: float = 0.0
        self._new_frame_event = threading.Event()

    def set_thresholds(self, conf_thresh: float, iou_thresh: float):
        self.detector.conf_thresh = conf_thresh
        self.detector.iou_thresh = iou_thresh

    def set_detect_all_obstacles(self, enabled: bool):
        self.detector.detect_all_obstacles = bool(enabled)
        self.tracker.reset()

    def set_use_gpu(self, enabled: bool):
        with self._infer_lock:
            self.detector.set_use_gpu(enabled)

    def set_model_path(self, model_path: str):
        with self._infer_lock:
            self.detector.set_model_path(model_path)
            self.tracker.reset()

    @property
    def model_short_name(self) -> str:
        return self.detector.model_short_name

    @property
    def device_label(self) -> str:
        return self.detector.device_label

    @property
    def is_gpu_active(self) -> bool:
        return self.detector.is_gpu_active

    def reset_tracker(self):
        self.tracker.reset()

    def push_frame(self, frame: np.ndarray, frame_ts: Optional[float] = None):
        """Đưa khung hình mới vào luồng nhận diện (ghi đè khung hình cũ nếu chưa xử lý xong)"""
        ts = float(frame_ts) if frame_ts is not None else time.monotonic()
        with self._lock:
            self._latest_frame = frame
            self._latest_frame_ts = ts
        self._new_frame_event.set()

    def stop(self):
        self.is_running = False
        self._new_frame_event.set()
        self.wait(3000)
        self.tracker.reset()

    def run(self):
        self.is_running = True
        self.tracker.reset()
        while self.is_running:
            # Chờ tín hiệu có khung hình mới
            has_new = self._new_frame_event.wait(timeout=0.05)
            if not self.is_running:
                break
            if not has_new:
                continue

            self._new_frame_event.clear()
            frame_to_process = None
            frame_ts = 0.0
            with self._lock:
                if self._latest_frame is not None:
                    frame_to_process = self._latest_frame
                    frame_ts = self._latest_frame_ts
                    self._latest_frame = None

            if frame_to_process is not None:
                with self._infer_lock:
                    raw_detections, latency_ms = self.detector.detect(frame_to_process)
                tracked = self.tracker.update(raw_detections, frame_to_process.shape[:2])
                self.last_frame_ts = frame_ts if frame_ts > 0.0 else time.monotonic()
                self.detections_ready.emit(tracked, frame_to_process, latency_ms, self.last_frame_ts)
