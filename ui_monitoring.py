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
from fusion_engine import (
    FusionEngine, FusedObject, draw_fused_annotations,
    assess_camera_visibility, apply_fog_simulation
)
from radar_canvas import RadarCanvas
from alert_engine import AlertStateMachine, AlertSeverity, IncidentAggregator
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
        is_sim = self.check_sim.isChecked()
        cam_flip = bool(config_manager.get("flip_camera_horizontal", False))
        self.camera_worker = CameraWorker(source=0, flip_horizontal=cam_flip, target_width=1280, target_height=720, target_fps=30)
        self.camera_worker.frame_ready.connect(self._on_camera_frame_captured)

        # Bộ nhận diện đối tượng YOLOv8n (ONNX Runtime)
        model_path = str(config_manager.get("detector_model_path", "models/yolov8n.onnx"))
        conf_th = float(config_manager.get("detector_conf_threshold", 0.50))
        iou_th = float(config_manager.get("detector_iou_threshold", 0.45))
        self.detector_worker = DetectorWorker(model_path=model_path, conf_thresh=conf_th, iou_thresh=iou_th)
        self.detector_worker.detections_ready.connect(self._on_detections_ready)

        # Bộ máy Sensor Fusion kết hợp Radar & Camera
        self.fusion_engine = FusionEngine(
            hfov_deg=float(config_manager.get("camera_hfov_deg", 65.0)),
            offset_x_m=float(config_manager.get("offset_x_m", 0.0)),
            offset_y_m=float(config_manager.get("offset_y_m", 0.0)),
            invert_radar_x=bool(config_manager.get("invert_radar_x", True)),
            yaw_offset_deg=float(config_manager.get("yaw_offset_deg", 0.0)),
            assoc_mode=str(config_manager.get("fusion_assoc_mode", "mahalanobis")),
        )
        self._refresh_fusion_mode_badge()
        self._last_radar_rx_t = 0.0
        self._cam_vis_state = ("NORMAL", 100.0, 100.0)
        self._last_vis_check_t = 0.0
        self._reset_peak_incident_snapshot()

        self.radar_worker = RadarWorker(is_simulation=is_sim)
        self.radar_worker.targets_ready.connect(self._on_radar_targets_ready)
        self.radar_worker.raw_status_ready.connect(self._on_raw_status_ready)
        self.radar_worker.status_changed.connect(self._on_radar_status_changed)

        # Bộ ghi phiên đo thật MP4 + CSV đồng bộ
        self.session_recorder = SessionRecorder()

        # Luồng phát lại Video thật + Radar CSV đồng bộ cho Chế độ mô phỏng
        self.sim_player = SimulationPlayer()
        self.sim_player.frame_ready.connect(self._on_camera_frame_captured)
        self.sim_player.targets_ready.connect(self._on_radar_targets_ready)
        self.sim_player.raw_status_ready.connect(self._on_raw_status_ready)
        self.sim_player.status_changed.connect(self._on_sim_status_changed)

    def _get_bg_points_count(self) -> int:
        if hasattr(self, "radar_worker") and hasattr(self.radar_worker, "pipeline"):
            return self.radar_worker.pipeline.background.get_points_count()
        try:
            from radar_parser import BackgroundModel
            return BackgroundModel().get_points_count()
        except Exception:
            return 0

    def _on_raw_status_ready(self, raw_status_list: list):
        """Cập nhật bảng gỡ lỗi 3 slot thô của Radar (Bước E) - làm mượt tần suất ~5 Hz để dễ đọc"""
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
            if "Ngừng kết nối" in message or "Lỗi" in message or "Không tìm thấy" in message:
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
        """Nạp danh sách video mô phỏng thực tế (Nexar & kịch bản mặc định)"""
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

        # 0b. Bộ video giao thông bổ sung (captures/custom_scenarios/*.mp4 + .csv)
        custom_dir = os.path.join(captures_dir, "custom_scenarios")
        custom_labels = {
            "14371710_1280_720_60fps.mp4": "Người đi bộ qua đường",
            "13858526-hd_1920_1080_50fps.mp4": "Đêm mưa",
            "pedestrians_summer_street.mp4": "Phố người đi bộ",
            "project_video.mp4": "Cao tốc nắng",
            "challenge_video.mp4": "Hầm cầu bóng râm",
            "harder_challenge_video.mp4": "Đường đèo ngoằn ngoèo",
            "ju1.mp4": "Đường phố đa làn 1",
            "ju2.mp4": "Đường phố đông đúc 2",
            "test1.mp4": "Cao tốc góc cao",
            "test_video.mp4": "Cao tốc ngắn",
        }
        if os.path.isdir(custom_dir):
            for fname in sorted(os.listdir(custom_dir)):
                if not fname.lower().endswith((".mp4", ".avi", ".mkv")):
                    continue
                vpath = os.path.join(custom_dir, fname)
                cpath = os.path.splitext(vpath)[0] + ".csv"
                desc = custom_labels.get(fname, "")
                item_lbl = f"[Bộ bổ sung · {desc}] {fname}" if desc else f"[Bộ bổ sung] {fname}"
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
                label = f"[{' · '.join(desc_parts)}] {fname}"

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

    def _start_system(self):
        port = self.combo_ports.currentText()
        baud = int(self.combo_baud.currentText())
        sim = self.check_sim.isChecked()

        self._telemetry_ema.clear()
        self._last_telemetry_render_t = 0.0
        self._last_telemetry_sev = None
        self._last_telemetry_tid = None
        self._last_frame_render_t = 0.0
        self._prev_flow_gray = None
        self._detections_fresh = False
        if hasattr(self, "detector_worker"):
            self.detector_worker.reset_tracker()

        if sim:
            scen = self.combo_sim_scenario.currentData() if hasattr(self, "combo_sim_scenario") else None
            if scen is None:
                scen = {"video": "", "csv": "", "alert_start": 0.0}
            start_sec = scen.get("alert_start", 0.0) if (hasattr(self, "check_sim_jump") and self.check_sim_jump.isChecked()) else 0.0
            self.sim_player.set_paths(scen.get("video", ""), scen.get("csv", ""), start_sec=start_sec)
            self.detector_worker.start()
            self.sim_player.start()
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

            self.camera_worker.set_source(cam_idx)
            self.camera_worker.set_flip(self.check_cfg_flip_cam.isChecked() if hasattr(self, 'check_cfg_flip_cam') else False)
            self.camera_worker.set_simulation(False)

            self.camera_worker.start()
            self.detector_worker.start()
            self.radar_worker.start()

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
    ) -> None:
        """Cập nhật badge chế độ ghép cặp hiện tại ở thanh trạng thái (chỉ hiện với Quản trị viên)."""
        if not hasattr(self, "fusion_mode_badge"):
            return
        if not self._is_admin_session():
            self.fusion_mode_badge.setVisible(False)
            return
        self.fusion_mode_badge.setVisible(True)
        if camera_degraded and has_radar:
            self.fusion_mode_badge.setText("Dự phòng: Ưu tiên Radar (Camera mờ/tối)")
            self.fusion_mode_badge.setStyleSheet(
                "background-color: #78350F; color: #FCD34D; border: 1px solid #D97706; "
                "border-radius: 4px; padding: 4px 10px; font-size: 11px; font-weight: 700;"
            )
        elif has_rcs_assist:
            self.fusion_mode_badge.setText("Giữ dấu Camera (Che khuất RCS)")
            self.fusion_mode_badge.setStyleSheet(
                "background-color: #713F12; color: #FDE047; border: 1px solid #EAB308; "
                "border-radius: 4px; padding: 4px 10px; font-size: 11px; font-weight: 700;"
            )
        elif getattr(self, "fusion_engine", None) and self.fusion_engine.assoc_mode == "ai_mlp":
            self.fusion_mode_badge.setText("Ghép cặp: AI (MLP + Hungarian)")
            self.fusion_mode_badge.setStyleSheet(
                "background-color: #1E1B4B; color: #C4B5FD; border: 1px solid #6366F1; "
                "border-radius: 4px; padding: 4px 10px; font-size: 11px; font-weight: 700;"
            )
        else:
            self.fusion_mode_badge.setText("Ghép cặp: Mahalanobis + Hungarian")
            self.fusion_mode_badge.setStyleSheet(
                "background-color: #0F2942; color: #7DD3FC; border: 1px solid #0284C7; "
                "border-radius: 4px; padding: 4px 10px; font-size: 11px; font-weight: 700;"
            )

    def _toggle_ai_assoc_mode(self, checked: bool) -> None:
        """Bật/tắt chế độ ghép cặp AI Pairwise MLP để đối chứng trực tiếp với Mahalanobis (chỉ Quản trị viên)."""
        if not self._is_admin_session():
            return
        mode = "ai_mlp" if checked else "mahalanobis"
        if hasattr(self, "fusion_engine"):
            self.fusion_engine.set_assoc_mode(mode)
        config_manager.update({"fusion_assoc_mode": mode})
        self._refresh_fusion_mode_badge()

    def _stop_system(self):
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
        if hasattr(self, 'camera_worker') and self.camera_worker.isRunning():
            self.camera_worker.stop()
        if hasattr(self, 'detector_worker') and self.detector_worker.isRunning():
            self.detector_worker.stop()
        if hasattr(self, 'radar_worker') and self.radar_worker.isRunning():
            self.radar_worker.stop()

        if hasattr(self, "combo_sim_scenario"):
            self.combo_sim_scenario.setEnabled(True)
            self.btn_browse_sim.setEnabled(True)
            self.check_sim_jump.setEnabled(True)

        self.current_targets = []
        self.smoothed_targets = []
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
            self.status_banner.setText("CHƯA GIÁM SÁT")
            self.status_banner.setStyleSheet("background-color: #334155; color: #94A3B8; border: 1px solid #475569; border-radius: 4px; padding: 5px 16px; font-weight: 800; font-size: 14px;")
            self.status_banner.setToolTip("Trạng thái: Hệ thống đang dừng - Chưa kích hoạt cảm biến")
        if hasattr(self, 'radar_canvas'):
            self.radar_canvas.set_monitoring(False)

        self._update_telemetry_default()
        self._set_camera_idle_placeholder()

    def _smooth_target_for_ui(self, target: RadarTarget) -> RadarTarget:
        """Làm mượt thông số hiển thị (khoảng cách, vận tốc, TTC) để số KPI ổn định, dễ đọc."""
        tid = target.target_id
        alpha_d = 0.30
        alpha_v = 0.22
        st = self._telemetry_ema.get(tid)
        if st is None:
            st = {
                "x": float(target.x_m),
                "y": float(target.y_m),
                "speed": float(target.speed_kmh),
                "closing": float(getattr(target, "closing_speed_mps", 0.0)),
            }
            self._telemetry_ema[tid] = st
        else:
            st["x"] = alpha_d * float(target.x_m) + (1.0 - alpha_d) * st["x"]
            st["y"] = alpha_d * float(target.y_m) + (1.0 - alpha_d) * st["y"]
            st["speed"] = alpha_v * float(target.speed_kmh) + (1.0 - alpha_v) * st["speed"]
            raw_c = float(getattr(target, "closing_speed_mps", -target.speed_kmh / 3.6))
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

    def _on_radar_targets_ready(self, targets):
        self._last_radar_rx_t = time.monotonic()
        if hasattr(self, "session_recorder") and self.session_recorder.is_recording:
            self.session_recorder.write_radar_targets(targets)
        self.current_targets = targets
        self._evaluate_collision_risk()

        # Dọn cache EMA cho các ID đã rời khỏi vùng quan sát
        active_ids = {t.target_id for t in targets if t.valid}
        for stale_id in [k for k in self._telemetry_ema.keys() if k not in active_ids]:
            del self._telemetry_ema[stale_id]

        smooth_targets = [self._smooth_target_for_ui(t) if t.valid else t for t in targets]
        if self.current_frame is not None and self.current_detections:
            smooth_targets = self.fusion_engine.deduplicate_radar_by_detections(
                smooth_targets, self.current_detections, self.current_frame.shape[:2]
            )
        self.smoothed_targets = smooth_targets
        self.radar_canvas.update_targets(smooth_targets)

        # Tìm mục tiêu ưu tiên hiển thị (đang chọn hoặc gần nhất)
        display_target = None
        is_nearest = True
        if self.selected_target_id is not None:
            updated = next((t for t in smooth_targets if t.target_id == self.selected_target_id and t.valid), None)
            if updated:
                self.selected_target = updated
                display_target = updated
                is_nearest = False
            else:
                self.selected_target = None
                self.selected_target_id = None
                self.radar_canvas.set_selected_target_id(None)

        if display_target is None:
            valid_smooth = [t for t in smooth_targets if t.valid]
            if valid_smooth:
                display_target = min(valid_smooth, key=lambda t: t.distance_m)

        # Làm mới bảng số KPI ở nhịp ~5.5 Hz (180ms) trừ khi đổi mục tiêu / đổi mức cảnh báo tức thì
        now = time.monotonic()
        curr_sev = self.alert_state_machine.evaluate_target(display_target) if display_target else AlertSeverity.SAFE
        curr_tid = display_target.target_id if display_target else None
        must_refresh = (
            curr_sev != self._last_telemetry_sev
            or curr_tid != self._last_telemetry_tid
            or (now - self._last_telemetry_render_t) >= 0.18
        )
        if must_refresh:
            self._last_telemetry_render_t = now
            self._last_telemetry_sev = curr_sev
            self._last_telemetry_tid = curr_tid
            if display_target is not None:
                self._update_telemetry_label(display_target, is_nearest=is_nearest, smooth_list=smooth_targets)
            else:
                self._update_telemetry_default()

        if self.current_frame is None and hasattr(self, 'obstacle_count_label'):
            valid_cnt = len([t for t in targets if t.valid])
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
            self.lbl_telemetry.setText(
                "<div style='font-family: \"Segoe UI\"; padding: 2px;'>"
                "<div style='margin-bottom: 8px;'>"
                "<span style='color: #CBD5E1; font-size: 12px; font-weight: 600;'>Trạng thái:</span> &nbsp;"
                "<span style='background-color: #1E293B; color: #94A3B8; border: 1px solid #475569; border-radius: 4px; padding: 2px 8px; font-size: 11px; font-weight: 600;'>Chưa có mục tiêu</span>"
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
                "Không có đối tượng trong vùng quan sát"
                "</div>"
                "</div>"
            )

    def _update_telemetry_label(self, t, is_nearest=False, smooth_list=None):
        """Hiển thị thông số dạng thẻ KPI công nghiệp chuẩn Người vận hành"""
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

        target_title = f"Đối tượng {t.target_id} (Gần nhất)" if is_nearest else f"Đối tượng {t.target_id}"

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
                sub_list_html += (
                    f"<div style='margin-bottom: 3px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis;'>"
                    f"<b style='color: #F1F5F9;'>Đối tượng {vt.target_id}:</b> {vt.distance_m:.2f}m &nbsp;|&nbsp; {vt_spd} &nbsp;|&nbsp; "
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

    def _evaluate_collision_risk(self):
        """Đánh giá trạng thái an toàn qua AlertStateMachine và gom sự cố IncidentAggregator (Giai đoạn 2 & 8)"""
        alert_state, primary_target, latency_ms = self.alert_state_machine.evaluate(
            self.current_targets, timestamp=time.monotonic()
        )

        if alert_state == AlertSeverity.DANGER:
            self.status_banner.setText("BÁO ĐỘNG")
            self.status_banner.setToolTip("Mức độ: Nguy cơ va chạm cao - Báo động khẩn cấp")
            self.status_banner.setStyleSheet("background-color: #7F1D1D; color: #FCA5A5; border: 1px solid #DC2626; border-radius: 4px; padding: 4px 16px; font-weight: 700; font-size: 13px;")
            if hasattr(self, 'status_reason_label'):
                if primary_target:
                    ttc_part = f", TTC = {primary_target.ttc_sec:.1f} s" if (primary_target.ttc_sec is not None and primary_target.ttc_sec > 0) else ""
                    self.status_reason_label.setText(
                        f"Đối tượng {primary_target.target_id} cách {primary_target.distance_m:.2f} m, nhỏ hơn ngưỡng nguy cơ {self.danger_dist:.1f} m{ttc_part}"
                    )
                else:
                    self.status_reason_label.setText(f"Có đối tượng trong cự ly nguy cơ (< {self.danger_dist:.1f} m)")
            self.current_flash_color = "#E74C3C"
            if not self.flash_timer.isActive():
                self.flash_timer.start(300)
        elif alert_state == AlertSeverity.WARN:
            self.status_banner.setText("CẢNH BÁO")
            self.status_banner.setToolTip("Mức độ: Có đối tượng trong vùng cảnh báo")
            self.status_banner.setStyleSheet("background-color: #78350F; color: #FCD34D; border: 1px solid #D97706; border-radius: 4px; padding: 4px 16px; font-weight: 700; font-size: 13px;")
            if hasattr(self, 'status_reason_label'):
                if primary_target:
                    self.status_reason_label.setText(
                        f"Đối tượng {primary_target.target_id} cách {primary_target.distance_m:.2f} m, nhỏ hơn ngưỡng an toàn {self.warn_dist:.1f} m"
                    )
                else:
                    self.status_reason_label.setText(f"Có đối tượng trong vùng cảnh báo (< {self.warn_dist:.1f} m)")
            self.current_flash_color = "#F39C12"
            if not self.flash_timer.isActive():
                self.flash_timer.start(500)
        else:
            self.status_banner.setText("AN TOÀN")
            self.status_banner.setToolTip("Mức độ: An toàn - Không có nguy cơ")
            self.status_banner.setStyleSheet("background-color: #064E3B; color: #34D399; border: 1px solid #059669; border-radius: 4px; padding: 4px 16px; font-weight: 700; font-size: 13px;")
            if hasattr(self, 'status_reason_label'):
                self.status_reason_label.setText("Không phát hiện nguy cơ va chạm trong vùng quét cảm biến")
            if self.flash_timer.isActive():
                self.flash_timer.stop()
                self._reset_camera_border()

        # Phát âm thanh trên luồng riêng
        if hasattr(self, "sound_worker"):
            self.sound_worker.set_severity(alert_state)

        # Cập nhật gom sự cố (kèm loại đối tượng thực tế từ Camera/Fusion & ghi chú nếu vào vùng mù)
        detected_obj_type = "Chưa xác định"
        if hasattr(self, "current_fused_objects") and self.current_fused_objects:
            for fo in self.current_fused_objects:
                if fo.detection:
                    detected_obj_type = fo.detection.class_name
                    break
        elif hasattr(self, "current_detections") and self.current_detections:
            detected_obj_type = self.current_detections[0].class_name

        inc_note = "mục tiêu vào vùng mù" if getattr(self.alert_state_machine, "blind_zone_active", False) else ""
        should_snapshot, completed_incident = self.incident_aggregator.update(
            current_state=alert_state,
            targets=self.current_targets,
            timestamp=time.monotonic(),
            object_type=detected_obj_type,
            notes=inc_note
        )

        # Lưu lại khung hình & thông số tại thời điểm nguy hiểm nhất (cự ly gần nhất) trong sự cố
        cur_inc = getattr(self.incident_aggregator, "current_incident", None)
        if cur_inc is not None and self.current_frame is not None and primary_target is not None:
            cur_dist = float(primary_target.distance_m)
            if getattr(self, "_peak_inc_id", None) != cur_inc.id or cur_dist < getattr(self, "_peak_inc_dist", 999.0):
                peak_time = time.strftime("%Y-%m-%d %H:%M:%S")
                self._peak_inc_id = cur_inc.id
                self._peak_inc_dist = cur_dist
                self._peak_inc_time = peak_time
                self._peak_inc_frame = self.current_frame.copy()
                self._peak_inc_info = {
                    "distance_m": cur_dist,
                    "speed_kmh": float(primary_target.speed_kmh),
                    "closing_speed_mps": float(getattr(primary_target, "closing_speed_mps", 0.0) or 0.0),
                    "ttc_sec": primary_target.ttc_sec,
                    "timestamp_str": peak_time,
                }

        # Khi sự cố kết thúc: chụp 1 ảnh tại thời điểm cực trị và đồng bộ 100% số liệu giữa ảnh với bảng Nhật ký
        if completed_incident is not None:
            self._finalize_and_queue_incident(completed_incident)

    def _reset_peak_incident_snapshot(self):
        self._peak_inc_id = None
        self._peak_inc_dist = 999.0
        self._peak_inc_time = None
        self._peak_inc_frame = None
        self._peak_inc_info = None

    def _finalize_and_queue_incident(self, completed_incident):
        """Đồng bộ ảnh hiện trường và bản ghi sự cố về cùng một thời điểm cực trị trước khi lưu."""
        if (
            getattr(self, "_peak_inc_id", None) == completed_incident.id
            and getattr(self, "_peak_inc_frame", None) is not None
            and getattr(self, "_peak_inc_info", None) is not None
        ):
            info = self._peak_inc_info
            completed_incident.start_time = self._peak_inc_time or completed_incident.start_time
            completed_incident.min_distance_m = float(info["distance_m"])
            completed_incident.speed_kmh_raw = float(info["speed_kmh"])
            completed_incident.max_speed_kmh = abs(float(info["speed_kmh"]))
            completed_incident.closing_speed_mps = float(info["closing_speed_mps"])
            completed_incident.min_ttc_sec = info["ttc_sec"]
            if completed_incident.max_severity == AlertSeverity.DANGER:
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
            ))
        return shifted

    def _on_camera_frame_captured(self, frame):
        """Thu nhận khung hình từ CameraWorker / SimulationPlayer (30 FPS + Optical Flow giữa các nhịp YOLO)"""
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
        if hasattr(self, 'detector_worker') and self.detector_worker.isRunning():
            self.detector_worker.push_frame(frame)
            try:
                small = cv2.resize(frame, (320, 180), interpolation=cv2.INTER_NEAREST)
                curr_gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
            except Exception:
                curr_gray = None

            if (
                curr_gray is not None
                and self._prev_flow_gray is not None
                and self.current_detections
                and not self._detections_fresh
            ):
                self.current_detections = self._propagate_detections_lk(
                    self._prev_flow_gray, curr_gray, self.current_detections, frame.shape[:2]
                )

            self._detections_fresh = False
            self._prev_flow_gray = curr_gray
            self._render_fused_frame(frame, self.current_detections)
        else:
            self._display_raw_frame(frame)

    def _on_frame_ready(self, frame):
        """Bí danh tương thích ngược cho CameraWorker"""
        self._on_camera_frame_captured(frame)

    def _render_fused_frame(self, frame, detections):
        """Thực hiện Sensor Fusion và vẽ khung hình lên Camera View với độ mượt tối đa"""
        now = time.time()
        self._last_frame_render_t = now
        self.fps_counter += 1
        if now - self.last_fps_time >= 1.0:
            self.current_fps = self.fps_counter / (now - self.last_fps_time)
            self.fps_counter = 0
            self.last_fps_time = now
            self.fps_label.setText(f"FPS: {self.current_fps:.1f}")

        # Đánh giá tầm nhìn Camera (~5 Hz) để kích hoạt dự phòng Radar khi sương mù/mờ/tối
        mono_now = time.monotonic()
        if mono_now - getattr(self, "_last_vis_check_t", 0.0) >= 0.20:
            self._last_vis_check_t = mono_now
            self._cam_vis_state = assess_camera_visibility(frame)
        vis_state = self._cam_vis_state[0]
        camera_degraded = vis_state in ("FOG_BLUR", "LOW_LIGHT")

        last_rx = getattr(self, "_last_radar_rx_t", 0.0)
        radar_dt = (mono_now - last_rx) if last_rx > 0.0 else 0.0

        radar_for_fusion = self.smoothed_targets if self.smoothed_targets else self.current_targets
        fused_objects = self.fusion_engine.fuse(
            radar_targets=radar_for_fusion,
            detections=detections,
            frame_shape=frame.shape[:2],
            warn_dist_m=self.warn_dist,
            warn_ttc_s=self.warn_ttc,
            danger_dist_m=self.danger_dist,
            danger_ttc_s=self.danger_ttc,
            radar_dt_sec=radar_dt,
            now_ts=mono_now
        )
        self.current_fused_objects = fused_objects

        has_radar = bool(radar_for_fusion)
        has_rcs_assist = any(getattr(f, "sensor_mode", "") == "RCS_ASSIST" for f in fused_objects)
        self._refresh_fusion_mode_badge(
            camera_degraded=camera_degraded,
            has_radar=has_radar,
            has_rcs_assist=has_rcs_assist,
        )

        obs_count = len([f for f in fused_objects if f.is_associated or f.radar_target is not None or getattr(f, "sensor_mode", "") == "RCS_ASSIST"])
        if hasattr(self, 'obstacle_count_label'):
            self.obstacle_count_label.setText(f"Đối tượng trong vùng quét: {obs_count}")

        calib_on = bool(
            self._is_admin_session()
            and getattr(self, "check_calib_overlay", None)
            and self.check_calib_overlay.isChecked()
        )
        annotated = draw_fused_annotations(
            frame,
            fused_objects,
            selected_target_id=self.selected_target_id,
            camera_degraded=camera_degraded,
            calibration_overlay=calib_on
        )

        self._present_frame_to_view(annotated)

    def _on_detections_ready(self, detections, frame, latency_ms):
        """
        Cập nhật danh sách Bounding Box đã được DetectionTracker (Kalman + Hungarian) làm mượt từ DetectorWorker.
        """
        self.current_detections = detections
        self._detections_fresh = True
        # Fallback: nếu luồng gọi trực tiếp ngoài vòng phát 30 FPS hoặc đã quá 80ms chưa vẽ
        if time.time() - self._last_frame_render_t >= 0.08:
            self._render_fused_frame(frame, detections)

    def _present_frame_to_view(self, bgr_frame: np.ndarray) -> None:
        """Resize nhanh bằng OpenCV INTER_LINEAR trước khi chuyển sang QPixmap (tránh nghẽn CPU GUI)."""
        h, w = bgr_frame.shape[:2]
        vw = max(1, self.camera_view.width())
        vh = max(1, self.camera_view.height())
        scale = min(vw / max(1, w), vh / max(1, h))
        if 0.0 < scale < 0.98 or scale > 1.02:
            nw = max(1, int(round(w * scale)))
            nh = max(1, int(round(h * scale)))
            disp = cv2.resize(bgr_frame, (nw, nh), interpolation=cv2.INTER_LINEAR)
        else:
            disp = bgr_frame
        dh, dw, ch = disp.shape
        rgb_frame = cv2.cvtColor(disp, cv2.COLOR_BGR2RGB)
        qt_img = QImage(rgb_frame.data, dw, dh, ch * dw, QImage.Format.Format_RGB888)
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

