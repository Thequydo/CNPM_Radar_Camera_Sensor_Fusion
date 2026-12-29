# -*- coding: utf-8 -*-
import os
import sys
import csv
import time
import math
import ctypes
import cv2
import numpy as np

from PyQt6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QLabel, QPushButton,
    QVBoxLayout, QHBoxLayout, QGridLayout, QComboBox, QCheckBox,
    QTableWidget, QTableWidgetItem, QHeaderView, QFileDialog,
    QMessageBox, QFrame, QGroupBox, QTabWidget, QSplitter,
    QLineEdit, QDoubleSpinBox, QStackedWidget, QDateEdit,
    QSlider, QProgressBar, QDialog, QSizePolicy, QMenu, QScrollArea,
    QGraphicsDropShadowEffect
)
from PyQt6.QtGui import (
    QImage, QPixmap, QFont, QColor, QIcon, QPainter, QPen, QAction,
    QBrush, QRadialGradient, QLinearGradient, QPolygonF
)
from PyQt6.QtCore import Qt, QTimer, pyqtSignal, QPointF, QRectF, QDate, QEvent

from config import (
    CAPTURES_DIR, LOGS_DIR, DANGER_DISTANCE_M, WARN_DISTANCE_M,
    DANGER_TTC_SEC, WARN_TTC_SEC, RADAR_DEFAULT_BAUDRATE,
    DEFAULT_OFFSET_X, DEFAULT_OFFSET_Y, config_manager
)
from radar_parser import RadarWorker, RadarTarget, get_available_ports
from camera_worker import CameraWorker, get_available_cameras
from simulation_player import SimulationPlayer, SessionRecorder
from detector_worker import DetectorWorker, Detection
from depth_worker import DepthWorker
from static_obstacles import StaticForeground
from fusion_engine import (
    FusionEngine, FusedObject, draw_fused_annotations,
    assess_camera_visibility, apply_fog_simulation
)
from radar_canvas import RadarCanvas
from alert_engine import AlertStateMachine, AlertSeverity, IncidentAggregator, SEVERITY_LEVELS
from sound_worker import SoundWorker
from async_logger import AsyncLogWorker
import database
from login_dialog import (
    LoginDialog, FirstRunSetupDialog, UserManagementDialog, ChangePasswordDialog, RegisterDialog
)
from snapshot_dialog import SnapshotViewerDialog
from ui_helpers import (
    show_confirm_dialog, show_info_dialog, apply_dark_titlebar, ensure_window_resizable,
    create_system_logo_icon, format_short_datetime, create_radar_vector_icon,
    create_user_icon, create_lock_icon, create_eye_icon, ensure_checkmark_icon,
    LoginBackgroundWidget, TargetDetailDialog
)

class MonitoringMixin:
    """Điều phối luồng Radar, Camera, AI, Fusion, Radar 2D và Cảnh báo thời gian thực."""

    def _init_workers(self):
        self._calibrated_replay = False
        is_sim = self.check_sim.isChecked()
        cam_flip = bool(config_manager.get("flip_camera_horizontal", False))
        self.camera_worker = CameraWorker(source=0, flip_horizontal=cam_flip, target_width=1280, target_height=720, target_fps=30)
        self.camera_worker.frame_ready.connect(self._on_camera_frame_captured)

        # Bộ nhận diện đối tượng YOLO-World Medium / YOLOv8n (ONNX Runtime) - hỗ trợ tăng tốc GPU RTX 4060
        model_path = str(config_manager.get("detector_model_path", "models/yolov8m-worldv2.onnx"))
        if not os.path.exists(model_path):
            meipass = getattr(sys, "_MEIPASS", None)
            cand_m = os.path.join(meipass, model_path) if meipass else ""
            if not (cand_m and os.path.exists(cand_m)):
                # Nếu người dùng vẫn còn cấu hình cũ yolov8s-worldv2.onnx -> tự động nâng lên yolov8m-worldv2.onnx
                upgraded = "models/yolov8m-worldv2.onnx"
                cand_u = os.path.join(meipass, upgraded) if meipass else ""
                if os.path.exists(upgraded) or (cand_u and os.path.exists(cand_u)):
                    model_path = upgraded
                else:
                    model_path = "models/yolov8n.onnx"
        conf_th = float(config_manager.get("detector_conf_threshold", 0.50))
        iou_th = float(config_manager.get("detector_iou_threshold", 0.45))
        detect_all = bool(config_manager.get("detect_all_obstacles", True))
        use_gpu = bool(config_manager.get("use_gpu", True))
        gpu_dev_id = int(config_manager.get("gpu_device_id", 0))
        depth_enabled = bool(config_manager.get("depth_enabled", True))
        depth_model_path = str(config_manager.get("depth_model_path", "models/depth_anything_v2_small_fp16.onnx"))
        self.detect_all_obstacles = detect_all
        self.show_radar_only_obstacles = bool(config_manager.get("show_radar_only_obstacles", False))
        self.use_gpu = use_gpu
        self.depth_enabled = depth_enabled
        self.current_depth_map = None
        self.current_depth_ts = 0.0
        self._last_det_frame_ts = 0.0
        self._depth_latency_ema = 0.0
        self._ai_latency_ema = 0.0
        self._last_gpu_badge_t = 0.0
        self.detector_worker = DetectorWorker(
            model_path=model_path,
            conf_thresh=conf_th,
            iou_thresh=iou_th,
            detect_all_obstacles=detect_all,
            use_gpu=use_gpu,
            gpu_device_id=gpu_dev_id,
        )
        self.detector_worker.detections_ready.connect(self._on_detections_ready)

        # Depth Anything V2 Small FP16 (GPU ~8Hz, đồng bộ ORT_GPU_LOCK): CHỈ phân biệt thứ tự gần–xa, không bịa số mét
        self.depth_worker = DepthWorker(
            model_path=depth_model_path,
            input_size=224,
            use_gpu=use_gpu,
            gpu_device_id=gpu_dev_id,
            min_interval_sec=0.12,
        )
        self.depth_worker.set_enabled(depth_enabled)
        self.depth_worker.depth_ready.connect(self._on_depth_map_ready)
        self._refresh_ai_device_badge()

        # Bộ máy Sensor Fusion kết hợp Radar & Camera
        self.fusion_engine = FusionEngine(
            hfov_deg=float(config_manager.get("camera_hfov_deg", 65.0)),
            offset_x_m=float(config_manager.get("offset_x_m", 0.0)),
            offset_y_m=float(config_manager.get("offset_y_m", 0.0)),
            invert_radar_x=bool(config_manager.get("invert_radar_x", True)),
            yaw_offset_deg=float(config_manager.get("yaw_offset_deg", 0.0)),
        )
        self._refresh_fusion_mode_badge()
        self._last_radar_rx_t = 0.0
        self._last_camera_t = 0.0
        self._live_watchdog = QTimer(self)
        self._live_watchdog.setInterval(100)
        self._live_watchdog.timeout.connect(self._check_live_timeout)
        self._cam_vis_state = ("NORMAL", 100.0, 100.0)
        self._last_vis_check_t = 0.0
        self._raw_smoothed_targets = []
        self._raw_fusion_targets = []
        self._verified_radar_ids = {}
        self._last_cam_det_t = 0.0
        self.current_detections = []
        self.current_depth_map = None
        self.current_depth_ts = 0.0
        if hasattr(self, "detector_worker"):
            self.detector_worker.reset_tracker()
        if hasattr(self, "fusion_engine") and hasattr(self.fusion_engine, "_radar_assoc_history"):
            self.fusion_engine._radar_assoc_history.clear()
        self._reset_peak_incident_snapshot()
        self._reset_live_incident_state()

        self.radar_worker = RadarWorker(is_simulation=is_sim)
        self.radar_worker.targets_ready.connect(self._on_radar_targets_ready)
        self.radar_worker.raw_status_ready.connect(self._on_raw_status_ready)
        self.radar_worker.status_changed.connect(self._on_radar_status_changed)

        # Bộ ghi phiên đo thật MP4 + CSV đồng bộ
        self.session_recorder = SessionRecorder()

        # Luồng phát lại Video thật + Radar CSV đồng bộ cho Chế độ mô phỏng
        self.sim_player = SimulationPlayer()
        self.sim_player.frame_ready.connect(self._on_camera_frame_captured)
        self.sim_player.calibrated_frame_ready.connect(self._on_calibrated_replay_frame)
        self.sim_player.targets_ready.connect(self._on_radar_targets_ready)
        self.sim_player.raw_status_ready.connect(self._on_raw_status_ready)
        self.sim_player.status_changed.connect(self._on_sim_status_changed)
        self.sim_player.loop_restarted.connect(self._on_sim_loop_restarted)

    def _get_bg_points_count(self) -> int:
        if config_manager.get("keep_static_targets", True):
            return 0
        if hasattr(self, "radar_worker") and hasattr(self.radar_worker, "pipeline"):
            return self.radar_worker.pipeline.background.get_points_count()
        try:
            from radar_parser import BackgroundModel
            return BackgroundModel().get_points_count()
        except Exception:
            return 0

    def _on_raw_status_ready(self, raw_status_list: list):
        """Cập nhật bảng gỡ lỗi 3 slot thô của Radar (Bước E) - làm mượt tần suất ~5 Hz để dễ đọc"""
        # Dữ liệu dưới ngưỡng không đủ để công bố số mét. Bỏ qua slot trống,
        # điểm phía sau và ngoài góc, kể cả khi bảng chẩn đoán đang ẩn.
        if not getattr(self, "_live_stopped", False):
            near = any(e["status"] == "dưới min_range" and (t := e["target"]).valid
                       and t.y_m > 0 and 0 < t.distance_m < config_manager.get("min_range_m", .5)
                       and abs(t.angle_deg) <= config_manager.get("max_angle_deg", 60.)
                       for e in raw_status_list)
            now = time.monotonic()
            if near and now - getattr(self, "_near_sample_t", -1.) <= .25:
                self._near_until = now + .3
            self._near_sample_t = now if near else -1.
        if not hasattr(self, "radar_debug_table") or not self.radar_debug_group.isVisible():
            return
        now = time.monotonic()
        if now - self._last_debug_table_t < 0.20:
            return
        self._last_debug_table_t = now
        for row_idx in range(3):
            if row_idx < len(raw_status_list):
                entry = raw_status_list[row_idx]
                t = entry["target"]
                st = entry["status"]
                it_name = QTableWidgetItem(f"Đối tượng {t.target_id}")
                it_name.setToolTip(f"Mục tiêu bám vết: Đối tượng {t.target_id}")
                self.radar_debug_table.setItem(row_idx, 0, it_name)
                
                it_x = QTableWidgetItem(f"{t.x_m:+.2f}")
                it_x.setToolTip(f"Tọa độ X: {t.x_m:+.2f} m")
                self.radar_debug_table.setItem(row_idx, 1, it_x)
                
                it_y = QTableWidgetItem(f"{t.y_m:.2f}")
                it_y.setToolTip(f"Tọa độ Y (cự ly tiến): {t.y_m:.2f} m")
                self.radar_debug_table.setItem(row_idx, 2, it_y)
                
                it_v = QTableWidgetItem(f"{t.speed_kmh:+.1f}")
                it_v.setToolTip(f"Vận tốc Doppler: {t.speed_kmh:+.1f} km/h")
                self.radar_debug_table.setItem(row_idx, 3, it_v)
                
                st_item = QTableWidgetItem(st)
                st_item.setToolTip(f"Trạng thái lọc: {st}")
                if st == "được giữ":
                    st_item.setForeground(QColor("#2ECC71"))
                elif st == "trùng nền":
                    st_item.setForeground(QColor("#94A3B8"))
                else:
                    st_item.setForeground(QColor("#F39C12"))
                self.radar_debug_table.setItem(row_idx, 4, st_item)
            else:
                it_slot = QTableWidgetItem(f"Đối tượng {row_idx+1}")
                it_slot.setToolTip(f"Kênh Radar #{row_idx+1} (Chưa phát hiện)")
                self.radar_debug_table.setItem(row_idx, 0, it_slot)
                self.radar_debug_table.setItem(row_idx, 1, QTableWidgetItem("--"))
                self.radar_debug_table.setItem(row_idx, 2, QTableWidgetItem("--"))
                self.radar_debug_table.setItem(row_idx, 3, QTableWidgetItem("--"))
                st_item = QTableWidgetItem("trống")
                st_item.setForeground(QColor("#64748B"))
                self.radar_debug_table.setItem(row_idx, 4, st_item)

    def _on_radar_status_changed(self, message: str, ok: bool):
        if hasattr(self, "radar_conn_label"):
            color = "#2ECC71" if ok else "#64748B"
            if "Ngừng kết nối" in message or "Mất kết nối" in message or "Lỗi" in message or "Không tìm thấy" in message:
                color = "#E74C3C" if not ok else "#2ECC71"
            bg_cnt = self._get_bg_points_count()
            bg_suffix = f" | Nền: {bg_cnt} điểm" if ok else ""
            full_msg = f"{message}{bg_suffix}"
            self.radar_conn_label.setToolTip(f"Trạng thái Radar: {full_msg}")
            
            # Hiển thị gọn trên thanh Header với chấm màu kỹ thuật đồng nhất
            if ok and "COM" in message:
                port_part = message.split("|")[0].replace("Đã kết nối", "").replace("(", "").replace(")", "").strip()
                disp_msg = f"<font color='{color}'>●</font> Radar: {port_part}"
            elif ok:
                disp_msg = f"<font color='{color}'>●</font> Radar: Đã kết nối"
            elif "Chờ" in message or "đang dừng" in message.lower():
                disp_msg = f"<font color='{color}'>●</font> Radar: Chờ kết nối"
            else:
                disp_msg = f"<font color='{color}'>●</font> Radar: Mất kết nối"

            self.radar_conn_label.setText(disp_msg)
            chip_style = (
                "background-color: #161A1F; border: 1px solid #2A313A; border-radius: 4px; "
                "padding: 3px 8px; font-size: 11px; font-weight: 600; color: #E2E8F0;"
            )
            self.radar_conn_label.setStyleSheet(chip_style)

    def _set_camera_idle_placeholder(self):
        self.camera_view.setText(
            "<div style='text-align: center; padding: 24px;'>"
            "<div style='font-size: 34px; color: #475569; margin-bottom: 8px;'>📷</div>"
            "<div style='font-size: 14px; font-weight: 700; color: #CBD5E1;'>Camera chưa kích hoạt</div>"
            "<div style='font-size: 12px; color: #64748B; margin-top: 4px;'>Nhấn \"Bắt đầu giám sát\" để truyền nhận dữ liệu hình ảnh trực tiếp</div>"
            "</div>"
        )
        self.camera_view.setStyleSheet("background-color: #161A1F; border: none; border-radius: 4px;")

    def _refresh_ports(self):
        self.combo_ports.clear()
        ports = get_available_ports()
        if ports:
            self.combo_ports.addItems(ports)
            for i, p in enumerate(ports):
                if "COM5" in p or "CP210" in p or "Silicon" in p:
                    self.combo_ports.setCurrentIndex(i)
                    break
        else:
            self.combo_ports.addItem("Không tìm thấy COM")

    def _refresh_cameras(self):
        self.combo_camera.clear()
        cams = get_available_cameras()
        self.combo_camera.addItems(cams)
        for i, c in enumerate(cams):
            if "Iriun" in c or "1" in c:
                self.combo_camera.setCurrentIndex(i)
                break

    def _resolve_captures_dir(self) -> str:
        """Tìm thư mục captures tương thích cả chạy .py lẫn PyInstaller .exe (ở gốc hoặc dist/)"""
        candidates = [
            CAPTURES_DIR,
            os.path.join(os.path.dirname(os.path.abspath(__file__)), "captures"),
            os.path.abspath(os.path.join(os.path.dirname(CAPTURES_DIR), "..", "captures")),
        ]
        for c in candidates:
            if (
                os.path.isdir(os.path.join(c, "nexar_samples"))
                or os.path.isdir(os.path.join(c, "scenario"))
                or os.path.isdir(os.path.join(c, "custom_scenarios"))
            ):
                return c
        return CAPTURES_DIR

    def _refresh_sim_scenarios(self):
        """Nạp danh sách video mô phỏng thực tế (nuScenes & kịch bản mặc định)"""
        if not hasattr(self, "combo_sim_scenario"):
            return
        self.combo_sim_scenario.clear()
        captures_dir = self._resolve_captures_dir()

        # 0. Các phiên đo thật đã ghi (recorded_sessions/*.mp4 + .csv)
        rec_dir = os.path.join(captures_dir, "recorded_sessions")
        if os.path.isdir(rec_dir):
            for fname in sorted(os.listdir(rec_dir), reverse=True):
                if not fname.lower().endswith((".mp4", ".avi")):
                    continue
                vpath = os.path.join(rec_dir, fname)
                cpath = os.path.splitext(vpath)[0] + ".csv"
                self.combo_sim_scenario.addItem(f"[Đo thật COM5] {fname}", {
                    "video": vpath,
                    "csv": cpath if os.path.exists(cpath) else "",
                    "alert_start": 0.0,
                })

        # 0b. Bộ video giao thông chọn lọc (captures/custom_scenarios/*.mp4 + .csv)
        custom_dir = os.path.join(captures_dir, "custom_scenarios")
        custom_labels = {
            "BinhThuong_03_scene-0553.mp4": "Giao thông bình thường 01 (Ngã tư)",
            "BinhThuong_04_scene-0757.mp4": "Giao thông bình thường 02 (Đường phố)",
            "PhanhGap_01_scene-0695.mp4": "Phanh gấp 01 (Xe đối đầu)",
            "PhanhGap_03_scene-0730.mp4": "Phanh gấp 02 (Theo bám xe trước)",
        }
        if os.path.isdir(custom_dir):
            for fname in sorted(os.listdir(custom_dir)):
                if not fname.lower().endswith((".mp4", ".avi", ".mkv")):
                    continue
                vpath = os.path.join(custom_dir, fname)
                cpath = os.path.splitext(vpath)[0] + ".csv"
                desc = custom_labels.get(fname, "")
                if fname.startswith("TAD_BinhThuong_"):
                    item_lbl = f"[TAD · Mô phỏng] Bình thường {fname.split('_')[2]}"
                elif fname.startswith("TAD_VaCham_"):
                    item_lbl = f"[TAD · Mô phỏng] Va chạm {fname.split('_')[2]}"
                else:
                    item_lbl = f"[nuScenes · {desc}] {fname}" if desc else f"[nuScenes] {fname}"
                self.combo_sim_scenario.addItem(item_lbl, {
                    "video": vpath,
                    "csv": cpath if os.path.exists(cpath) else "",
                    "alert_start": 0.0,
                })

        # 1. Đọc danh sách video Nexar đã tải
        nexar_root = os.path.join(captures_dir, "nexar_samples", "train")
        scene_vi = {
            "Urban": "Đô thị", "Highway": "Cao tốc", "Sub-urban": "Ngoại thành",
            "Rural": "Nông thôn", "Industrial": "KCN", "Nature": "Đường đồi",
        }
        weather_vi = {"Clear": "Quang", "Rain": "Mưa", "Cloudy": "Âm u", "Snow": "Tuyết"}
        light_vi = {"Normal": "Ngày", "Dark": "Đêm", "Twilight": "Chạng vạng", "Bright": "Nắng gắt"}

        for sub, tag in (("positive", "Sự cố"), ("negative", "Bình thường")):
            sub_dir = os.path.join(nexar_root, sub)
            if not os.path.isdir(sub_dir):
                continue
            meta_map = {}
            meta_csv = os.path.join(sub_dir, "metadata.csv")
            if os.path.exists(meta_csv):
                try:
                    with open(meta_csv, "r", encoding="utf-8") as f:
                        for row in csv.DictReader(f):
                            meta_map[row.get("file_name", "")] = row
                except Exception:
                    pass

            for fname in sorted(os.listdir(sub_dir)):
                if not fname.lower().endswith((".mp4", ".avi")):
                    continue
                vpath = os.path.join(sub_dir, fname)
                cpath = os.path.splitext(vpath)[0] + ".csv"
                info = meta_map.get(fname, {})
                l_txt = light_vi.get(info.get("light_conditions", ""), "")
                w_txt = weather_vi.get(info.get("weather", ""), "")
                s_txt = scene_vi.get(info.get("scene", ""), "")
                desc_parts = [p for p in (tag, s_txt, w_txt, l_txt) if p]
                label = f"[Nexar · {' · '.join(desc_parts)}] {fname}"

                alert_start = 0.0
                if sub == "positive" and info.get("time_of_alert"):
                    try:
                        alert_start = max(0.0, float(info["time_of_alert"]) - 5.0)
                    except Exception:
                        alert_start = 0.0

                self.combo_sim_scenario.addItem(label, {
                    "video": vpath,
                    "csv": cpath if os.path.exists(cpath) else "",
                    "alert_start": alert_start,
                })

        # 2. Kịch bản hình hộp mặc định (nếu có)
        scen_vid = os.path.join(captures_dir, "scenario", "scenario_video.mp4")
        scen_csv = os.path.join(captures_dir, "scenario", "scenario_radar.csv")
        if os.path.exists(scen_vid):
            self.combo_sim_scenario.addItem("[Mặc định · Hình hộp 2D] scenario_video.mp4", {
                "video": scen_vid,
                "csv": scen_csv if os.path.exists(scen_csv) else "",
                "alert_start": 0.0,
            })

        # 3. Fallback tổng hợp hình hộp tự động không cần tệp
        self.combo_sim_scenario.addItem("[Tự động] Mô phỏng hình hộp 2D (Không cần tệp)", {
            "video": "",
            "csv": "",
            "alert_start": 0.0,
        })

    def _browse_sim_video(self):
        """Cho phép người dùng chọn bất kỳ tệp video (.mp4/.avi) nào để chạy mô phỏng"""
        start_dir = self._resolve_captures_dir()
        vpath, _ = QFileDialog.getOpenFileName(
            self,
            "Chọn tệp Video cho Chế độ Mô phỏng",
            start_dir if os.path.isdir(start_dir) else "",
            "Tệp Video (*.mp4 *.avi *.mkv);;Tất cả tệp (*.*)",
        )
        if not vpath:
            return

        cpath = os.path.splitext(vpath)[0] + ".csv"
        if not os.path.exists(cpath):
            cpath = ""
        label = f"[Tệp tự chọn] {os.path.basename(vpath)}" + (" (+CSV)" if cpath else " (chỉ Video + YOLO)")
        self.combo_sim_scenario.insertItem(0, label, {
            "video": vpath,
            "csv": cpath,
            "alert_start": 0.0,
        })
        self.combo_sim_scenario.setCurrentIndex(0)

    def _on_sim_status_changed(self, msg: str, ok: bool):
        if hasattr(self, "status_bar_msg"):
            self.status_bar_msg.setText(msg)

    def _toggle_simulation_mode(self):
        sim = self.check_sim.isChecked()
        self.camera_worker.set_simulation(sim)
        self.radar_worker.set_simulation(sim)
        if hasattr(self, "sim_controls_box"):
            self.sim_controls_box.setEnabled(sim)
        if hasattr(self, "sim_banner"):
            self.sim_banner.setVisible(sim)
        for w in (self.combo_ports, self.btn_refresh_ports, self.combo_baud, self.combo_camera, self.btn_refresh_cams):
            w.setEnabled(not sim)

    def _toggle_invert_x(self):
        inv = self.check_invert_x.isChecked()
        self.radar_canvas.set_invert_x(inv)
        if hasattr(self, "fusion_engine"):
            self.fusion_engine.invert_radar_x = inv

    def _toggle_monitoring(self):
        """Bật hoặc dừng giám sát hệ thống qua nút bấm duy nhất của Người vận hành"""
        is_running = False
        if hasattr(self, 'camera_worker') and self.camera_worker.isRunning():
            is_running = True
        elif hasattr(self, 'sim_player') and self.sim_player.isRunning():
            is_running = True

        if is_running:
            self._stop_system()
        else:
            self._start_system()

    def _resolve_live_radar_port(self, current_port: str) -> str:
        """Tự quét lại cổng COM khi Radar mới cắm sau lúc mở app hoặc tài khoản User không có tab Thiết bị."""
        cur = (current_port or "").strip()
        avail = get_available_ports()
        if cur and cur.upper().startswith("COM") and cur in avail:
            return cur
        self._refresh_ports()
        return self.combo_ports.currentText().strip()

    def _start_system(self):
        sim = self.check_sim.isChecked()
        port = self.combo_ports.currentText().strip() if sim else self._resolve_live_radar_port(self.combo_ports.currentText())
        baud = int(self.combo_baud.currentText())
        self._telemetry_ema.clear()
        self._last_telemetry_render_t = 0.0
        self._last_telemetry_sev = None
        self._last_telemetry_tid = None
        self._last_frame_render_t = 0.0
        self._prev_flow_gray = None
        self._detections_fresh = False
        if hasattr(self, "detector_worker"):
            self.detector_worker.reset_tracker()

        self._calibrated_replay = False
        self._last_radar_rx_t = self._last_det_frame_ts = self._last_det_ready_t = 0.0
        self._last_camera_t = 0.0
        self._raw_fusion_targets = []
        self._raw_smoothed_targets = []
        self._measurement_notice = ""
        self._near_sample_t = -1.
        self._near_until = 0.
        self._foreground = StaticForeground()
        self._camera_names = ()
        self._count_key = None
        self._last_live_update = None
        self._telemetry_key = None
        self._live_started_t = time.monotonic()
        self._live_stopped = False
        self.fusion_engine.reset_tracking()
        self._verified_radar_ids = {}
        self._last_cam_det_t = 0.0
        self.current_detections = []
        self.current_depth_map = None
        self.current_depth_ts = 0.0
        if hasattr(self, "detector_worker"):
            self.detector_worker.reset_tracker()
        if hasattr(self, "fusion_engine") and hasattr(self.fusion_engine, "_radar_assoc_history"):
            self.fusion_engine._radar_assoc_history.clear()
        self._reset_live_incident_state()
        if hasattr(self, "radar_canvas"):
            self.radar_canvas.set_simulation_mode(sim)

        if sim:
            if hasattr(self, "incident_aggregator"):
                self.incident_aggregator.cooldown_sec = float(config_manager.get("incident_cooldown_sec", 2.0))
            scen = self.combo_sim_scenario.currentData() if hasattr(self, "combo_sim_scenario") else None
            if scen is None:
                scen = {"video": "", "csv": "", "alert_start": 0.0}
            start_sec = scen.get("alert_start", 0.0) if (hasattr(self, "check_sim_jump") and self.check_sim_jump.isChecked()) else 0.0
            self.sim_player.set_paths(scen.get("video", ""), scen.get("csv", ""), start_sec=start_sec)
            self._calibrated_replay = self.sim_player.calibrated_replay
            self.radar_canvas.set_simulation_mode(True, calibrated=self._calibrated_replay)
            if hasattr(self, "alert_state_machine"):
                self.alert_state_machine.reload_config()
                self.alert_state_machine.reset()
                self.alert_state_machine.hysteresis_sec = min(self.alert_state_machine.hysteresis_sec, 0.5)
                self.alert_state_machine.near_hold_sec = min(self.alert_state_machine.near_hold_sec, 0.8)
            if hasattr(self, "incident_aggregator"):
                self.incident_aggregator.cooldown_sec = 0.5
                if self._calibrated_replay:
                    # Clip phát lại đã cắt sẵn kết thúc sau va chạm: không giữ Đỏ vùng mù 2s và hạ mức nhanh
                    self.alert_state_machine.near_hold_sec = 0.0
                    self.alert_state_machine.hysteresis_sec = 0.5
            # Luôn bật DetectorWorker (YOLOv8) kể cả khi phát lại kịch bản có CSV để vẽ khung cho mọi phương tiện/người trong video
            if hasattr(self, "detector_worker"):
                self.detector_worker.start()
            self._refresh_fusion_mode_badge()
            self.sim_player.start()
            self._on_radar_status_changed("Mô phỏng (CSV)", True)
            if hasattr(self, "combo_sim_scenario"):
                self.combo_sim_scenario.setEnabled(False)
                self.btn_browse_sim.setEnabled(False)
                self.check_sim_jump.setEnabled(False)
        else:
            cam_text = self.combo_camera.currentText()
            cam_idx = 0
            try:
                parts = cam_text.split(":")
                cam_idx = int(parts[0].replace("Camera", "").strip())
            except Exception:
                cam_idx = 1 if "Iriun" in cam_text else 0

            self.radar_worker.port = port
            self.radar_worker.baudrate = baud
            self.radar_worker.set_simulation(False)
            if hasattr(self, "alert_state_machine"):
                self.alert_state_machine.reload_config()
                self.alert_state_machine.reset()
                self.alert_state_machine.hysteresis_sec = min(self.alert_state_machine.hysteresis_sec, 0.5)
                self.alert_state_machine.near_hold_sec = min(self.alert_state_machine.near_hold_sec, 0.8)
            if hasattr(self, "incident_aggregator"):
                self.incident_aggregator.cooldown_sec = 0.5

            self.camera_worker.set_source(cam_idx)
            self.camera_worker.set_flip(self.check_cfg_flip_cam.isChecked() if hasattr(self, 'check_cfg_flip_cam') else False)
            self.camera_worker.set_simulation(False)

            self.camera_worker.start()
            self.detector_worker.start()
            if hasattr(self, "depth_worker") and self.depth_worker.is_ready:
                self.depth_worker.start()
            self.radar_worker.start()
            self._live_watchdog.start()

        self.btn_start.setEnabled(False)
        self.btn_stop.setEnabled(True)
        self.check_sim.setEnabled(False)
        if hasattr(self, "btn_record_session"):
            self.btn_record_session.setEnabled(True)

        if hasattr(self, 'btn_monitor_toggle'):
            self.btn_monitor_toggle.setText("Dừng giám sát")
            self.btn_monitor_toggle.setStyleSheet("""
                QPushButton {
                    background-color: #EF4444;
                    color: #FFFFFF;
                    font-size: 14px;
                    font-weight: 700;
                    border-radius: 6px;
                    padding: 8px 16px;
                    border: 1px solid #DC2626;
                }
                QPushButton:hover {
                    background-color: #DC2626;
                }
                QPushButton:pressed {
                    background-color: #B91C1C;
                }
            """)
        if hasattr(self, 'lbl_system_status'):
            self.lbl_system_status.setText("Trạng thái: <font color='#34D399'><b>Đang giám sát</b></font>")
        if hasattr(self, 'cam_conn_label'):
            self.cam_conn_label.setText("<font color='#2ECC71'>●</font> Camera: Hoạt động")
        if hasattr(self, 'status_banner'):
            self.status_banner.setText("AN TOÀN")
            self.status_banner.setStyleSheet("background-color: #064E3B; color: #34D399; border: 1px solid #059669; border-radius: 4px; padding: 5px 16px; font-weight: 800; font-size: 14px;")
            self.status_banner.setToolTip("Trạng thái: An toàn - Không có nguy cơ")
        if hasattr(self, 'status_reason_label'):
            self.status_reason_label.setText("Đang giám sát - Không phát hiện nguy cơ va chạm trong vùng quét")
        if hasattr(self, 'radar_canvas'):
            self.radar_canvas.set_monitoring(True)

    def _is_admin_session(self) -> bool:
        """Kiểm tra phiên hiện tại có quyền Quản trị viên hay không (mặc định True nếu test độc lập chưa đăng nhập)."""
        sess = getattr(self, "user_session", None)
        if sess is None:
            return True
        return str(sess.get("role", "")).lower() == "admin"

    def _toggle_session_recording(self):
        """Bắt đầu / dừng ghi đồng thời video Camera (.mp4) và dữ liệu Radar (.csv)."""
        if not self._is_admin_session():
            return
        if not hasattr(self, "session_recorder"):
            return
        if not self.session_recorder.is_recording:
            if not getattr(self, "is_monitoring", False):
                return
            out_dir = os.path.join(self._resolve_captures_dir(), "recorded_sessions")
            fshape = self.current_frame.shape[:2] if getattr(self, "current_frame", None) is not None else None
            fps_val = self.current_fps if getattr(self, "current_fps", 0.0) >= 5.0 else 30.0
            self.session_recorder.start(out_dir, frame_shape=fshape, fps=fps_val)
            if hasattr(self, "btn_record_session"):
                self.btn_record_session.setText("⏹ Dừng ghi")
                self.btn_record_session.setStyleSheet(
                    "QPushButton { background-color: #B45309; color: #FFFFFF; border: 1px solid #F59E0B; "
                    "border-radius: 5px; padding: 5px 10px; font-size: 11px; font-weight: 700; }"
                )
        else:
            info = self.session_recorder.stop()
            if hasattr(self, "btn_record_session"):
                self.btn_record_session.setText("⏺ Ghi phiên đo")
                self.btn_record_session.setStyleSheet(
                    "QPushButton { background-color: #1E293B; color: #E2E8F0; border: 1px solid #475569; "
                    "border-radius: 5px; padding: 5px 10px; font-size: 11px; font-weight: 600; } "
                    "QPushButton:hover:enabled { background-color: #334155; } "
                    "QPushButton:disabled { color: #64748B; border-color: #334155; }"
                )
            self._refresh_sim_scenarios()
            if info.get("recorded"):
                show_info_dialog(
                    self,
                    "Đã lưu phiên đo thật",
                    f"Đã lưu {info['frames']} khung hình và {info['radar_rows']} dòng Radar:\n"
                    f"- Video: {os.path.basename(info['mp4'])}\n"
                    f"- Radar CSV: {os.path.basename(info['csv'])}\n\n"
                    "Phiên đo đã được thêm vào danh sách trong tab Mô phỏng để phát lại bất cứ lúc nào."
                )

    def _refresh_fusion_mode_badge(
        self,
        camera_degraded: bool = False,
        has_radar: bool = False,
        has_rcs_assist: bool = False,
        has_radar_only: bool = False,
    ) -> None:
        """Cập nhật nhãn trạng thái ghép cặp ở màn hình giám sát (cache để tránh gọi setStyleSheet 30 lần/giây)."""
        if not hasattr(self, "fusion_mode_badge"):
            return
        if camera_degraded and has_radar:
            key = "degraded"
            text = "Dự phòng: Ưu tiên Radar (Camera mờ/tối)"
            style = (
                "background-color: #78350F; color: #FCD34D; border: 1px solid #D97706; "
                "border-radius: 4px; padding: 4px 10px; font-size: 11px; font-weight: 700;"
            )
        elif has_rcs_assist:
            key = "rcs"
            text = "Giữ dấu Camera (Che khuất RCS)"
            style = (
                "background-color: #713F12; color: #FDE047; border: 1px solid #EAB308; "
                "border-radius: 4px; padding: 4px 10px; font-size: 11px; font-weight: 700;"
            )
        elif has_radar_only:
            key = "radar_only"
            text = "Vật cản Radar độc lập (Cột / Cây / Vật lạ)"
            style = (
                "background-color: #78350F; color: #FCD34D; border: 1px solid #D97706; "
                "border-radius: 4px; padding: 4px 10px; font-size: 11px; font-weight: 700;"
            )
        else:
            if self._calibrated_replay:
                text = (
                    "Dữ liệu mô phỏng ước lượng từ video"
                    if self.sim_player.video_estimate
                    else "Phát lại nuScenes · Hiệu chuẩn và nhãn gốc"
                )
            else:
                text = "Ghép cặp: Mahalanobis + Hungarian"
            key = f"normal:{text}"
            style = (
                "background-color: #0F2942; color: #7DD3FC; border: 1px solid #0284C7; "
                "border-radius: 4px; padding: 4px 10px; font-size: 11px; font-weight: 700;"
            )

        if getattr(self, "_last_fusion_badge_key", None) == key:
            return
        self._last_fusion_badge_key = key
        self.fusion_mode_badge.setVisible(True)
        self.fusion_mode_badge.setText(text)
        self.fusion_mode_badge.setStyleSheet(style)

    def _on_sim_loop_restarted(self):
        """Reset trạng thái cảnh báo và sự cố khi video mô phỏng lặp lại từ đầu."""
        self._telemetry_ema.clear()
        if hasattr(self, "incident_aggregator"):
            comp = self.incident_aggregator.finish_active_incident()
            if comp and hasattr(self, "async_logger"):
                self._finalize_and_queue_incident(comp)
        if hasattr(self, "alert_state_machine"):
            self.alert_state_machine.reset()
        self._last_alert_state = AlertSeverity.SAFE
        self._last_primary_target_id = None
        self.current_targets = []
        self.smoothed_targets = []
        self._raw_smoothed_targets = []
        self._raw_fusion_targets = []
        self._verified_radar_ids = {}
        self._last_cam_det_t = 0.0
        self.current_detections = []
        self.current_depth_map = None
        self.current_depth_ts = 0.0
        if hasattr(self, "detector_worker"):
            self.detector_worker.reset_tracker()
        if hasattr(self, "fusion_engine") and hasattr(self.fusion_engine, "_radar_assoc_history"):
            self.fusion_engine._radar_assoc_history.clear()
        if hasattr(self, "radar_canvas"):
            self.radar_canvas.set_primary_alert(AlertSeverity.SAFE, None)
            self.radar_canvas.update_targets([])
        if hasattr(self, "status_banner"):
            self.status_banner.setText("AN TOÀN")
            self.status_banner.setStyleSheet("background-color: #064E3B; color: #34D399; border: 1px solid #059669; border-radius: 4px; padding: 4px 16px; font-weight: 700; font-size: 13px;")
        if hasattr(self, "status_reason_label"):
            self.status_reason_label.setText("Không phát hiện nguy cơ va chạm trong vùng quét cảm biến")
        if self.flash_timer.isActive():
            self.flash_timer.stop()
            self._reset_camera_border()
        if hasattr(self, "sound_worker"):
            self.sound_worker.set_severity(AlertSeverity.SAFE)

    def _stop_system(self):
        self._live_watchdog.stop()
        self._live_stopped = True
        self._measurement_notice = ""
        self._near_sample_t = -1.
        self._near_until = 0.
        self._foreground = StaticForeground()
        self._camera_names = ()
        self._count_key = None
        self._last_radar_rx_t = 0.0
        self._calibrated_replay = False
        if hasattr(self, "radar_canvas"):
            self.radar_canvas.set_simulation_mode(self.check_sim.isChecked())
        self._refresh_fusion_mode_badge()
        if hasattr(self, "session_recorder") and self.session_recorder.is_recording:
            self.session_recorder.stop()
            self._refresh_sim_scenarios()
        if hasattr(self, "btn_record_session"):
            self.btn_record_session.setText("⏺ Ghi phiên đo")
            self.btn_record_session.setEnabled(False)
            self.btn_record_session.setStyleSheet(
                "QPushButton { background-color: #1E293B; color: #E2E8F0; border: 1px solid #475569; "
                "border-radius: 5px; padding: 5px 10px; font-size: 11px; font-weight: 600; } "
                "QPushButton:hover:enabled { background-color: #334155; } "
                "QPushButton:disabled { color: #64748B; border-color: #334155; }"
            )
        if hasattr(self, 'sim_player') and self.sim_player.isRunning():
            self.sim_player.stop()
            self._on_radar_status_changed("Chờ kết nối", False)
        if hasattr(self, 'camera_worker') and self.camera_worker.isRunning():
            self.camera_worker.stop()
        if hasattr(self, 'detector_worker') and self.detector_worker.isRunning():
            self.detector_worker.stop()
        if hasattr(self, 'depth_worker') and self.depth_worker.isRunning():
            self.depth_worker.stop()
        if hasattr(self, 'radar_worker') and self.radar_worker.isRunning():
            self.radar_worker.stop()
        self.current_depth_map = None

        if hasattr(self, "combo_sim_scenario"):
            self.combo_sim_scenario.setEnabled(True)
            self.btn_browse_sim.setEnabled(True)
            self.check_sim_jump.setEnabled(True)

        self.current_targets = []
        self.smoothed_targets = []
        self._raw_smoothed_targets = []
        self._raw_fusion_targets = []
        self._verified_radar_ids = {}
        self._last_cam_det_t = 0.0
        self.current_detections = []
        self.current_depth_map = None
        self.current_depth_ts = 0.0
        if hasattr(self, "detector_worker"):
            self.detector_worker.reset_tracker()
        if hasattr(self, "fusion_engine") and hasattr(self.fusion_engine, "_radar_assoc_history"):
            self.fusion_engine._radar_assoc_history.clear()
        self.current_detections = []
        self.current_fused_objects = []
        self.current_frame = None
        self._telemetry_ema.clear()
        self._last_telemetry_render_t = 0.0
        self._last_telemetry_sev = None
        self._last_telemetry_tid = None
        self._last_frame_render_t = 0.0
        self._prev_flow_gray = None
        self._detections_fresh = False
        if hasattr(self, "detector_worker"):
            self.detector_worker.reset_tracker()
        if hasattr(self, "radar_canvas"):
            self.radar_canvas.update_targets([])

        if hasattr(self, 'incident_aggregator'):
            comp = self.incident_aggregator.finish_active_incident()
            if comp and hasattr(self, 'async_logger'):
                self._finalize_and_queue_incident(comp)

        if hasattr(self, 'sound_worker'):
            self.sound_worker.set_severity(AlertSeverity.SAFE)

        if hasattr(self, 'flash_timer') and self.flash_timer.isActive():
            self.flash_timer.stop()
            self._reset_camera_border()

        self.btn_start.setEnabled(True)
        self.btn_stop.setEnabled(False)
        self.check_sim.setEnabled(True)

        if hasattr(self, 'btn_monitor_toggle'):
            self.btn_monitor_toggle.setText("Bắt đầu giám sát")
            self.btn_monitor_toggle.setStyleSheet("""
                QPushButton {
                    background-color: #10B981;
                    color: #FFFFFF;
                    font-size: 14px;
                    font-weight: 700;
                    border-radius: 6px;
                    padding: 8px 16px;
                    border: 1px solid #059669;
                }
                QPushButton:hover {
                    background-color: #059669;
                }
                QPushButton:pressed {
                    background-color: #047857;
                }
            """)
        if hasattr(self, 'lbl_system_status'):
            self.lbl_system_status.setText("Trạng thái: <font color='#94A3B8'><b>Đã dừng</b></font>")
        if hasattr(self, 'cam_conn_label'):
            self.cam_conn_label.setText("<font color='#64748B'>●</font> Camera: Đã dừng")
        if hasattr(self, 'status_reason_label'):
            self.status_reason_label.setText("Hệ thống đã dừng giám sát")
        if hasattr(self, 'status_banner'):
            self._last_banner_style_state = None
            self._last_reason_txt = None
            self._last_obs_count = None
            self._last_fusion_badge_key = None
            self.status_banner.setText("CHƯA GIÁM SÁT")
            self.status_banner.setStyleSheet("background-color: #334155; color: #94A3B8; border: 1px solid #475569; border-radius: 4px; padding: 5px 16px; font-weight: 800; font-size: 14px;")
            self.status_banner.setToolTip("Trạng thái: Hệ thống đang dừng - Chưa kích hoạt cảm biến")
        if hasattr(self, 'radar_canvas'):
            self.radar_canvas.set_monitoring(False)

        self._update_telemetry_default()
        self._set_camera_idle_placeholder()

    def _smooth_target_for_ui(self, target: RadarTarget) -> RadarTarget:
        """Làm mượt thông số hiển thị (khoảng cách, vận tốc, TTC) kết hợp vùng chết (deadband) chống nhảy số khi đứng yên."""
        tid = target.target_id
        raw_x = float(target.x_m)
        raw_y = float(target.y_m)
        raw_spd = float(target.speed_kmh)
        raw_c = float(getattr(target, "closing_speed_mps", -raw_spd / 3.6))

        st = self._telemetry_ema.get(tid)
        if st is None:
            st = {
                "x": raw_x,
                "y": raw_y,
                "speed": raw_spd,
                "closing": raw_c,
            }
            self._telemetry_ema[tid] = st
        else:
            pos_delta = math.hypot(raw_x - st["x"], raw_y - st["y"])
            is_stationary = (abs(raw_spd) < 1.2 and abs(raw_c) < 0.35)
            if is_stationary and pos_delta < 0.14:
                # Vùng chết (deadband) khi đứng yên: ghim vị trí cực mượt, kéo vận tốc về 0 để số không nhảy liên tục
                alpha_d = 0.04
                alpha_v = 0.12
                st["x"] = alpha_d * raw_x + (1.0 - alpha_d) * st["x"]
                st["y"] = alpha_d * raw_y + (1.0 - alpha_d) * st["y"]
                st["speed"] = (1.0 - alpha_v) * st["speed"]
                st["closing"] = (1.0 - alpha_v) * st["closing"]
                if abs(st["speed"]) < 1.1 and abs(st["closing"]) < 0.25:
                    st["speed"] = 0.0
                    st["closing"] = 0.0
            else:
                # Đang di chuyển thật hoặc dịch chuyển >= 14 cm; nếu nhảy bậc >= 40 cm (đổi mục tiêu tiền cảnh) thì bám nhanh hơn
                alpha_d = 0.65 if pos_delta >= 0.40 else 0.32
                alpha_v = 0.25
                st["x"] = alpha_d * raw_x + (1.0 - alpha_d) * st["x"]
                st["y"] = alpha_d * raw_y + (1.0 - alpha_d) * st["y"]
                st["speed"] = alpha_v * raw_spd + (1.0 - alpha_v) * st["speed"]
                st["closing"] = alpha_v * raw_c + (1.0 - alpha_v) * st["closing"]

        min_closing = float(config_manager.get("min_closing_speed_mps", 0.3))
        eff_dist = math.hypot(st["x"], st["y"])
        eff_ttc = (eff_dist / st["closing"]) if (st["closing"] > min_closing and eff_dist > 0.0) else None
        if eff_ttc is not None and eff_ttc > 20.0:
            eff_ttc = None

        return RadarTarget(
            target_id=tid,
            x_m=st["x"],
            y_m=st["y"],
            speed_kmh=st["speed"],
            valid=target.valid,
            resolution=target.resolution,
            closing_speed_mps=st["closing"],
            ttc_sec=eff_ttc,
            age_frames=target.age_frames,
            min_closing_speed_mps=min_closing,
        )

    def _filter_live_radar_targets_by_camera(self, targets, now_mono: float):
        """
        Cơ chế Camera-first Sensor Fusion ở chế độ giám sát trực tiếp:
        - Lấy Camera làm gốc xác định vật thể: CHỈ hiển thị trên bản đồ Radar 2D, giao diện chính và
          kích hoạt cảnh báo đối với các mục tiêu Radar đã ghép khớp trực tiếp với khung YOLO (`tid in verified`).
        - Nhiễu phản xạ nền (móc áo, tường) hoặc người ngoài khung hình không ghép được với Camera sẽ bị ẩn
          (vẫn giữ nguyên dữ liệu thô ở bảng gỡ lỗi Admin / ghi phiên CSV).
        - Khi mờ/tối, có thể dùng dự phòng với tập ứng viên do chế độ giám sát cho phép.
        """
        is_sim = bool(hasattr(self, "check_sim") and self.check_sim.isChecked())
        if is_sim or self._calibrated_replay or getattr(self, "current_frame", None) is None:
            return targets
        if getattr(self, "_cam_vis_state", ("NORMAL",))[0] in ("FOG_BLUR", "LOW_LIGHT"):
            return targets
        if getattr(self, "current_detections", None):
            self._last_cam_det_t = now_mono
        verified = getattr(self, "_verified_radar_ids", {})
        stale_v = [tid for tid, ts in verified.items() if (now_mono - ts) > 0.65]
        for tid in stale_v:
            del verified[tid]
        allow_radar_only = bool(getattr(self, "show_radar_only_obstacles", config_manager.get("show_radar_only_obstacles", False)))
        bg_fn = getattr(self, "_get_bg_points_count", None)
        has_bg_calib = bool(bg_fn() > 0) if allow_radar_only and callable(bg_fn) else False

        kept = []
        for t in targets:
            if not getattr(t, "valid", False):
                continue
            tid = int(t.target_id)
            if tid in verified:
                kept.append(t)
                continue
            if allow_radar_only:
                age = int(getattr(t, "age_frames", 0) or 0)
                closing = abs(float(getattr(t, "closing_speed_mps", 0.0) or 0.0))
                spd = abs(float(getattr(t, "speed_kmh", 0.0) or 0.0))
                dist = float(getattr(t, "distance_m", 99.0))
                lat_x = abs(float(getattr(t, "x_m", 99.0)))
                is_moving = (closing >= 0.30 or spd >= 1.2)
                is_close_front = (dist <= 2.2 and lat_x <= 1.2)
                if age >= 5 and (getattr(self, "keep_static_targets", True) or is_moving or has_bg_calib or is_close_front):
                    kept.append(t)
        return kept

    def _on_radar_targets_ready(self, targets, received_ts=None):
        if getattr(self, "_live_stopped", False):
            return
        now_mono = time.monotonic()
        stamp = now_mono if received_ts is None else float(received_ts)
        if stamp and stamp < getattr(self, "_live_started_t", 0.0):
            return
        self._last_radar_rx_t = stamp
        if not self._calibrated_replay:
            targets = [t for t in targets if not getattr(t, "missed_frames", 0)]
        if hasattr(self, "session_recorder") and self.session_recorder.is_recording:
            self.session_recorder.write_radar_targets(targets)

        if not self._calibrated_replay and not (hasattr(self, "check_sim") and self.check_sim.isChecked()):
            # Chế độ trực tiếp chỉ xuất kết quả sau khi ghép với khung camera.
            # Danh sách rỗng là mẫu hợp lệ, không dùng lại dữ liệu của nhịp trước.
            self._raw_fusion_targets = list(targets) if stamp > 0.0 else []
            if not stamp:
                self._check_live_timeout()
            return

        # Dọn cache EMA cho các ID đã rời khỏi vùng quan sát
        active_ids = {t.target_id for t in targets if t.valid}
        for stale_id in [k for k in self._telemetry_ema.keys() if k not in active_ids]:
            del self._telemetry_ema[stale_id]

        raw_fusion_targets = list(targets)
        smooth_targets = targets
        if not self._calibrated_replay:
            if self.current_frame is not None and self.current_detections:
                raw_fusion_targets = self.fusion_engine.deduplicate_radar_by_detections(
                    raw_fusion_targets, self.current_detections, self.current_frame.shape[:2]
                )
            smooth_targets = [self._smooth_target_for_ui(t) if t.valid else t for t in targets]
            if self.current_frame is not None and self.current_detections:
                smooth_targets = self.fusion_engine.deduplicate_radar_by_detections(
                    smooth_targets, self.current_detections, self.current_frame.shape[:2]
                )

        # Tách biệt: dùng dữ liệu Radar TRƯỚC bộ làm mượt UI cho FusionEngine quyết định ghép đối tượng,
        # còn bản đã làm mượt chỉ dùng để hiển thị êm trên bản đồ 2D và bảng số KPI.
        self._raw_fusion_targets = raw_fusion_targets
        self._raw_smoothed_targets = smooth_targets
        display_targets = self._filter_live_radar_targets_by_camera(smooth_targets, now_mono)
        self._publish_targets(display_targets)

    def _publish_targets(self, display_targets):
        """Cùng một danh sách cho cảnh báo, bản đồ và bảng thông số."""
        self.current_targets = display_targets
        self.smoothed_targets = display_targets
        self._evaluate_collision_risk()
        self.radar_canvas.update_targets(display_targets)

        # Tìm mục tiêu ưu tiên hiển thị (đang chọn hoặc gần nhất)
        display_target = None
        is_nearest = True
        if self.selected_target_id is not None:
            updated = next((t for t in display_targets if t.target_id == self.selected_target_id and t.valid), None)
            if updated:
                self.selected_target = updated
                display_target = updated
                is_nearest = False
            else:
                self.selected_target = None
                self.selected_target_id = None
                self.radar_canvas.set_selected_target_id(None)

        if display_target is None:
            valid_smooth = [t for t in display_targets if t.valid]
            if valid_smooth:
                display_target = min(valid_smooth, key=lambda t: t.distance_m)

        # Làm mới bảng số KPI ở nhịp ~5.5 Hz (180ms) trừ khi đổi mục tiêu / đổi mức cảnh báo tức thì
        now = time.monotonic()
        curr_sev = self.alert_state_machine.evaluate_target(display_target) if display_target else AlertSeverity.SAFE
        curr_tid = display_target.target_id if display_target else None
        curr_key = (curr_tid, self._resolve_target_display_name(curr_tid),
                    round(display_target.distance_m, 1)) if display_target else getattr(self, "_camera_names", ())
        must_refresh = (
            curr_sev != self._last_telemetry_sev
            or curr_key != getattr(self, "_telemetry_key", None)
            or (now - self._last_telemetry_render_t) >= 0.18
        )
        if must_refresh:
            self._last_telemetry_render_t = now
            self._last_telemetry_sev = curr_sev
            self._last_telemetry_tid = curr_tid
            self._telemetry_key = curr_key
            if display_target is not None:
                self._update_telemetry_label(display_target, is_nearest=is_nearest, smooth_list=display_targets)
            else:
                self._update_telemetry_default()

        if self.current_frame is None and hasattr(self, 'obstacle_count_label'):
            valid_cnt = len([t for t in display_targets if t.valid])
            self.obstacle_count_label.setText(f"Đối tượng trong vùng quét: {valid_cnt}")

    def _on_radar_target_clicked(self, target):
        if target:
            self.selected_target = target
            self.selected_target_id = target.target_id
            self.radar_canvas.set_selected_target_id(self.selected_target_id)
            self._update_telemetry_label(target, is_nearest=False)
            det_name = "Chưa nhận dạng (Camera)"
            for obj in getattr(self, "current_fused_objects", []):
                if obj.id == target.target_id and obj.detection:
                    det_name = obj.detection.class_name
                    break
            self._open_target_detail_popup(target, det_name)
        else:
            self.selected_target = None
            self.selected_target_id = None
            self.radar_canvas.set_selected_target_id(None)
            self._update_telemetry_default()

    def _update_telemetry_default(self):
        """Mặc định luôn hiển thị thông số đối tượng GẦN NHẤT"""
        valid_targets = [t for t in self.current_targets if t.valid] if hasattr(self, 'current_targets') else []
        if valid_targets:
            nearest = min(valid_targets, key=lambda t: t.distance_m)
            self._update_telemetry_label(nearest, is_nearest=True)
        else:
            names = getattr(self, "_camera_names", ())
            state = "Camera đã nhận diện" if names else "Chưa có mục tiêu"
            detail = (", ".join(dict.fromkeys(names)) + " · Chưa đo được khoảng cách"
                      if names else "Chưa phát hiện đối tượng")
            self.lbl_telemetry.setText(
                "<div style='font-family: \"Segoe UI\"; padding: 2px;'>"
                "<div style='margin-bottom: 8px;'>"
                "<span style='color: #CBD5E1; font-size: 12px; font-weight: 600;'>Trạng thái:</span> &nbsp;"
                "<span style='background-color: #1E293B; color: #94A3B8; border: 1px solid #475569; border-radius: 4px; padding: 2px 8px; font-size: 11px; font-weight: 600;'>" + state + "</span>"
                "</div>"
                "<table width='100%' style='border-collapse: collapse; margin-top: 4px;'>"
                "<tr>"
                "<td width='32%' style='padding-right: 4px; vertical-align: top;'>"
                "<div style='color: #CBD5E1; font-size: 11px; font-weight: 600;'>Khoảng cách</div>"
                "<div style='font-size: 28px; font-weight: 800; color: #64748B; line-height: 1.2; margin-top: 2px;'>--<span style='font-size: 12px; font-weight: 400; color: #64748B;'> m</span></div>"
                "</td>"
                "<td width='34%' style='padding-right: 4px; vertical-align: top;'>"
                "<div style='color: #CBD5E1; font-size: 11px; font-weight: 600;'>Tốc độ</div>"
                "<div style='font-size: 24px; font-weight: 700; color: #64748B; line-height: 1.2; margin-top: 4px; white-space: nowrap;'>--<span style='font-size: 12px; font-weight: 400; color: #64748B;'> km/h</span></div>"
                "</td>"
                "<td width='34%' style='vertical-align: top;'>"
                "<div style='color: #CBD5E1; font-size: 11px; font-weight: 600;'>Thời gian va chạm</div>"
                "<div style='font-size: 24px; font-weight: 700; color: #64748B; line-height: 1.2; margin-top: 4px; white-space: nowrap;'>--<span style='font-size: 12px; font-weight: 400; color: #64748B;'> s</span></div>"
                "</td>"
                "</tr>"
                "</table>"
                "<div style='margin-top: 8px; color: #94A3B8; font-size: 11px; font-weight: 500;'>"
                + detail +
                "</div>"
                "</div>"
            )

    def _resolve_target_display_name(self, target_id: int) -> str:
        """Lấy tên đối tượng thực tế đã hợp nhất (vd: Cặp / Balo, Người, Ô tô) hoặc Vật cản (Radar)."""
        for obj in getattr(self, "current_fused_objects", []):
            if obj.id == target_id and obj.is_associated and obj.detection is not None:
                return str(obj.detection.class_name)
        return "Vật cản (Radar)"

    def _update_telemetry_label(self, t, is_nearest=False, smooth_list=None):
        """Hiển thị thông số dạng thẻ KPI công nghiệp chuẩn Người vận hành (ghi rõ tên vật thể đã đo)"""
        target_sev = self.alert_state_machine.evaluate_target(t)
        if target_sev == AlertSeverity.DANGER:
            threat_color = "#E74C3C"
            threat_text = "Báo động"
        elif target_sev == AlertSeverity.WARN:
            threat_color = "#F39C12"
            threat_text = "Cảnh báo"
        else:
            threat_color = "#2ECC71"
            threat_text = "An toàn"

        dist_val = f"{t.distance_m:.2f}"
        closing_v = getattr(t, 'closing_speed_mps', 0.0)
        from config import format_operator_speed
        speed_status = format_operator_speed(t.speed_kmh, closing_v)

        if t.ttc_sec is not None and t.ttc_sec > 0.0:
            ttc_val = f"{t.ttc_sec:.1f}"
            ttc_unit = "s"
            ttc_font_size = "24px"
            ttc_margin = "2px"
            ttc_color = threat_color
        else:
            ttc_val = "Không lại gần"
            ttc_unit = ""
            ttc_font_size = "13px"
            ttc_margin = "8px"
            ttc_color = "#94A3B8"

        obj_name = self._resolve_target_display_name(t.target_id)
        target_title = f"{obj_name} · #{t.target_id} (Gần nhất)" if is_nearest else f"{obj_name} · #{t.target_id}"

        # Danh sách nhỏ cho mọi đối tượng hợp lệ
        source_targets = smooth_list if smooth_list is not None else getattr(self, "current_targets", [])
        valid_targets = [tgt for tgt in source_targets if getattr(tgt, "valid", True)]
        sub_list_html = ""
        if valid_targets:
            sub_list_html = "<div style='margin-top: 8px; padding-top: 6px; border-top: 1px solid #2A313A; font-size: 11px;'>"
            for vt in valid_targets[:3]:
                vt_sev = self.alert_state_machine.evaluate_target(vt)
                if vt_sev == AlertSeverity.DANGER:
                    vt_c = "#E74C3C"
                    vt_short_sev = "Báo động"
                elif vt_sev == AlertSeverity.WARN:
                    vt_c = "#F39C12"
                    vt_short_sev = "Cảnh báo"
                else:
                    vt_c = "#2ECC71"
                    vt_short_sev = "An toàn"
                vt_spd = format_operator_speed(vt.speed_kmh, getattr(vt, "closing_speed_mps", None))
                vt_name = self._resolve_target_display_name(vt.target_id)
                sub_list_html += (
                    f"<div style='margin-bottom: 3px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis;'>"
                    f"<b style='color: #F1F5F9;'>{vt_name} (#{vt.target_id}):</b> {vt.distance_m:.2f}m &nbsp;|&nbsp; {vt_spd} &nbsp;|&nbsp; "
                    f"<span style='color: {vt_c}; font-weight: 600;'>{vt_short_sev}</span>"
                    f"</div>"
                )
            sub_list_html += "</div>"

        self.lbl_telemetry.setText(
            f"<div style='font-family: \"Segoe UI\"; padding: 2px;'>"
            f"<div style='margin-bottom: 8px;'>"
            f"<span style='color: #CBD5E1; font-size: 12px; font-weight: 600;'>{target_title}</span> &nbsp;"
            f"<span style='background-color: #161A1F; color: {threat_color}; border: 1px solid {threat_color}; border-radius: 4px; padding: 2px 8px; font-size: 11px; font-weight: 600;'>{threat_text}</span>"
            f"</div>"
            f"<table width='100%' style='border-collapse: collapse; margin-top: 4px;'>"
            f"<tr>"
            f"<td width='32%' style='padding-right: 4px; vertical-align: top;'>"
            f"<div style='color: #CBD5E1; font-size: 11px; font-weight: 600;'>Khoảng cách</div>"
            f"<div style='font-size: 28px; font-weight: 800; color: {threat_color}; line-height: 1.2; margin-top: 2px;'>{dist_val}<span style='font-size: 12px; font-weight: 500; color: #94A3B8;'> m</span></div>"
            f"</td>"
            f"<td width='34%' style='padding-right: 4px; vertical-align: top;'>"
            f"<div style='color: #CBD5E1; font-size: 11px; font-weight: 600;'>Tốc độ</div>"
            f"<div style='font-size: 20px; font-weight: 700; color: #FFFFFF; line-height: 1.2; margin-top: 4px; white-space: nowrap;'>{speed_status}</div>"
            f"</td>"
            f"<td width='34%' style='vertical-align: top;'>"
            f"<div style='color: #CBD5E1; font-size: 11px; font-weight: 600;'>Thời gian va chạm</div>"
            f"<div style='font-size: {ttc_font_size}; font-weight: 700; color: {ttc_color}; line-height: 1.2; margin-top: {ttc_margin}; white-space: nowrap;'>{ttc_val}<span style='font-size: 12px; font-weight: 400; color: #94A3B8;'> {ttc_unit}</span></div>"
            f"</td>"
            f"</tr>"
            f"</table>"
            f"{sub_list_html}"
            f"</div>"
        )

    def _toggle_sound_mute(self):
        """Bật / tắt âm thanh cảnh báo độc lập không ảnh hưởng hình ảnh (Mục 2.2)"""
        if hasattr(self, "sound_worker"):
            muted = self.sound_worker.toggle_muted()
            chip_style = (
                "background-color: #161A1F; border: 1px solid #2A313A; border-radius: 4px; "
                "padding: 3px 8px; font-size: 11px; font-weight: 600; color: #E2E8F0;"
            )
            if muted:
                self.btn_mute.setText("● Âm thanh: Tắt")
                self.btn_mute.setStyleSheet(
                    "background-color: #161A1F; border: 1px solid #2A313A; border-radius: 4px; "
                    "padding: 3px 8px; font-size: 11px; font-weight: 600; color: #64748B;"
                )
            else:
                self.btn_mute.setText("● Âm thanh: Bật")
                self.btn_mute.setStyleSheet(
                    "background-color: #161A1F; border: 1px solid #2A313A; border-radius: 4px; "
                    "padding: 3px 8px; font-size: 11px; font-weight: 600; color: #2ECC71;"
                )

    def _test_siren_sound(self):
        """Thử còi báo động khẩn cấp trong 1.2 giây để người vận hành kiểm tra loa"""
        if hasattr(self, 'sound_worker'):
            orig_sev = getattr(self.sound_worker, '_current_severity', AlertSeverity.SAFE)
            orig_mute = getattr(self.sound_worker, '_is_muted', False)
            self.sound_worker._is_muted = False
            self.sound_worker.set_severity(AlertSeverity.DANGER)
            
            def _restore_sound():
                if hasattr(self, 'sound_worker'):
                    self.sound_worker.set_severity(orig_sev)
                    self.sound_worker._is_muted = orig_mute
            
            QTimer.singleShot(1200, _restore_sound)

    def _toggle_danger_flash(self):
        """Viền cảnh báo dịu quanh khung camera khi có cảnh báo (không nhấp nháy lòe loẹt)"""
        if hasattr(self, "cam_group"):
            raw = getattr(self, "current_flash_color", "#E74C3C")
            border_c = "#991B1B" if raw.upper() == "#E74C3C" else "#92400E"
            self.cam_group.setStyleSheet(
                f"QGroupBox {{ border: 1px solid {border_c}; border-radius: 4px; margin-top: 6px; padding-top: 10px; }} "
                f"QGroupBox::title {{ color: {raw}; subcontrol-origin: margin; left: 8px; }}"
            )

    def _reset_camera_border(self):
        if hasattr(self, "cam_group"):
            self.cam_group.setStyleSheet("")

    def _direction_label_for_target(self, target) -> str:
        """Xác định hướng nguy hiểm trực quan (bên TRÁI / phía TRƯỚC / bên PHẢI) theo tọa độ Radar đã đồng bộ Camera."""
        if target is None:
            return "phía TRƯỚC"
        inv_x = bool(getattr(self.fusion_engine, "invert_radar_x", True)) if hasattr(self, "fusion_engine") else True
        raw_x = float(getattr(target, "x_m", getattr(target, "x", 0.0)))
        raw_y = max(0.05, float(getattr(target, "y_m", getattr(target, "y", 1.0))))
        eff_x = -raw_x if (inv_x and not self._calibrated_replay) else raw_x
        ang_deg = math.degrees(math.atan2(eff_x, raw_y))
        if ang_deg <= -12.0:
            return "bên TRÁI"
        if ang_deg >= 12.0:
            return "bên PHẢI"
        return "phía TRƯỚC"

    def _on_depth_map_ready(self, depth_map: np.ndarray, latency_ms: float, frame_ts: float = 0.0):
        """Nhận bản đồ độ sâu tương đối mới nhất kèm mốc thời gian khung hình từ DepthWorker."""
        if getattr(self, "_live_stopped", False) or (frame_ts and frame_ts < getattr(self, "_live_started_t", 0.0)):
            return
        self.current_depth_map = depth_map
        self.current_depth_ts = float(frame_ts) if frame_ts and frame_ts > 0.0 else time.monotonic()
        if latency_ms > 0.0:
            prev = float(getattr(self, "_depth_latency_ema", 0.0))
            self._depth_latency_ema = latency_ms if prev <= 0.0 else (0.25 * latency_ms + 0.75 * prev)

    def _evaluate_collision_risk(self):
        """Đánh giá trạng thái an toàn qua AlertStateMachine, cảnh báo chỉ hướng và gom sự cố IncidentAggregator"""
        mono_now = time.monotonic()
        alert_state, primary_target, latency_ms = self.alert_state_machine.evaluate(
            self.current_targets, timestamp=mono_now
        )
        self._last_alert_state = alert_state
        self._last_primary_target_id = primary_target.target_id if primary_target else None
        if hasattr(self, "radar_canvas"):
            self.radar_canvas.set_primary_alert(alert_state, self._last_primary_target_id)

        primary_name = self._resolve_target_display_name(primary_target.target_id) if primary_target is not None else "Vật cản"
        dir_txt = self._direction_label_for_target(primary_target)

        if alert_state == AlertSeverity.DANGER:
            if getattr(self, "_last_banner_style_state", None) != AlertSeverity.DANGER:
                self._last_banner_style_state = AlertSeverity.DANGER
                self.status_banner.setText("BÁO ĐỘNG")
                self.status_banner.setToolTip("Mức độ: Nguy cơ va chạm cao - Báo động khẩn cấp")
                self.status_banner.setStyleSheet("background-color: #7F1D1D; color: #FCA5A5; border: 1px solid #DC2626; border-radius: 4px; padding: 4px 16px; font-weight: 700; font-size: 13px;")
            if hasattr(self, 'status_reason_label'):
                if primary_target:
                    ttc_part = f", TTC = {primary_target.ttc_sec:.1f} s" if (primary_target.ttc_sec is not None and primary_target.ttc_sec > 0) else ""
                    if primary_target.distance_m < self.danger_dist:
                        reason_txt = (
                            f"{primary_name} {dir_txt} cách {primary_target.distance_m:.2f} m, nhỏ hơn ngưỡng nguy cơ {self.danger_dist:.1f} m{ttc_part}"
                        )
                    else:
                        reason_txt = (
                            f"{primary_name} {dir_txt} cách {primary_target.distance_m:.2f} m đang tiến lại gần{ttc_part}"
                        )
                else:
                    reason_txt = f"Có đối tượng {dir_txt} trong cự ly nguy cơ (< {self.danger_dist:.1f} m)"
                if getattr(self, "_last_reason_txt", None) != reason_txt:
                    self._last_reason_txt = reason_txt
                    self.status_reason_label.setText(reason_txt)
            self.current_flash_color = "#E74C3C"
            if not self.flash_timer.isActive():
                self.flash_timer.start(300)
        elif alert_state == AlertSeverity.WARN:
            if getattr(self, "_last_banner_style_state", None) != AlertSeverity.WARN:
                self._last_banner_style_state = AlertSeverity.WARN
                self.status_banner.setText("CẢNH BÁO")
                self.status_banner.setToolTip("Mức độ: Có đối tượng trong vùng cảnh báo")
                self.status_banner.setStyleSheet("background-color: #78350F; color: #FCD34D; border: 1px solid #D97706; border-radius: 4px; padding: 4px 16px; font-weight: 700; font-size: 13px;")
            if hasattr(self, 'status_reason_label'):
                if primary_target:
                    if primary_target.distance_m < self.warn_dist:
                        reason_txt = (
                            f"{primary_name} {dir_txt} cách {primary_target.distance_m:.2f} m, nhỏ hơn ngưỡng an toàn {self.warn_dist:.1f} m"
                        )
                    else:
                        ttc_part = f" (TTC = {primary_target.ttc_sec:.1f} s)" if (primary_target.ttc_sec is not None and primary_target.ttc_sec > 0) else ""
                        reason_txt = (
                            f"{primary_name} {dir_txt} cách {primary_target.distance_m:.2f} m đang tiến lại gần{ttc_part}"
                        )
                else:
                    reason_txt = f"Có đối tượng {dir_txt} trong vùng cảnh báo (< {self.warn_dist:.1f} m)"
                if getattr(self, "_last_reason_txt", None) != reason_txt:
                    self._last_reason_txt = reason_txt
                    self.status_reason_label.setText(reason_txt)
            self.current_flash_color = "#F39C12"
            if not self.flash_timer.isActive():
                self.flash_timer.start(500)
        elif getattr(self, "_measurement_notice", ""):
            # Hết thời gian giữ cảnh báo: thiếu số đo không đồng nghĩa an toàn.
            self._last_banner_style_state = "UNMEASURED"
            self.status_banner.setText("CHƯA XÁC NHẬN")
            self.status_banner.setToolTip(self._measurement_notice)
            self.status_banner.setStyleSheet("background-color: #334155; color: #F8FAFC; padding: 5px;")
            self._last_reason_txt = self._measurement_notice
            if hasattr(self, "status_reason_label"):
                self.status_reason_label.setText(self._measurement_notice)
            if self.flash_timer.isActive():
                self.flash_timer.stop()
                self._reset_camera_border()
        else:
            if getattr(self, "_last_banner_style_state", None) != AlertSeverity.SAFE:
                self._last_banner_style_state = AlertSeverity.SAFE
                self.status_banner.setText("AN TOÀN")
                self.status_banner.setToolTip("Mức độ: An toàn - Không có nguy cơ")
                self.status_banner.setStyleSheet("background-color: #064E3B; color: #34D399; border: 1px solid #059669; border-radius: 4px; padding: 4px 16px; font-weight: 700; font-size: 13px;")
            if hasattr(self, 'status_reason_label'):
                reason_txt = "Không phát hiện nguy cơ va chạm trong vùng quét cảm biến"
                if getattr(self, "_last_reason_txt", None) != reason_txt:
                    self._last_reason_txt = reason_txt
                    self.status_reason_label.setText(reason_txt)
            if self.flash_timer.isActive():
                self.flash_timer.stop()
                self._reset_camera_border()

        # Phát âm thanh (WAV + tùy chọn giọng nói chỉ hướng) trên luồng riêng
        if hasattr(self, "sound_worker"):
            self.sound_worker.set_severity(alert_state)
            if alert_state == AlertSeverity.DANGER and primary_target is not None:
                self.sound_worker.announce_directional_alert(
                    f"Cảnh báo, có vật cản {dir_txt}, cách {primary_target.distance_m:.1f} mét"
                )

        # Cập nhật gom sự cố (gắn chính xác loại đối tượng đã ghép cặp hoặc 'Vật cản (Radar)' nếu là vật thể lạ)
        detected_obj_type = "Vật cản (Radar)"
        if primary_target is not None and getattr(primary_target, "detection", None) is not None:
            detected_obj_type = primary_target.detection.class_name
        elif hasattr(self, "current_fused_objects") and self.current_fused_objects and primary_target is not None:
            for fo in self.current_fused_objects:
                if fo.id == primary_target.target_id and fo.is_associated and fo.detection is not None:
                    detected_obj_type = fo.detection.class_name
                    break

        inc_note = "mục tiêu vào vùng mù" if getattr(self.alert_state_machine, "blind_zone_active", False) else ""
        should_snapshot, completed_incident = self.incident_aggregator.update(
            current_state=alert_state,
            targets=self.current_targets,
            timestamp=mono_now,
            object_type=detected_obj_type,
            notes=inc_note
        )

        # Lưu lại khung hình & thông số tại thời điểm nguy hiểm nhất (ưu tiên khung có mặt đối tượng trong Camera)
        cur_inc = getattr(self.incident_aggregator, "current_incident", None)
        if cur_inc is not None and self.current_frame is not None and primary_target is not None:
            cur_dist = float(primary_target.distance_m)
            has_det_now = bool(
                getattr(primary_target, "detection", None) is not None
                or getattr(self, "current_detections", None)
                or any(fo.is_associated and fo.detection is not None for fo in getattr(self, "current_fused_objects", []))
            )
            is_new_inc = getattr(self, "_peak_inc_id", None) != cur_inc.id
            prev_has_det = bool(getattr(self, "_peak_inc_has_det", False))
            should_update_peak = (
                is_new_inc
                or (not prev_has_det and has_det_now)
                or (cur_dist < getattr(self, "_peak_inc_dist", 999.0) and (has_det_now or not prev_has_det))
            )
            if should_update_peak:
                peak_time = time.strftime("%Y-%m-%d %H:%M:%S")
                self._peak_inc_id = cur_inc.id
                self._peak_inc_dist = cur_dist
                self._peak_inc_time = peak_time
                self._peak_inc_frame = self.current_frame.copy()
                self._peak_inc_has_det = has_det_now
                self._peak_inc_info = {
                    "object_type": detected_obj_type,
                    "distance_m": cur_dist,
                    "speed_kmh": float(primary_target.speed_kmh),
                    "closing_speed_mps": float(getattr(primary_target, "closing_speed_mps", 0.0) or 0.0),
                    "ttc_sec": primary_target.ttc_sec,
                    "timestamp_str": peak_time,
                    "severity": alert_state,
                }

        # Quét thực tế: đối với 1 vật thể duy nhất, chụp & lưu 1 lần khi vật thể dừng lại sau khi va chạm
        is_live = not (hasattr(self, "check_sim") and self.check_sim.isChecked())
        if is_live and cur_inc is not None and getattr(self, "current_frame", None) is not None and hasattr(self, "async_logger"):
            self._maybe_save_live_incident_now(
                cur_inc=cur_inc,
                alert_state=alert_state,
                primary_target=primary_target,
                detected_obj_type=detected_obj_type,
                notes=inc_note,
                mono_now=mono_now,
            )

        # Khi sự cố kết thúc: chụp 1 ảnh tại thời điểm cực trị và đồng bộ 100% số liệu giữa ảnh với bảng Nhật ký
        if completed_incident is not None:
            self._finalize_and_queue_incident(completed_incident)

    def _reset_live_incident_state(self):
        self._live_saved_inc_ids = set()
        self._live_active_inc_id = None
        self._live_stop_since_t = None
        if not hasattr(self, "_live_snap_seq"):
            self._live_snap_seq = 0

    def _maybe_save_live_incident_now(self, cur_inc, alert_state, primary_target, detected_obj_type, notes, mono_now):
        """Chỉ lưu khi có Nguy cơ va chạm; với 1 vật thể duy nhất thì chụp 1 lần khi vật thể dừng lại sau va chạm."""
        if not hasattr(self, "_live_saved_inc_ids"):
            self._reset_live_incident_state()

        if self._live_active_inc_id != cur_inc.id:
            self._live_active_inc_id = cur_inc.id
            self._live_stop_since_t = None

        if cur_inc.max_severity != AlertSeverity.DANGER or cur_inc.id in self._live_saved_inc_ids:
            self._live_stop_since_t = None
            return

        valid_targets = [t for t in getattr(self, "current_targets", []) if getattr(t, "valid", True)]
        if len(valid_targets) != 1:
            self._live_stop_since_t = None
            return

        tgt = valid_targets[0]
        min_closing = float(getattr(getattr(self, "alert_state_machine", None), "min_closing_speed_mps", 0.3))
        closing_v_now = float(getattr(tgt, "closing_speed_mps", 0.0) or 0.0)
        spd_now = float(getattr(tgt, "speed_kmh", 0.0) or 0.0)
        is_stopped = (abs(closing_v_now) <= min_closing and abs(spd_now) < 1.0)
        if not is_stopped:
            self._live_stop_since_t = None
            return

        if self._live_stop_since_t is None:
            self._live_stop_since_t = mono_now
            return
        if (mono_now - self._live_stop_since_t) < 0.4:
            return

        now_str = time.strftime("%Y-%m-%d %H:%M:%S")
        self._live_snap_seq = getattr(self, "_live_snap_seq", 0) + 1
        snap_id = self._live_snap_seq
        info = {"timestamp_str": now_str, "severity": AlertSeverity.DANGER}
        snap_frame = (
            self._peak_inc_frame
            if (
                getattr(self, "_peak_inc_id", None) == cur_inc.id
                and getattr(self, "_peak_inc_frame", None) is not None
                and (getattr(self, "_peak_inc_has_det", False) or not getattr(self, "current_detections", None))
            )
            else self.current_frame
        )
        if snap_frame is getattr(self, "_peak_inc_frame", None) and getattr(self, "_peak_inc_info", None):
            info.update(self._peak_inc_info)
        else:
            info.update(distance_m=tgt.distance_m, speed_kmh=spd_now,
                        closing_speed_mps=closing_v_now, ttc_sec=tgt.ttc_sec)
        dist_m, spd_raw = info["distance_m"], info["speed_kmh"]
        closing_v, ttc_val = info["closing_speed_mps"], info["ttc_sec"]
        img_path = self.async_logger.queue_snapshot_capture(snap_frame, snap_id, info)
        final_obj_type = info.get("object_type", detected_obj_type)
        d = {
            "id": cur_inc.id,
            "start_time": cur_inc.start_time or now_str,
            "end_time": now_str,
            "max_severity": AlertSeverity.DANGER,
            "object_type": final_obj_type,
            "min_distance_m": round(dist_m, 2),
            "min_ttc_sec": round(ttc_val, 2) if ttc_val is not None else None,
            "max_speed_kmh": round(max(abs(spd_raw), float(cur_inc.max_speed_kmh)), 1),
            "closing_speed_mps": round(closing_v, 2),
            "speed_kmh_raw": round(spd_raw, 1),
            "image_path": img_path,
            "notes": notes or cur_inc.notes,
            "created_at": now_str,
        }
        if hasattr(self, "user_session") and self.user_session:
            d["user_id"] = self.user_session.get("id")
            d["username"] = self.user_session.get("username")
        self.async_logger.queue_save_incident(d)

        self._live_saved_inc_ids.add(cur_inc.id)
        self._live_stop_since_t = None

    def _reset_peak_incident_snapshot(self):
        self._peak_inc_id = None
        self._peak_inc_dist = 999.0
        self._peak_inc_time = None
        self._peak_inc_frame = None
        self._peak_inc_info = None
        self._peak_inc_has_det = False

    def _finalize_and_queue_incident(self, completed_incident):
        """Chỉ lưu nhật ký và chụp ảnh khi sự cố đạt mức Nguy cơ va chạm (DANGER)."""
        if completed_incident.id in getattr(self, "_live_saved_inc_ids", set()):
            self._live_saved_inc_ids.discard(completed_incident.id)
            self._reset_peak_incident_snapshot()
            return
        if completed_incident.max_severity != AlertSeverity.DANGER:
            self._reset_peak_incident_snapshot()
            return

        if (
            getattr(self, "_peak_inc_id", None) == completed_incident.id
            and getattr(self, "_peak_inc_frame", None) is not None
            and getattr(self, "_peak_inc_info", None) is not None
        ):
            info = dict(self._peak_inc_info)
            info["severity"] = completed_incident.max_severity
            completed_incident.start_time = self._peak_inc_time or completed_incident.start_time
            completed_incident.object_type = info.get("object_type", completed_incident.object_type)
            completed_incident.min_distance_m = float(info["distance_m"])
            completed_incident.speed_kmh_raw = float(info["speed_kmh"])
            completed_incident.max_speed_kmh = abs(float(info["speed_kmh"]))
            completed_incident.closing_speed_mps = float(info["closing_speed_mps"])
            completed_incident.min_ttc_sec = info["ttc_sec"]
            img_path = self.async_logger.queue_snapshot_capture(
                self._peak_inc_frame,
                completed_incident.id,
                info,
            )
            completed_incident.image_path = img_path

        self._reset_peak_incident_snapshot()
        d = completed_incident.to_dict()
        if hasattr(self, 'user_session') and self.user_session:
            d['user_id'] = self.user_session.get('id')
            d['username'] = self.user_session.get('username')
        self.async_logger.queue_save_incident(d)

    def _propagate_detections_lk(self, prev_gray: np.ndarray, curr_gray: np.ndarray, detections: list, frame_shape) -> list:
        """Nội suy dịch chuyển hộp Bounding Box giữa các khung hình YOLO bằng Sparse Lucas-Kanade Optical Flow (~0.4ms)."""
        if not detections or prev_gray is None or curr_gray is None:
            return detections
        orig_h, orig_w = float(frame_shape[0]), float(frame_shape[1])
        fh, fw = float(curr_gray.shape[0]), float(curr_gray.shape[1])
        sx = fw / max(1.0, orig_w)
        sy = fh / max(1.0, orig_h)

        pts = []
        box_slices = []
        for det in detections:
            x1, y1, x2, y2 = det.x1 * sx, det.y1 * sy, det.x2 * sx, det.y2 * sy
            cx, cy = (x1 + x2) * 0.5, (y1 + y2) * 0.5
            dx_q, dy_q = (x2 - x1) * 0.25, (y2 - y1) * 0.25
            cand = [
                (cx, cy),
                (cx - dx_q, cy - dy_q),
                (cx + dx_q, cy - dy_q),
                (cx - dx_q, cy + dy_q),
                (cx + dx_q, cy + dy_q),
            ]
            start = len(pts)
            for px, py in cand:
                if 1.0 <= px < fw - 1.0 and 1.0 <= py < fh - 1.0:
                    pts.append([[px, py]])
            box_slices.append((start, len(pts)))

        if not pts:
            return detections

        p0 = np.array(pts, dtype=np.float32)
        try:
            p1, st, _ = cv2.calcOpticalFlowPyrLK(
                prev_gray, curr_gray, p0, None,
                winSize=(15, 15), maxLevel=2,
                criteria=(cv2.TERM_CRITERIA_EPS | cv2.TERM_CRITERIA_COUNT, 10, 0.03),
            )
        except Exception:
            return detections

        if p1 is None or st is None:
            return detections

        shifted = []
        inv_sx = 1.0 / max(1e-6, sx)
        inv_sy = 1.0 / max(1e-6, sy)
        for det, (s_idx, e_idx) in zip(detections, box_slices):
            dxs = []
            dys = []
            for k in range(s_idx, e_idx):
                if st[k, 0] == 1:
                    dxs.append(float(p1[k, 0, 0] - p0[k, 0, 0]) * inv_sx)
                    dys.append(float(p1[k, 0, 1] - p0[k, 0, 1]) * inv_sy)
            if dxs:
                dx = max(-24.0, min(24.0, float(np.median(dxs))))
                dy = max(-18.0, min(18.0, float(np.median(dys))))
            else:
                dx, dy = 0.0, 0.0

            nx1 = max(0.0, min(orig_w - 4.0, det.x1 + dx))
            ny1 = max(0.0, min(orig_h - 4.0, det.y1 + dy))
            nx2 = max(nx1 + 4.0, min(orig_w, det.x2 + dx))
            ny2 = max(ny1 + 4.0, min(orig_h, det.y2 + dy))
            shifted.append(Detection(
                x1=nx1, y1=ny1, x2=nx2, y2=ny2,
                confidence=det.confidence,
                class_id=det.class_id,
                class_name=det.class_name,
                track_id=getattr(det, "track_id", -1),
                missed_frames=getattr(det, "missed_frames", 0),
            ))
        return shifted

    def _on_camera_frame_captured(self, frame):
        """Thu nhận khung hình từ CameraWorker / SimulationPlayer (30 FPS + Optical Flow giữa các nhịp YOLO)"""
        if getattr(self, "_live_stopped", False):
            return
        if hasattr(self, "session_recorder") and self.session_recorder.is_recording:
            self.session_recorder.write_frame(frame)
        if (
            getattr(self, "check_sim", None) is not None
            and self.check_sim.isChecked()
            and getattr(self, "check_sim_fog", None) is not None
            and self.check_sim_fog.isChecked()
        ):
            frame = apply_fog_simulation(frame)
        self.current_frame = frame
        frame_ts = time.monotonic()
        self._last_camera_t = frame_ts
        if hasattr(self, 'depth_worker') and self.depth_worker.isRunning() and getattr(self, 'depth_enabled', True):
            self.depth_worker.push_frame(frame, frame_ts)
        if hasattr(self, 'detector_worker') and self.detector_worker.isRunning():
            self.detector_worker.push_frame(frame, frame_ts)
            # Chỉ nội suy Optical Flow khi chạy CPU chậm (> 95ms chưa có kết quả YOLO mới),
            # và KHÔNG ghi đè tích lũy vào self.current_detections để tránh trôi/rung khung khi đứng yên trên GPU.
            now_m = time.monotonic()
            det_is_recent = (
                self._detections_fresh
                or getattr(self.detector_worker, "is_gpu_active", False)
                or ((now_m - float(getattr(self, "_last_det_ready_t", 0.0))) < 0.095)
            )
            render_dets = self.current_detections
            if self.current_detections and not det_is_recent:
                try:
                    small = cv2.resize(frame, (320, 180), interpolation=cv2.INTER_NEAREST)
                    curr_gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
                except Exception:
                    curr_gray = None
                if curr_gray is not None and self._prev_flow_gray is not None:
                    render_dets = self._propagate_detections_lk(
                        self._prev_flow_gray, curr_gray, self.current_detections, frame.shape[:2]
                    )
                self._prev_flow_gray = curr_gray
            else:
                self._prev_flow_gray = None

            self._detections_fresh = False
            self._render_fused_frame(frame, render_dets)
        elif not self._calibrated_replay and not (hasattr(self, "check_sim") and self.check_sim.isChecked()):
            self._last_det_frame_ts = self._last_det_ready_t = 0.0
            self.current_detections = []
            self._render_fused_frame(frame, [])
        else:
            self._display_raw_frame(frame)

    def _on_calibrated_replay_frame(self, frame, targets):
        if not self._calibrated_replay:
            return
        fog_on = bool(hasattr(self, "check_sim_fog") and self.check_sim_fog.isChecked())
        if fog_on:
            frame = apply_fog_simulation(frame)
        elif hasattr(self, "detector_worker") and self.detector_worker.isRunning():
            self.detector_worker.push_frame(frame)
        self.current_frame = frame
        self._count_rendered_frame(time.time())
        # Đánh giá máy trạng thái & hysteresis trước khi tô màu khung bao để đồng bộ 100% với banner
        self._on_radar_targets_ready(targets)
        has_radar_only = any(getattr(t, "detection", None) is None for t in targets)
        self._refresh_fusion_mode_badge(
            camera_degraded=fog_on,
            has_radar=bool(targets),
            has_radar_only=has_radar_only,
        )
        held_state = getattr(self, "_last_alert_state", AlertSeverity.SAFE)
        held_tid = getattr(self, "_last_primary_target_id", None)
        colors = {
            AlertSeverity.SAFE: ("SAFE", (60, 200, 60)),
            AlertSeverity.WARN: ("WARN", (0, 191, 255)),
            AlertSeverity.DANGER: ("DANGER", (35, 35, 245)),
        }
        nearest = sorted(targets, key=lambda target: target.distance_m)
        label_ids = {target.target_id for target in nearest[:3]}
        label_ids.add(self.selected_target_id)
        objects = []
        for target in reversed(nearest):
            detection = None if fog_on else target.detection
            sev = self.alert_state_machine.evaluate_target(target)
            if (
                held_tid is not None
                and target.target_id == held_tid
                and held_state in SEVERITY_LEVELS
                and getattr(target, "in_ego_path", True)
                and SEVERITY_LEVELS[held_state] > SEVERITY_LEVELS[sev]
            ):
                sev = held_state
            level, color = colors[sev]
            if detection is not None:
                name = detection.class_name
                label = f"#{target.target_id} {name} {target.distance_m:.1f} m"
                s_mode = "FUSED"
                is_assoc = True
            else:
                label = ""
                s_mode = "RADAR_ONLY"
                is_assoc = False
            objects.append(FusedObject(
                id=target.target_id, detection=detection, radar_target=target,
                projected_px=target.projected_px, is_associated=is_assoc, threat_level=level,
                threat_color_bgr=color, display_label=label if target.target_id in label_ids else "",
                sensor_mode=s_mode,
            ))
        # Bổ sung các khung YOLO cho mọi phương tiện/người khác trong khung hình chưa có trong CSV Radar
        if not fog_on and getattr(self, "current_detections", None):
            fused_boxes = [o.detection for o in objects if o.detection is not None]
            for det in self.current_detections:
                overlaps_fused = False
                d_area = max(1.0, (det.x2 - det.x1) * (det.y2 - det.y1))
                for fb in fused_boxes:
                    ix1 = max(det.x1, fb.x1)
                    iy1 = max(det.y1, fb.y1)
                    ix2 = min(det.x2, fb.x2)
                    iy2 = min(det.y2, fb.y2)
                    if ix2 > ix1 and iy2 > iy1:
                        inter = (ix2 - ix1) * (iy2 - iy1)
                        fb_area = max(1.0, (fb.x2 - fb.x1) * (fb.y2 - fb.y1))
                        iou = inter / max(1.0, d_area + fb_area - inter)
                        if iou >= 0.25 or (inter / d_area) >= 0.45:
                            overlaps_fused = True
                            break
                if not overlaps_fused:
                    objects.append(FusedObject(
                        id=-1,
                        detection=det,
                        radar_target=None,
                        projected_px=None,
                        is_associated=False,
                        threat_level="SAFE",
                        threat_color_bgr=(60, 200, 60),
                        display_label=f"{det.class_name}",
                        sensor_mode="CAMERA_ONLY",
                    ))
        self.current_fused_objects = objects
        if hasattr(self, "obstacle_count_label"):
            self.obstacle_count_label.setText(f"Đối tượng trong vùng quét: {len(targets)}")
        self._present_frame_to_view(draw_fused_annotations(
            frame, objects, selected_target_id=self.selected_target_id, camera_degraded=fog_on,
            show_camera_only=not fog_on,
        ))

    def _on_frame_ready(self, frame):
        """Bí danh tương thích ngược cho CameraWorker"""
        self._on_camera_frame_captured(frame)

    def _count_rendered_frame(self, now):
        self._last_frame_render_t = now
        self.fps_counter += 1
        if now - self.last_fps_time >= 1.0:
            self.current_fps = self.fps_counter / (now - self.last_fps_time)
            self.fps_counter = 0
            self.last_fps_time = now
            self.fps_label.setText(f"FPS: {self.current_fps:.1f}")

    @staticmethod
    def _visual_only(det):
        return FusedObject(-1, det, None, None, False, "UNMEASURED",
                           (168, 155, 140), det.class_name, "CAMERA_ONLY")

    def _update_live_counts(self, objects):
        self._camera_names = tuple(o.detection.class_name for o in objects if o.detection is not None)
        measured = sum(o.radar_target is not None for o in objects)
        self._last_obs_count = measured
        key = (len(self._camera_names), measured)
        if getattr(self, "_count_key", None) != key and hasattr(self, "obstacle_count_label"):
            self.obstacle_count_label.setText(f"Camera: {key[0]} · Đã đo: {measured}")
            self._count_key = key

    def _check_live_timeout(self):
        """Qt gọi định kỳ kể cả khi cả hai luồng ngừng phát tín hiệu."""
        if getattr(self, "_live_stopped", False) or self._calibrated_replay:
            return
        if hasattr(self, "check_sim") and self.check_sim.isChecked():
            return
        now = time.monotonic()
        no_radar = now - self._last_radar_rx_t > 0.30 or not self._last_radar_rx_t
        no_camera = now - self._last_camera_t > 0.35 or not self._last_camera_t
        if not no_radar and not no_camera:
            return
        if no_radar:
            self._raw_fusion_targets = []
        if no_camera:
            self._last_det_ready_t = self._last_det_frame_ts = 0.0
        self.fusion_engine.reset_tracking()
        self._verified_radar_ids.clear()
        self._last_live_update = None
        self._measurement_notice = "Mất dữ liệu radar" if no_radar else "Mất dữ liệu camera"
        # Radar mất kết nối vẫn giữ các khung còn mới, bỏ hẳn số đo cũ.
        fresh_det = now - getattr(self, "_last_det_frame_ts", 0.) <= .35
        fresh_depth = now - getattr(self, "current_depth_ts", 0.) <= .45
        self.current_fused_objects = [] if no_camera else [
            self._visual_only(o.detection) for o in getattr(self, "current_fused_objects", [])
            if o.detection is not None and (fresh_depth if o.detection.class_id == -2 else fresh_det)]
        self._update_live_counts(self.current_fused_objects)
        self._publish_targets([])
        self._refresh_fusion_mode_badge()
        if no_camera and self.current_frame is not None:
            self.current_frame = None
            self.current_detections = []
            self.current_depth_map = None
            self.camera_view.setText("Mất tín hiệu camera")

    def _publish_live_fusion(self, objects, now, degraded, det_ts):
        # Chỉ các cặp khớp ở nhịp này mới được xác nhận. Không tái dùng
        # khoảng cách của một ID cũ sau khi mất đối tượng camera.
        self._verified_radar_ids = {o.id: now for o in objects if o.is_associated}
        # Camera-first áp dụng cả khi ba lô che ống kính làm ảnh chuyển sang LOW_LIGHT.
        independent = getattr(self, "show_radar_only_obstacles", False)
        candidates = [o.radar_target for o in objects if o.radar_target is not None
                      and (o.is_associated or independent)]
        targets = self._filter_live_radar_targets_by_camera(candidates, now)
        ids = {t.target_id for t in targets}
        visible = [o for o in objects if o.radar_target is None or o.id in ids]
        self.current_fused_objects = visible
        self._update_live_counts(visible)
        if not self._last_radar_rx_t or now - self._last_radar_rx_t > 0.30:
            notice = "Mất dữ liệu radar"
        elif now < getattr(self, "_near_until", 0.):
            notice = "Tín hiệu dưới ngưỡng đo · Kiểm tra vùng gần"
        elif degraded and not targets:
            notice = "Camera tối hoặc bị che · Kiểm tra tầm nhìn"
        elif not det_ts or now - det_ts > 0.35:
            notice = "Chưa có nhận diện camera mới"
        elif any(o.detection is not None and o.radar_target is None for o in visible):
            notice = "Có vật chưa đo được khoảng cách"
        else:
            notice = ""
        self._measurement_notice = notice
        signature = (self._last_radar_rx_t, notice, self._camera_names, tuple(
            (o.id, getattr(o.detection, "track_id", -1), o.display_label, o.threat_level)
            for o in visible if o.radar_target is not None))
        if signature != getattr(self, "_last_live_update", None):
            self._last_live_update = signature
            self._publish_targets(targets)
        # Lấy mức theo cùng quy tắc với banner, kể cả giai đoạn giữ báo động.
        styles = {AlertSeverity.DANGER: ("DANGER", (40, 40, 230)),
                  AlertSeverity.WARN: ("WARN", (30, 200, 240)),
                  AlertSeverity.SAFE: ("SAFE", (60, 200, 60))}
        for obj in visible:
            if obj.radar_target is None:
                continue
            severity = self.alert_state_machine.evaluate_target(obj.radar_target)
            if obj.id == getattr(self, "_last_primary_target_id", None):
                severity = self._last_alert_state
            obj.threat_level, obj.threat_color_bgr = styles[severity]
        return visible

    def _render_fused_frame(self, frame, detections):
        """Thực hiện Sensor Fusion và vẽ khung hình lên Camera View với độ mượt tối đa"""
        now = time.time()
        self._count_rendered_frame(now)

        # Đánh giá tầm nhìn Camera (~5 Hz) để kích hoạt dự phòng Radar khi sương mù/mờ/tối
        mono_now = time.monotonic()
        if mono_now - getattr(self, "_last_vis_check_t", 0.0) >= 0.20:
            self._last_vis_check_t = mono_now
            self._cam_vis_state = assess_camera_visibility(frame)
        vis_state = self._cam_vis_state[0]
        camera_degraded = vis_state in ("FOG_BLUR", "LOW_LIGHT")

        last_rx = getattr(self, "_last_radar_rx_t", 0.0)
        radar_dt = (mono_now - last_rx) if last_rx > 0.0 else 0.0
        is_sim = bool(hasattr(self, "check_sim") and self.check_sim.isChecked())

        live = not is_sim and not self._calibrated_replay
        radar_for_fusion = self._raw_fusion_targets
        use_depth_now = bool(getattr(self, "depth_enabled", True)) and not self._calibrated_replay
        depth_ts_now = float(getattr(self, "current_depth_ts", 0.0))
        det_ts_now = float(getattr(self, "_last_det_frame_ts", 0.0)) or float(getattr(self, "_last_det_ready_t", 0.0))
        if live:
            if not last_rx or radar_dt > 0.30:
                radar_for_fusion = []
                self.fusion_engine.reset_tracking()
            if not det_ts_now or mono_now - det_ts_now > 0.35:
                detections = []
            detections = [d for d in detections if not getattr(d, "missed_frames", 0)]
            if detections and len(radar_for_fusion) > 1:
                radar_for_fusion = self.fusion_engine.deduplicate_radar_by_detections(
                    radar_for_fusion, detections, frame.shape[:2])
        fused_objects = self.fusion_engine.fuse(
            radar_targets=radar_for_fusion,
            detections=detections,
            frame_shape=frame.shape[:2],
            warn_dist_m=self.warn_dist,
            warn_ttc_s=self.warn_ttc,
            danger_dist_m=self.danger_dist,
            danger_ttc_s=self.danger_ttc,
            radar_dt_sec=radar_dt,
            now_ts=mono_now,
            depth_map=self.current_depth_map if use_depth_now else None,
            depth_ts=depth_ts_now if (use_depth_now and depth_ts_now > 0.0) else None,
            det_ts=det_ts_now if det_ts_now > 0.0 else None,
            radar_ts=last_rx if last_rx > 0.0 else None,
        )
        allow_radar_only = bool(getattr(self, "show_radar_only_obstacles", False))
        if live:
            # Dữ liệu giữ dấu không phải phép đo hiện tại. Không dùng lại mét cũ.
            fused_objects = [self._visual_only(o.detection) if o.sensor_mode == "RCS_ASSIST"
                             else o for o in fused_objects]
            if (use_depth_now and getattr(self, "detect_all_obstacles", True)
                    and getattr(self, "keep_static_targets", True)):
                if not hasattr(self, "_foreground"):
                    self._foreground = StaticForeground()
                extra = self._foreground.detect(self.current_depth_map, depth_ts_now, mono_now,
                                                frame.shape, detections)
                fused_objects.extend(self._visual_only(d) for d in extra)
            draw_objects = self._publish_live_fusion(fused_objects, mono_now, camera_degraded, det_ts_now)
            has_radar = bool(self.current_targets)
        else:
            self.current_fused_objects = draw_objects = fused_objects
            has_radar = bool(radar_for_fusion)
        has_rcs_assist = any(getattr(f, "sensor_mode", "") == "RCS_ASSIST" for f in draw_objects)
        has_radar_only_vis = bool(
            allow_radar_only
            and not is_sim
            and any(getattr(f, "sensor_mode", "") == "RADAR_ONLY" for f in draw_objects)
        )
        self._refresh_fusion_mode_badge(
            camera_degraded=camera_degraded and (not live or allow_radar_only),
            has_radar=has_radar,
            has_rcs_assist=has_rcs_assist,
            has_radar_only=has_radar_only_vis,
        )

        if not live and hasattr(self, "obstacle_count_label"):
            obs_count = sum(o.radar_target is not None or o.sensor_mode == "RCS_ASSIST"
                            for o in draw_objects)
            if getattr(self, "_last_obs_count", None) != obs_count:
                self._last_obs_count = obs_count
                self.obstacle_count_label.setText(f"Đối tượng trong vùng quét: {obs_count}")

        calib_on = bool(
            self._is_admin_session()
            and getattr(self, "check_calib_overlay", None)
            and self.check_calib_overlay.isChecked()
        )
        annotated = draw_fused_annotations(
            frame,
            draw_objects,
            selected_target_id=self.selected_target_id,
            camera_degraded=camera_degraded,
            calibration_overlay=calib_on,
            show_camera_only=True,
            show_radar_only_obstacles=(allow_radar_only and not is_sim),
        )

        self._present_frame_to_view(annotated)

    def _refresh_ai_device_badge(self, latency_ms: float = 0.0):
        """Cập nhật chip hiển thị mô hình AI (YOLO-World / YOLOv8n), thiết bị (GPU RTX 4060 / CPU) và độ trễ."""
        if not hasattr(self, "gpu_status_label") or not hasattr(self, "detector_worker"):
            return
        is_gpu = bool(getattr(self.detector_worker, "is_gpu_active", False))
        dev_lbl = getattr(self.detector_worker, "device_label", "CPU")
        model_lbl = getattr(self.detector_worker, "model_short_name", "YOLOv8n")
        provider = getattr(self.detector_worker.detector, "active_provider", "CPUExecutionProvider")
        dot_color = "#2ECC71" if is_gpu else "#F59E0B"
        lat_txt = f" · {latency_ms:.1f}ms" if latency_ms > 0.0 else ""
        depth_ready = bool(getattr(self, "depth_enabled", False) and hasattr(self, "depth_worker") and self.depth_worker.is_ready)
        depth_tag = " + Depth" if depth_ready else ""
        self.gpu_status_label.setText(f"<font color='{dot_color}'>●</font> {model_lbl}{depth_tag}: {dev_lbl}{lat_txt}")
        self.gpu_status_label.setToolTip(
            f"Mô hình nhận diện: {model_lbl}\n"
            f"Depth Anything V2 (phân biệt trước–sau tương đối): {'Bật' if depth_ready else 'Tắt'}\n"
            f"Bộ thực thi ONNX Runtime: {provider}\n"
            f"Thiết bị: {dev_lbl}" + (f"\nĐộ trễ suy luận trung bình: {latency_ms:.1f} ms" if latency_ms > 0.0 else "")
        )
        if hasattr(self, "lbl_perf_diag") and latency_ms > 0.0:
            depth_lat = float(getattr(self, "_depth_latency_ema", 0.0))
            depth_line = (
                f"• Phân biệt thứ tự gần–xa: Depth Anything V2 Small FP16 (<b>{depth_lat:.1f} ms</b>, không ước lượng số mét ảo)<br>"
                if depth_ready and depth_lat > 0.0 else ""
            )
            self.lbl_perf_diag.setText(
                f"• Mô hình nhận diện hình ảnh: <b>{model_lbl}</b> (<b>{dev_lbl}</b> / {provider})<br>"
                f"• Thời gian xử lý nhận diện thực tế: <b>{latency_ms:.1f} ms/khung hình</b><br>"
                f"{depth_line}"
                "• Thuật toán theo vết: DetectionTracker (Kalman Filter + Hungarian Algorithm)<br>"
                "• Hợp nhất Camera-first: Chiếu lỗ kim + Mahalanobis + Hungarian 1-1 + Depth trước–sau"
            )

    def _on_detections_ready(self, detections, frame, latency_ms, frame_ts=None):
        """
        Cập nhật danh sách Bounding Box đã được DetectionTracker (Kalman + Hungarian) làm mượt từ DetectorWorker.
        """
        if getattr(self, "_live_stopped", False) or (frame_ts and frame_ts < getattr(self, "_live_started_t", 0.0)):
            return
        now_m = time.monotonic()
        self._last_det_ready_t = now_m
        self._last_det_frame_ts = now_m if frame_ts is None else float(frame_ts)
        if latency_ms and latency_ms > 0.0:
            prev_ema = float(getattr(self, "_ai_latency_ema", 0.0))
            self._ai_latency_ema = latency_ms if prev_ema <= 0.0 else (0.25 * latency_ms + 0.75 * prev_ema)
            if now_m - float(getattr(self, "_last_gpu_badge_t", 0.0)) >= 0.8:
                self._last_gpu_badge_t = now_m
                self._refresh_ai_device_badge(self._ai_latency_ema)
        if self._calibrated_replay:
            self.current_detections = detections
            self._detections_fresh = True
            return
        self.current_detections = detections
        self._detections_fresh = True
        # Fallback: nếu luồng gọi trực tiếp ngoài vòng phát 30 FPS hoặc đã quá 80ms chưa vẽ
        if time.time() - self._last_frame_render_t >= 0.08:
            self._render_fused_frame(frame, detections)

    def _present_frame_to_view(self, bgr_frame: np.ndarray) -> None:
        """Resize nhanh và dùng trực tiếp QImage.Format_BGR888 (bỏ qua bước copy BGR->RGB mỗi khung hình)."""
        h, w = bgr_frame.shape[:2]
        vw = max(1, self.camera_view.width())
        vh = max(1, self.camera_view.height())
        scale = min(vw / max(1, w), vh / max(1, h))
        if 0.0 < scale < 0.98 or scale > 1.02:
            nw = max(1, int(round(w * scale)))
            nh = max(1, int(round(h * scale)))
            disp = cv2.resize(bgr_frame, (nw, nh), interpolation=cv2.INTER_LINEAR)
        else:
            disp = np.ascontiguousarray(bgr_frame)
        dh, dw = disp.shape[:2]
        self._last_disp_frame = disp
        qt_img = QImage(disp.data, dw, dh, int(disp.strides[0]), QImage.Format.Format_BGR888)
        self.camera_view.setPixmap(QPixmap.fromImage(qt_img))

    def _display_raw_frame(self, frame):
        """Hiển thị khung hình thô khi detector đang tải hoặc tắt"""
        self._present_frame_to_view(frame)

    def _on_camera_view_clicked(self, pos):
        """Tìm mục tiêu tương ứng với vị trí nhấp chuột trên khung hình Camera"""
        if not self.current_fused_objects or self.current_frame is None:
            return

        lbl_w = self.camera_view.width()
        lbl_h = self.camera_view.height()
        img_h, img_w = self.current_frame.shape[:2]

        scale = min(lbl_w / img_w, lbl_h / img_h)
        disp_w = img_w * scale
        disp_h = img_h * scale
        off_x = (lbl_w - disp_w) / 2.0
        off_y = (lbl_h - disp_h) / 2.0

        clk_x = (pos.x() - off_x) / scale
        clk_y = (pos.y() - off_y) / scale

        matched = None
        for obj in self.current_fused_objects:
            if obj.detection is not None:
                d = obj.detection
                if d.x1 <= clk_x <= d.x2 and d.y1 <= clk_y <= d.y2:
                    matched = obj
                    break

        if matched:
            self.selected_target_id = matched.id
            self.selected_target = matched.radar_target
            self.radar_canvas.set_selected_target_id(self.selected_target_id)
            if matched.radar_target is not None:
                self._update_telemetry_label(matched.radar_target, is_nearest=False)
                det_cls = matched.detection.class_name if matched.detection else "Chưa xác định"
                self._open_target_detail_popup(matched.radar_target, det_cls)
        else:
            self.selected_target_id = None
            self.selected_target = None
            self.radar_canvas.set_selected_target_id(None)
            self._update_telemetry_default()

    def _open_target_detail_popup(self, target, det_name="Chưa xác định"):
        """Mở cửa sổ nhỏ hiển thị thông số chi tiết của mục tiêu được nhấp (Giai đoạn 8)"""
        tid = getattr(target, 'target_id', getattr(target, 'id', 1))
        ang_vel = self.fusion_engine.get_angular_velocity(tid) if hasattr(self, "fusion_engine") else 0.0
        is_admin = self._is_admin_session()
        assoc_mode = (
            getattr(self.fusion_engine, "assoc_mode", "mahalanobis")
            if (is_admin and hasattr(self, "fusion_engine"))
            else None
        )
        assoc_conf = (
            self.fusion_engine.get_target_assoc_confidence(tid)
            if (is_admin and hasattr(self, "fusion_engine"))
            else None
        )
        dlg = TargetDetailDialog(
            target, det_name, self,
            angular_vel_deg_s=ang_vel,
            assoc_mode=assoc_mode,
            assoc_conf=assoc_conf,
        )
        dlg.exec()

    def _reset_selection_to_nearest(self):
        """Đặt lại chọn lựa về mục tiêu gần nhất (Giai đoạn 5)"""
        self.selected_target_id = None
        self.selected_target = None
        self.radar_canvas.set_selected_target_id(None)
        self._update_telemetry_default()

    def _open_selected_target_detail(self):
        """Mở cửa sổ thông số chi tiết cho mục tiêu đang được chọn hoặc mục tiêu gần nhất"""
        if self.selected_target:
            det_name = "Chưa xác định"
            for obj in getattr(self, "current_fused_objects", []):
                if obj.id == self.selected_target.target_id and obj.detection:
                    det_name = obj.detection.class_name
                    break
            self._open_target_detail_popup(self.selected_target, det_name)
        else:
            valid_targets = [t for t in self.current_targets if t.valid] if hasattr(self, 'current_targets') else []
            if valid_targets:
                nearest = min(valid_targets, key=lambda t: t.distance_m)
                self._open_target_detail_popup(nearest, "Đối tượng gần nhất")
            else:
                show_info_dialog(self, "Thông báo", "Hiện tại không có đối tượng nào trong vùng quan sát.")

    def _start_bg_calibration(self):
        """Bắt đầu phiên hiệu chuẩn lọc nền tĩnh 5 giây (Giai đoạn 1 & 5)"""
        if config_manager.get("keep_static_targets", True):
            show_info_dialog(self, "Giữ mục tiêu đứng yên",
                             "Tắt giữ mục tiêu đứng yên trong cài đặt và lưu trước khi hiệu chuẩn nền.")
            return
        if not hasattr(self, "radar_worker") or not self.radar_worker.isRunning():
            show_info_dialog(self, "Chưa bật Radar", "Vui lòng nhấn 'Bắt đầu' để kết nối Radar trước khi hiệu chuẩn nền.")
            return
        if hasattr(self.radar_worker, "pipeline"):
            self.radar_worker.pipeline.start_background_calibration(5.0)
            self.btn_calib_bg.setEnabled(False)
            self.calib_prog_bar.setValue(0)
            self.calib_timer.start(100)

    def _clear_background(self):
        """Xóa toàn bộ dữ liệu nền tĩnh đã học (Giai đoạn 1 & 5)"""
        if hasattr(self, "radar_worker") and hasattr(self.radar_worker, "pipeline"):
            self.radar_worker.pipeline.clear_background()
            self.calib_prog_bar.setValue(0)
            self.lbl_calib_info.setText("Điểm nền đang áp dụng: 0 điểm (đã xóa toàn bộ dữ liệu nền).")
            show_info_dialog(self, "Đã xóa nền", "Dữ liệu nền tĩnh đã được dọn sạch trong bộ nhớ và background.json.")

    def _on_calib_tick(self):
        """Đồng hồ cập nhật thanh tiến trình hiệu chuẩn nền 5 giây"""
        if not hasattr(self, "radar_worker") or not hasattr(self.radar_worker, "pipeline"):
            self.calib_timer.stop()
            self.btn_calib_bg.setEnabled(True)
            return
        bg = self.radar_worker.pipeline.background
        prog = bg.calibration_progress
        self.calib_prog_bar.setValue(int(prog * 100))
        cells = bg.get_points_count()
        self.lbl_calib_info.setText(f"Đang thu thập nền tĩnh: {int(prog * 100)}%...")
        if prog >= 1.0 or not bg.is_calibrating:
            self.calib_timer.stop()
            self.btn_calib_bg.setEnabled(True)
            self.calib_prog_bar.setValue(100)
            self.lbl_calib_info.setText(f"Điểm nền đang áp dụng: {cells} điểm (đã lưu vào background.json).")

