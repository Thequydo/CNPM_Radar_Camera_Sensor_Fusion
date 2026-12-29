# -*- coding: utf-8 -*-
"""
Module Ước lượng Độ sâu Đơn ảnh (Monocular Depth — Depth Anything V2 Small ONNX)
kết hợp Hiệu chuẩn Tỉ lệ khoảng cách theo Radar (Radar-Anchored Metric Depth Calibration).
- Chạy độc lập trên QThread ở nhịp ~8 Hz trên GPU (DirectML / CUDA), không làm giảm 30 FPS Camera.
- Hiệu chuẩn hệ số tỉ lệ k = d_radar * z_rel từ các mục tiêu đã ghép cặp Radar–Camera.
- Ước lượng khoảng cách riêng biệt (m) cho từng vật thể khi chip Radar chỉ trả về 1 slot
  hoặc vật thể nhỏ / bị che khuất (vd: người thứ 2, cây bút giơ trước người, cột điện, cây cối).
"""

import os
import sys
import time
import threading
from typing import Optional, Tuple, List

import cv2
import numpy as np
from PyQt6.QtCore import QThread, pyqtSignal

try:
    import onnxruntime as ort
except ImportError:
    ort = None

from detector_worker import ORT_GPU_LOCK


_IMAGENET_MEAN = np.array([0.485, 0.456, 0.406], dtype=np.float32).reshape(3, 1, 1)
_IMAGENET_STD = np.array([0.229, 0.224, 0.225], dtype=np.float32).reshape(3, 1, 1)


def sample_box_relative_depth(
    depth_map: Optional[np.ndarray],
    box_xyxy: Tuple[float, float, float, float],
    orig_shape: Tuple[int, int],
    percentile: float = 70.0,
    exclude_boxes_xyxy: Optional[List[Tuple[float, float, float, float]]] = None,
) -> Optional[float]:
    """
    Lấy giá trị độ sâu tương đối (Depth Anything V2: càng lớn càng gần) bên trong vùng lõi khung bao.
    Dùng vùng lõi 60% và cho phép loại trừ các khung bao nhỏ lồng bên trong (exclude_boxes_xyxy)
    để đo đúng độ sâu của đối tượng nền/chủ thể (vd: Người đứng sau cuốn Sách/Cặp cầm tay).
    """
    if depth_map is None or depth_map.size == 0:
        return None
    dh, dw = depth_map.shape[:2]
    oh, ow = int(orig_shape[0]), int(orig_shape[1])
    if oh <= 0 or ow <= 0 or dh <= 0 or dw <= 0:
        return None

    x1, y1, x2, y2 = box_xyxy
    bw = max(1.0, x2 - x1)
    bh = max(1.0, y2 - y1)
    def _sample_region(inset: float) -> Optional[float]:
        cx1 = x1 + bw * inset
        cx2 = x2 - bw * inset
        cy1 = y1 + bh * inset
        cy2 = y2 - bh * inset
        mx1 = max(0, min(dw - 1, int(round(cx1 * dw / ow))))
        mx2 = max(mx1 + 1, min(dw, int(round(cx2 * dw / ow))))
        my1 = max(0, min(dh - 1, int(round(cy1 * dh / oh))))
        my2 = max(my1 + 1, min(dh, int(round(cy2 * dh / oh))))
        patch = depth_map[my1:my2, mx1:mx2]
        if patch.size == 0:
            return None
        if not exclude_boxes_xyxy:
            return float(np.percentile(patch, percentile))
        valid_mask = np.ones(patch.shape[:2], dtype=bool)
        for ex1, ey1, ex2, ey2 in exclude_boxes_xyxy:
            emx1 = max(0, min(dw, int(round(ex1 * dw / ow))))
            emx2 = max(emx1, min(dw, int(round(ex2 * dw / ow))))
            emy1 = max(0, min(dh, int(round(ey1 * dh / oh))))
            emy2 = max(emy1, min(dh, int(round(ey2 * dh / oh))))
            rx1 = max(0, emx1 - mx1)
            rx2 = min(mx2 - mx1, emx2 - mx1)
            ry1 = max(0, emy1 - my1)
            ry2 = min(my2 - my1, emy2 - my1)
            if rx2 > rx1 and ry2 > ry1:
                valid_mask[ry1:ry2, rx1:rx2] = False
        unmasked = patch[valid_mask]
        if unmasked.size >= 4:
            return float(np.percentile(unmasked, percentile))
        return None

    # Ưu tiên lõi 60%; nếu khung nhỏ che kín lõi 60%, mở rộng ra vùng 90% (đầu/vai lộ ra) trước khi dự phòng lõi thô
    val = _sample_region(0.20)
    if val is None and exclude_boxes_xyxy:
        val = _sample_region(0.05)
    if val is None:
        cx1, cx2 = x1 + bw * 0.20, x2 - bw * 0.20
        cy1, cy2 = y1 + bh * 0.20, y2 - bh * 0.20
        mx1 = max(0, min(dw - 1, int(round(cx1 * dw / ow))))
        mx2 = max(mx1 + 1, min(dw, int(round(cx2 * dw / ow))))
        my1 = max(0, min(dh - 1, int(round(cy1 * dh / oh))))
        my2 = max(my1 + 1, min(dh, int(round(cy2 * dh / oh))))
        patch = depth_map[my1:my2, mx1:mx2]
        if patch.size == 0:
            return None
        val = float(np.percentile(patch, percentile))

    if not np.isfinite(val) or val <= 1e-4:
        return None
    return val


class RadarDepthCalibrator:
    """
    Hiệu chuẩn tỉ lệ mét từ bản đồ độ sâu tương đối (Depth Anything V2: giá trị càng lớn càng gần)
    dựa trên các điểm neo khoảng cách thật do cảm biến Radar HLK-LD2450 đo được:
        d_metric ≈ scale_k / z_rel
    """

    def __init__(self, ema_alpha: float = 0.25, max_age_sec: float = 15.0):
        self.ema_alpha = float(ema_alpha)
        self.max_age_sec = float(max_age_sec)
        self._scale_k: Optional[float] = None
        self._last_anchor_t: float = 0.0
        self._anchor_count: int = 0

    @property
    def is_calibrated(self) -> bool:
        if self._scale_k is None:
            return False
        return (time.monotonic() - self._last_anchor_t) <= self.max_age_sec

    @property
    def scale_k(self) -> Optional[float]:
        return self._scale_k

    def reset(self) -> None:
        self._scale_k = None
        self._last_anchor_t = 0.0
        self._anchor_count = 0

    def update_from_anchors(
        self,
        anchors: List[Tuple[float, float]],
        now_ts: Optional[float] = None,
    ) -> Optional[float]:
        """
        Cập nhật hệ số tỉ lệ k từ danh sách cặp (radar_distance_m, rel_depth_z).
        """
        valid_ks = []
        for dist_m, z_rel in anchors:
            if 0.30 <= dist_m <= 15.0 and z_rel is not None and z_rel > 1e-3:
                valid_ks.append(float(dist_m) * float(z_rel))
        if not valid_ks:
            return self._scale_k

        inst_k = float(np.median(valid_ks))
        if self._scale_k is None:
            self._scale_k = inst_k
        else:
            # Giới hạn bước nhảy đột biến khi có 1 frame nhiễu
            ratio = inst_k / max(1e-6, self._scale_k)
            if 0.35 <= ratio <= 2.8:
                self._scale_k = self.ema_alpha * inst_k + (1.0 - self.ema_alpha) * self._scale_k
            else:
                self._scale_k = 0.08 * inst_k + 0.92 * self._scale_k

        self._last_anchor_t = float(now_ts) if now_ts is not None else time.monotonic()
        self._anchor_count += 1
        return self._scale_k

    def estimate_distance_m(
        self,
        z_rel: Optional[float],
        now_ts: Optional[float] = None,
    ) -> Optional[float]:
        """Quy đổi độ sâu tương đối z_rel sang khoảng cách mét ước lượng (chỉ khi đã có mốc hiệu chuẩn Radar)."""
        if self._scale_k is None or z_rel is None or z_rel <= 1e-3:
            return None
        now = float(now_ts) if now_ts is not None else time.monotonic()
        if (now - self._last_anchor_t) > self.max_age_sec:
            return None
        est = self._scale_k / float(z_rel)
        if not np.isfinite(est):
            return None
        return max(0.25, min(25.0, est))


class DepthEstimator:
    """Bộ suy luận Depth Anything V2 Small (ONNX Runtime GPU DirectML / CUDA / CPU fallback)."""

    def __init__(
        self,
        model_path: str = "models/depth_anything_v2_small_fp16.onnx",
        input_size: int = 224,
        use_gpu: bool = True,
        gpu_device_id: int = 0,
    ):
        self.model_path = model_path
        # Depth Anything V2 yêu cầu kích thước chia hết cho 14 (patch size = 14)
        self.input_size = max(140, (int(input_size) // 14) * 14)
        self.use_gpu = bool(use_gpu)
        self.gpu_device_id = int(gpu_device_id)
        self.session = None
        self.input_name = None
        self.output_name = None
        self.is_ready = False
        self.active_provider = "CPUExecutionProvider"
        self.is_gpu_active = False
        self._load_model()

    def _load_model(self) -> None:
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
        if not os.path.exists(self.model_path) or ort is None:
            self.is_ready = False
            return

        try:
            avail = set(ort.get_available_providers())
            providers = []
            if self.use_gpu:
                if "CUDAExecutionProvider" in avail:
                    providers.append(("CUDAExecutionProvider", {"device_id": self.gpu_device_id}))
                if "DmlExecutionProvider" in avail:
                    providers.append(("DmlExecutionProvider", {"device_id": self.gpu_device_id}))
            providers.append("CPUExecutionProvider")

            opts = ort.SessionOptions()
            # Trên CPU, fusion LayerNorm của ORT có thể làm hỏng đồ thị FP16.
            opts.graph_optimization_level = (ort.GraphOptimizationLevel.ORT_ENABLE_BASIC
                                             if len(providers) == 1 else ort.GraphOptimizationLevel.ORT_ENABLE_ALL)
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
                try:
                    self.session = ort.InferenceSession(self.model_path, sess_options=opts, providers=providers)
                except Exception:
                    if len(providers) == 1:
                        raise
                    opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_BASIC
                    self.session = ort.InferenceSession(self.model_path, sess_options=opts,
                                                        providers=["CPUExecutionProvider"])
                self.input_name = self.session.get_inputs()[0].name
                self.output_name = self.session.get_outputs()[0].name
                active = self.session.get_providers()
                self.active_provider = active[0] if active else "CPUExecutionProvider"
                self.is_gpu_active = self.active_provider in ("CUDAExecutionProvider", "DmlExecutionProvider")
                self.is_ready = True

                # Warmup 1 frame trên GPU để không khựng khi bắt đầu giám sát
                if self.is_gpu_active:
                    try:
                        dummy = np.zeros((1, 3, self.input_size, self.input_size), dtype=np.float32)
                        self.session.run([self.output_name], {self.input_name: dummy})
                    except Exception:
                        pass
        except Exception as e:
            print(f"[CẢNH BÁO] Không khởi tạo được Depth Anything V2 ONNX: {e}")
            self.is_ready = False

    def set_use_gpu(self, enabled: bool) -> None:
        enabled = bool(enabled)
        if enabled == self.use_gpu and self.is_ready:
            return
        with ORT_GPU_LOCK:
            self.use_gpu = enabled
            self.session = None
            self.is_ready = False
            self._load_model()

    def estimate(self, bgr_frame: np.ndarray) -> Tuple[Optional[np.ndarray], float]:
        """Chạy suy luận bản đồ độ sâu tương đối (cao = gần) và trả về (depth_map_2d, latency_ms)."""
        if not self.is_ready or self.session is None or bgr_frame is None or bgr_frame.size == 0:
            return None, 0.0

        t0 = time.perf_counter()
        sz = self.input_size
        resized = cv2.resize(bgr_frame, (sz, sz), interpolation=cv2.INTER_LINEAR)
        rgb = cv2.cvtColor(resized, cv2.COLOR_BGR2RGB).astype(np.float32) / 255.0
        chw = np.transpose(rgb, (2, 0, 1))
        norm = (chw - _IMAGENET_MEAN) / _IMAGENET_STD
        blob = np.expand_dims(np.ascontiguousarray(norm), axis=0)

        with ORT_GPU_LOCK:
            sess = self.session
            if sess is None:
                return None, 0.0
            out = sess.run([self.output_name], {self.input_name: blob})[0]
        depth_2d = np.squeeze(out).astype(np.float32)
        # Đảm bảo giá trị dương ổn định (Depth Anything V2 xuất disparity/inverse depth >= 0)
        depth_2d = np.maximum(depth_2d, 1e-4)
        latency_ms = (time.perf_counter() - t0) * 1000.0
        return depth_2d, latency_ms


class DepthWorker(QThread):
    """Luồng nền ước lượng độ sâu ở nhịp ~8 Hz, tự bỏ khung cũ khi bận để không cản trở 30 FPS Camera."""
    depth_ready = pyqtSignal(np.ndarray, float, float)  # (depth_map, latency_ms, frame_ts)

    def __init__(
        self,
        model_path: str = "models/depth_anything_v2_small_fp16.onnx",
        input_size: int = 224,
        use_gpu: bool = True,
        gpu_device_id: int = 0,
        min_interval_sec: float = 0.12,
    ):
        super().__init__()
        self.estimator = DepthEstimator(
            model_path=model_path,
            input_size=input_size,
            use_gpu=use_gpu,
            gpu_device_id=gpu_device_id,
        )
        self.min_interval_sec = float(min_interval_sec)
        self.enabled = True
        self.is_running = False
        self._lock = threading.Lock()
        self._infer_lock = threading.Lock()
        self._latest_frame: Optional[np.ndarray] = None
        self._latest_frame_ts: float = 0.0
        self.last_frame_ts: float = 0.0
        self._new_frame_event = threading.Event()
        self._last_run_t = 0.0

    @property
    def is_ready(self) -> bool:
        return self.estimator.is_ready

    def set_enabled(self, enabled: bool) -> None:
        self.enabled = bool(enabled)

    def set_use_gpu(self, enabled: bool) -> None:
        with self._infer_lock:
            self.estimator.set_use_gpu(enabled)

    def push_frame(self, frame: np.ndarray, frame_ts: Optional[float] = None) -> None:
        if not self.enabled or not self.estimator.is_ready:
            return
        ts = float(frame_ts) if frame_ts is not None else time.monotonic()
        with self._lock:
            self._latest_frame = frame
            self._latest_frame_ts = ts
        self._new_frame_event.set()

    def stop(self) -> None:
        self.is_running = False
        self._new_frame_event.set()
        self.wait(3000)

    def run(self) -> None:
        self.is_running = True
        while self.is_running:
            has_new = self._new_frame_event.wait(timeout=0.06)
            if not self.is_running:
                break
            if not has_new or not self.enabled or not self.estimator.is_ready:
                self._new_frame_event.clear()
                continue

            now = time.monotonic()
            wait_left = self.min_interval_sec - (now - self._last_run_t)
            if wait_left > 0.005:
                time.sleep(min(wait_left, 0.05))
                continue

            self._new_frame_event.clear()
            frame_to_proc = None
            frame_ts = 0.0
            with self._lock:
                if self._latest_frame is not None:
                    frame_to_proc = self._latest_frame
                    frame_ts = self._latest_frame_ts
                    self._latest_frame = None

            if frame_to_proc is not None:
                self._last_run_t = time.monotonic()
                with self._infer_lock:
                    depth_map, lat_ms = self.estimator.estimate(frame_to_proc)
                if depth_map is not None:
                    self.last_frame_ts = frame_ts if frame_ts > 0.0 else time.monotonic()
                    self.depth_ready.emit(depth_map, lat_ms, self.last_frame_ts)
