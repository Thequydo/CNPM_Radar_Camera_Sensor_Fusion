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
from simulation_player import SimulationPlayer
from detector_worker import DetectorWorker, Detection
from fusion_engine import FusionEngine, FusedObject, draw_fused_annotations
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

class AuditSettingsMixin:
    """Quản lý Nhật ký sự cố, Xuất báo cáo CSV/Excel và Lưu cấu hình hệ thống."""

    def _load_dynamic_settings(self):
        """Nạp các thông số ngưỡng an toàn và bù lệch cảm biến từ config.json (nguồn cấu hình duy nhất)"""
        cfg = config_manager.load()
        self.warn_dist = float(cfg.get("warn_distance_m", WARN_DISTANCE_M))
        self.warn_ttc = float(cfg.get("warn_ttc_sec", WARN_TTC_SEC))
        self.danger_dist = float(cfg.get("danger_distance_m", DANGER_DISTANCE_M))
        self.danger_ttc = float(cfg.get("danger_ttc_sec", DANGER_TTC_SEC))
        self.offset_x = float(cfg.get("offset_x_m", DEFAULT_OFFSET_X))
        self.offset_y = float(cfg.get("offset_y_m", DEFAULT_OFFSET_Y))
        self.yaw_offset_deg = float(cfg.get("yaw_offset_deg", 0.0))
        self.detect_all_obstacles = bool(cfg.get("detect_all_obstacles", True))
        self.keep_static_targets = bool(cfg.get("keep_static_targets", True))
        if hasattr(self, "radar_worker") and hasattr(self.radar_worker, "pipeline"):
            self.radar_worker.pipeline.reload_config()
        if hasattr(self, "lbl_calib_info"):
            self.lbl_calib_info.setText(
                "Đang giữ mục tiêu đứng yên. Các điểm nền đã lưu được bỏ qua."
                if self.keep_static_targets else f"Điểm nền đang áp dụng: {self._get_bg_points_count()} điểm.")
        self.show_radar_only_obstacles = bool(cfg.get("show_radar_only_obstacles", False))
        self.use_gpu = bool(cfg.get("use_gpu", True))
        self.depth_enabled = bool(cfg.get("depth_enabled", True))
        self.voice_alert_enabled = bool(cfg.get("voice_alert_enabled", True))

    # ================= 1. TRANG ĐĂNG NHẬP (LOGIN PAGE) =================
    def _create_severity_badge_widget(self, severity_str: str) -> QWidget:
        """Tạo widget huy hiệu (Badge) nền màu chữ trắng kèm icon cho cột Mức độ"""
        container = QWidget()
        layout = QHBoxLayout(container)
        layout.setContentsMargins(4, 2, 4, 2)
        layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        
        lbl = QLabel()
        lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        
        sev_lower = str(severity_str).lower()
        if "đỏ" in sev_lower or "nguy cơ" in sev_lower or "danger" in sev_lower or "báo động" in sev_lower:
            lbl.setText("🚨 Báo động")
            lbl.setStyleSheet("""
                background-color: #991B1B;
                color: #FFFFFF;
                font-weight: 700;
                font-size: 11px;
                border-radius: 4px;
                padding: 3px 8px;
            """)
        elif "cảnh báo" in sev_lower or "vàng" in sev_lower or "warn" in sev_lower:
            lbl.setText("⚠️ Cảnh báo")
            lbl.setStyleSheet("""
                background-color: #D97706;
                color: #FFFFFF;
                font-weight: 700;
                font-size: 11px;
                border-radius: 4px;
                padding: 3px 8px;
            """)
        else:
            lbl.setText("✅ An toàn")
            lbl.setStyleSheet("""
                background-color: #059669;
                color: #FFFFFF;
                font-weight: 700;
                font-size: 11px;
                border-radius: 4px;
                padding: 3px 8px;
            """)
        
        layout.addWidget(lbl)
        return container

    def _on_new_incident_saved(self, inc_dict: dict):
        """
        Nhận signal từ AsyncLogWorker khi đã lưu xong vào CSDL:
        Cập nhật ĐÚNG dòng mới (insertRow(0)), phân quyền hiển thị theo từng tài khoản.
        """
        # Multi-user isolation: Nếu tài khoản là operator, chỉ cập nhật sự cố do chính tài khoản tạo
        if hasattr(self, 'user_session') and self.user_session:
            curr_u = self.user_session.get('username')
            curr_role = self.user_session.get('role', 'operator')
            inc_user = inc_dict.get('username', '')
            if curr_role != 'admin' and inc_user and curr_u and inc_user != curr_u:
                return

        time_part = str(inc_dict.get("start_time", "")).split(" ")[-1]
        sev_txt = inc_dict.get("max_severity", "")
        sev_color = QColor("#E74C3C" if "Nguy cơ" in sev_txt else "#F39C12")

        closing_v = inc_dict.get("closing_speed_mps", 0.0)
        speed_raw = inc_dict.get("speed_kmh_raw", inc_dict.get("max_speed_kmh", 0.0))
        from config import format_operator_speed
        speed_display = format_operator_speed(speed_raw, closing_v)

        # 1. Cập nhật bảng Sự cố gần nhất trên Dashboard (hot_log_table) - 4 cột, tối đa 3 dòng
        self.hot_log_table.insertRow(0)
        
        dt_display = format_short_datetime(inc_dict.get('start_time', time_part))
        it_time = QTableWidgetItem(dt_display)
        it_time.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
        it_time.setToolTip(f"Thời gian: {inc_dict.get('start_time', dt_display)}")
        self.hot_log_table.setItem(0, 0, it_time)
        
        it_obj = QTableWidgetItem(str(inc_dict.get("object_type", "Chưa xác định")))
        it_obj.setTextAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        it_obj.setToolTip(f"Đối tượng: {inc_dict.get('object_type', 'Chưa xác định')}")
        self.hot_log_table.setItem(0, 1, it_obj)
        
        it_dist = QTableWidgetItem(f"{inc_dict.get('min_distance_m', 0.0):.1f} m")
        it_dist.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        it_dist.setToolTip(f"Khoảng cách gần nhất: {inc_dict.get('min_distance_m', 0.0):.2f} m")
        self.hot_log_table.setItem(0, 2, it_dist)
        
        self.hot_log_table.setCellWidget(0, 3, self._create_severity_badge_widget(sev_txt))
        if self.hot_log_table.rowCount() > 3:
            self.hot_log_table.removeRow(3)

        # 2. Cập nhật bảng Nhật ký sự cố (audit_table) - 8 cột có phân tách User
        self.audit_table.insertRow(0)
        u_name_display = inc_dict.get("username", "admin")
        rec_row = (
            inc_dict.get("id", ""),
            inc_dict.get("start_time", ""),
            inc_dict.get("end_time", ""),
            inc_dict.get("object_type", "Phương tiện"),
            inc_dict.get("min_distance_m", 0.0),
            inc_dict.get("max_speed_kmh", 0.0),
            inc_dict.get("min_ttc_sec", None),
            sev_txt,
            inc_dict.get("image_path", ""),
            inc_dict.get("notes", ""),
            closing_v,
            speed_raw,
            inc_dict.get("user_id", None),
            u_name_display,
        )
        if not isinstance(getattr(self, "audit_records", None), list):
            self.audit_records = list(getattr(self, "audit_records", []) or [])
        self.audit_records.insert(0, rec_row)

        a_id = QTableWidgetItem(f"#{inc_dict.get('id', '')}")
        a_id.setToolTip(f"Mã sự cố: #{inc_dict.get('id', '')}")
        self.audit_table.setItem(0, 0, a_id)

        a_u = QTableWidgetItem(f"👤 {u_name_display}")
        a_u.setToolTip(f"Tài khoản ghi nhận: {u_name_display}")
        a_u.setForeground(QColor("#38BDF8"))
        self.audit_table.setItem(0, 1, a_u)
        
        a_time = QTableWidgetItem(str(inc_dict.get("start_time", "")))
        a_time.setToolTip(f"Thời gian bắt đầu: {inc_dict.get('start_time', '')}")
        self.audit_table.setItem(0, 2, a_time)
        
        a_obj = QTableWidgetItem(str(inc_dict.get("object_type", "Phương tiện")))
        a_obj.setToolTip(f"Đối tượng: {inc_dict.get('object_type', 'Phương tiện')}")
        self.audit_table.setItem(0, 3, a_obj)
        
        a_dist = QTableWidgetItem(f"{inc_dict.get('min_distance_m', 0.0):.2f}")
        a_dist.setToolTip(f"Cự ly gần nhất: {inc_dict.get('min_distance_m', 0.0):.2f} m")
        self.audit_table.setItem(0, 4, a_dist)
        
        a_spd = QTableWidgetItem(speed_display)
        a_spd.setToolTip(f"Tốc độ: {speed_display}")
        self.audit_table.setItem(0, 5, a_spd)
        
        ttc_val = inc_dict.get("min_ttc_sec", None)
        ttc_str = f"{ttc_val:.2f}" if (ttc_val is not None and ttc_val > 0.0) else "Không lại gần"
        a_ttc = QTableWidgetItem(ttc_str)
        a_ttc.setToolTip(f"Thời gian va chạm (TTC): {ttc_str}")
        self.audit_table.setItem(0, 6, a_ttc)
        
        it_audit_sev = QTableWidgetItem(sev_txt)
        it_audit_sev.setToolTip(f"Mức độ: {sev_txt}")
        it_audit_sev.setForeground(sev_color)
        self.audit_table.setItem(0, 7, it_audit_sev)

        if self.audit_table.rowCount() > 100:
            self.audit_table.removeRow(100)
        if hasattr(self, "incident_stats_widget"):
            self.incident_stats_widget.update_from_records(self.audit_records)

    def _reset_audit_filters(self):
        if hasattr(self, "combo_user_filter"):
            self.combo_user_filter.blockSignals(True)
            self.combo_user_filter.setCurrentIndex(0)
            self.combo_user_filter.blockSignals(False)
        if hasattr(self, "combo_filter_sev"):
            self.combo_filter_sev.blockSignals(True)
            self.combo_filter_sev.setCurrentIndex(0)
            self.combo_filter_sev.blockSignals(False)
        if hasattr(self, "check_filter_date"):
            self.check_filter_date.blockSignals(True)
            self.check_filter_date.setChecked(False)
            self.check_filter_date.blockSignals(False)
        if hasattr(self, "txt_search"):
            self.txt_search.blockSignals(True)
            self.txt_search.clear()
            self.txt_search.blockSignals(False)
        self._refresh_incident_table()

    def _refresh_incident_table(self):
        raw_filter = self.combo_filter_sev.currentText() if hasattr(self, 'combo_filter_sev') else "Tất cả"
        if "Nguy cơ" in raw_filter or "ĐỎ" in raw_filter:
            sev_filter = "ĐỎ"
        elif "cảnh báo" in raw_filter or "VÀNG" in raw_filter:
            sev_filter = "VÀNG"
        else:
            sev_filter = "TẤT CẢ"

        search_txt = self.txt_search.text().strip() if hasattr(self, 'txt_search') else ""
        date_filter = ""
        if hasattr(self, 'check_filter_date') and self.check_filter_date.isChecked():
            date_filter = self.date_filter_edit.date().toString("yyyy-MM-dd")

        # Lọc theo người dùng (Mỗi tài khoản lưu trữ và xem sự cố của riêng mình)
        user_id_filter = None
        username_filter = None
        if hasattr(self, 'user_session') and self.user_session:
            cur_role = self.user_session.get('role', 'operator')
            if cur_role != 'admin':
                # Người vận hành chỉ xem sự cố của chính mình
                user_id_filter = self.user_session.get('id')
                username_filter = self.user_session.get('username')
            else:
                # Quản trị viên có thể xem tất cả hoặc lọc theo tài khoản chọn trên combo_user_filter
                if hasattr(self, 'combo_user_filter'):
                    sel_u = self.combo_user_filter.currentData()
                    if sel_u is not None:
                        user_id_filter = sel_u

        try:
            records = database.get_filtered_incidents(
                severity_filter=sev_filter, date_filter=date_filter, search_text=search_txt, limit=100,
                user_id=user_id_filter, username=username_filter
            )
        except Exception as e:
            print("Lỗi đọc incidents:", e)
            return

        records = list(records or [])
        self.audit_table.setRowCount(len(records))
        self.audit_records = records
        if hasattr(self, "incident_stats_widget"):
            self.incident_stats_widget.update_from_records(records)
        if not records and hasattr(self, "lbl_preview_img"):
            self.lbl_preview_img.clear()
            self.lbl_preview_img.setText("Không có sự cố phù hợp bộ lọc.")
            if hasattr(self, "btn_open_full_img"):
                self.btn_open_full_img.setEnabled(False)
        for row, r in enumerate(records):
            rec_id = r[0]
            s_time = r[1]
            e_time = r[2]
            obj_type = r[3]
            min_d = r[4]
            max_v = r[5]
            min_ttc = r[6]
            severity = r[7]
            img_path = r[8] if len(r) > 8 else ""
            notes = r[9] if len(r) > 9 else ""
            closing_v = r[10] if len(r) > 10 else None
            raw_v = r[11] if len(r) > 11 else max_v
            r_user = r[13] if len(r) > 13 and r[13] else (self.user_session.get('username', 'admin') if hasattr(self, 'user_session') else 'admin')
            
            from config import format_operator_speed
            speed_display = format_operator_speed(raw_v, closing_v)

            it_aid = QTableWidgetItem(f"#{rec_id}")
            it_aid.setToolTip(f"Mã sự cố: #{rec_id}")
            self.audit_table.setItem(row, 0, it_aid)

            it_auser = QTableWidgetItem(f"👤 {r_user}")
            it_auser.setToolTip(f"Tài khoản ghi nhận: {r_user}")
            it_auser.setForeground(QColor("#38BDF8"))
            self.audit_table.setItem(row, 1, it_auser)
            
            it_atime = QTableWidgetItem(str(s_time))
            it_atime.setToolTip(f"Thời gian: {s_time}")
            self.audit_table.setItem(row, 2, it_atime)
            
            it_aobj = QTableWidgetItem(str(obj_type))
            it_aobj.setToolTip(f"Đối tượng: {obj_type}")
            self.audit_table.setItem(row, 3, it_aobj)
            
            it_adist = QTableWidgetItem(f"{min_d:.2f}")
            it_adist.setToolTip(f"Cự ly gần nhất: {min_d:.2f} m")
            self.audit_table.setItem(row, 4, it_adist)
            
            it_aspd = QTableWidgetItem(speed_display)
            it_aspd.setToolTip(f"Tốc độ: {speed_display}")
            self.audit_table.setItem(row, 5, it_aspd)
            
            ttc_str = f"{min_ttc:.2f}" if (min_ttc is not None and min_ttc > 0.0) else "Không lại gần"
            it_attc = QTableWidgetItem(ttc_str)
            it_attc.setToolTip(f"Thời gian va chạm (TTC): {ttc_str}")
            self.audit_table.setItem(row, 6, it_attc)
            
            sev_item = QTableWidgetItem(str(severity))
            sev_item.setToolTip(f"Mức độ: {severity}")
            if "ĐỎ" in severity or "DANGER" in severity or "Nguy cơ" in severity:
                sev_item.setForeground(QColor("#E74C3C"))
            else:
                sev_item.setForeground(QColor("#F39C12"))
            self.audit_table.setItem(row, 7, sev_item)

        hot_recs = records[:3]
        self.hot_log_table.setRowCount(len(hot_recs))
        for row, r in enumerate(hot_recs):
            rec_id, s_time, e_time, obj_type, min_d, max_v, min_ttc, severity, img_path = r[:9]
            dt_display = format_short_datetime(s_time)
            
            it_htime = QTableWidgetItem(dt_display)
            it_htime.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            it_htime.setToolTip(f"Thời gian: {s_time}")
            self.hot_log_table.setItem(row, 0, it_htime)
            
            it_hobj = QTableWidgetItem(str(obj_type))
            it_hobj.setTextAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
            it_hobj.setToolTip(f"Đối tượng: {obj_type}")
            self.hot_log_table.setItem(row, 1, it_hobj)
            
            it_hdist = QTableWidgetItem(f"{min_d:.1f} m")
            it_hdist.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            it_hdist.setToolTip(f"Khoảng cách gần nhất: {min_d:.2f} m")
            self.hot_log_table.setItem(row, 2, it_hdist)
            
            self.hot_log_table.setCellWidget(row, 3, self._create_severity_badge_widget(severity))

    def _on_audit_selection_changed(self):
        selected_rows = self.audit_table.selectedItems()
        if not selected_rows:
            return
        row = self.audit_table.currentRow()
        if hasattr(self, 'audit_records') and 0 <= row < len(self.audit_records):
            rec = self.audit_records[row]
            img_path = rec[8] if len(rec) >= 9 else rec[7]
            if img_path and os.path.exists(img_path):
                pix = QPixmap(img_path)
                self.lbl_preview_img.setPixmap(pix.scaled(
                    self.lbl_preview_img.width(), self.lbl_preview_img.height(), 
                    Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation
                ))
                self.btn_open_full_img.setEnabled(True)
            else:
                self.lbl_preview_img.setText("Không có tệp ảnh cho sự cố này.")
                self.btn_open_full_img.setEnabled(False)

    def _on_audit_double_clicked(self, item):
        self._open_current_selected_dialog()

    def _open_current_selected_dialog(self):
        row = self.audit_table.currentRow()
        if hasattr(self, 'audit_records') and 0 <= row < len(self.audit_records):
            rec = self.audit_records[row]
            dlg = SnapshotViewerDialog(rec, self)
            dlg.exec()

    def _export_csv(self):
        """Xuất báo cáo sự cố ra Excel (.xlsx) hoặc CSV (utf-8-sig) - Giai đoạn 8"""
        default_name = f"Bao_Cao_Su_Co_Giao_Thong_{time.strftime('%Y%m%d_%H%M%S')}.xlsx"
        save_path, _ = QFileDialog.getSaveFileName(
            self, "Xuất Báo cáo Sự cố (Excel / CSV)", default_name,
            "Tệp Excel (*.xlsx);;Tệp CSV UTF-8 (*.csv)"
        )
        if not save_path:
            return

        raw_filter = self.combo_filter_sev.currentText() if hasattr(self, 'combo_filter_sev') else "Tất cả"
        if "Nguy cơ" in raw_filter or "ĐỎ" in raw_filter:
            sev_filter = "ĐỎ"
        elif "cảnh báo" in raw_filter or "VÀNG" in raw_filter:
            sev_filter = "VÀNG"
        else:
            sev_filter = "TẤT CẢ"

        search_txt = self.txt_search.text().strip() if hasattr(self, 'txt_search') else ""
        date_filter = ""
        if hasattr(self, 'check_filter_date') and self.check_filter_date.isChecked():
            date_filter = self.date_filter_edit.date().toString("yyyy-MM-dd")

        user_id_filter = None
        username_filter = None
        if hasattr(self, 'user_session') and self.user_session:
            cur_role = self.user_session.get('role', 'operator')
            if cur_role != 'admin':
                user_id_filter = self.user_session.get('id')
                username_filter = self.user_session.get('username')
            elif hasattr(self, 'combo_user_filter') and self.combo_user_filter.currentData() is not None:
                user_id_filter = self.combo_user_filter.currentData()

        count = database.export_incidents(
            save_path, severity_filter=sev_filter, date_filter=date_filter,
            user_id=user_id_filter, username=username_filter, search_text=search_txt
        )
        show_info_dialog(self, "Xuất Báo Cáo Thành Công", f"Đã xuất thành công {count} bản ghi sự cố vào tệp:<br><b>{save_path}</b>")

    def _reset_default_settings(self):
        """Khôi phục cấu hình hệ thống về mặc định chuẩn (Giai đoạn 5)"""
        if show_confirm_dialog(self, "Khôi phục Mặc định", "Bạn có chắc muốn khôi phục toàn bộ tham số về mặc định ban đầu?", "Khôi phục", "Hủy", is_danger=True):
            config_manager.reset_defaults()
            self._load_dynamic_settings()
            cfg = config_manager.data
            self.spin_cfg_warn_d.setValue(float(cfg.get("warn_distance_m", 3.5)))
            self.spin_cfg_warn_ttc.setValue(float(cfg.get("warn_ttc_sec", 3.0)))
            self.spin_cfg_danger_d.setValue(float(cfg.get("danger_distance_m", 1.8)))
            self.spin_cfg_danger_ttc.setValue(float(cfg.get("danger_ttc_sec", 1.8)))
            self.spin_cfg_hfov.setValue(float(cfg.get("camera_hfov_deg", 65.0)))
            self.spin_cfg_ox.setValue(float(cfg.get("offset_x_m", 0.0)))
            self.spin_cfg_oy.setValue(float(cfg.get("offset_y_m", 0.0)))
            if hasattr(self, "spin_cfg_yaw"):
                self.spin_cfg_yaw.setValue(float(cfg.get("yaw_offset_deg", 0.0)))
            self.check_cfg_invert_radar_x.setChecked(bool(cfg.get("invert_radar_x", True)))
            self.check_cfg_flip_cam.setChecked(bool(cfg.get("flip_camera_horizontal", False)))
            is_dbg = bool(cfg.get("debug_radar_mode", False))
            self.check_cfg_debug_radar.setChecked(is_dbg)
            if hasattr(self, "check_cfg_static"):
                self.check_cfg_static.setChecked(self.keep_static_targets)
            if hasattr(self, "check_cfg_all_obstacles"):
                self.check_cfg_all_obstacles.setChecked(bool(cfg.get("detect_all_obstacles", True)))
            if hasattr(self, "check_cfg_radar_only_obs"):
                self.check_cfg_radar_only_obs.setChecked(bool(cfg.get("show_radar_only_obstacles", False)))
            if hasattr(self, "check_cfg_depth"):
                self.check_cfg_depth.setChecked(bool(cfg.get("depth_enabled", True)))
            if hasattr(self, "check_cfg_voice"):
                self.check_cfg_voice.setChecked(bool(cfg.get("voice_alert_enabled", True)))
            if hasattr(self, "check_cfg_use_gpu"):
                self.check_cfg_use_gpu.setChecked(bool(cfg.get("use_gpu", True)))
            if hasattr(self, "combo_cfg_ai_model"):
                def_mp = str(cfg.get("detector_model_path", "models/yolov8m-worldv2.onnx"))
                self.combo_cfg_ai_model.setCurrentIndex(0 if "world" in def_mp.lower() else 1)
            if hasattr(self, "detector_worker"):
                self.detector_worker.set_model_path(str(cfg.get("detector_model_path", "models/yolov8m-worldv2.onnx")))
                self.detector_worker.set_detect_all_obstacles(bool(cfg.get("detect_all_obstacles", True)))
                self.detector_worker.set_use_gpu(bool(cfg.get("use_gpu", True)))
            if hasattr(self, "depth_worker"):
                self.depth_worker.set_enabled(bool(cfg.get("depth_enabled", True)))
                self.depth_worker.set_use_gpu(bool(cfg.get("use_gpu", True)))
            if hasattr(self, "sound_worker"):
                self.sound_worker.set_voice_enabled(bool(cfg.get("voice_alert_enabled", True)))
            if hasattr(self, "_refresh_ai_device_badge"):
                self._refresh_ai_device_badge()
            if hasattr(self, "radar_debug_group"):
                self.radar_debug_group.setVisible(is_dbg)
            show_info_dialog(self, "Thành công", "Đã khôi phục toàn bộ cài đặt về mặc định chuẩn.")

    def _save_admin_settings(self):
        """Lưu toàn diện cấu hình ngưỡng, quang học và cảm biến xuống config.json"""
        is_dbg = self.check_cfg_debug_radar.isChecked()
        detect_all = self.check_cfg_all_obstacles.isChecked() if hasattr(self, "check_cfg_all_obstacles") else bool(config_manager.get("detect_all_obstacles", True))
        show_radar_obs = self.check_cfg_radar_only_obs.isChecked() if hasattr(self, "check_cfg_radar_only_obs") else bool(config_manager.get("show_radar_only_obstacles", False))
        use_gpu = self.check_cfg_use_gpu.isChecked() if hasattr(self, "check_cfg_use_gpu") else bool(config_manager.get("use_gpu", True))
        depth_on = self.check_cfg_depth.isChecked() if hasattr(self, "check_cfg_depth") else bool(config_manager.get("depth_enabled", True))
        voice_on = self.check_cfg_voice.isChecked() if hasattr(self, "check_cfg_voice") else bool(config_manager.get("voice_alert_enabled", True))
        model_path = (
            str(self.combo_cfg_ai_model.currentData())
            if hasattr(self, "combo_cfg_ai_model") and self.combo_cfg_ai_model.currentData()
            else str(config_manager.get("detector_model_path", "models/yolov8m-worldv2.onnx"))
        )
        new_settings = {
            "warn_distance_m": self.spin_cfg_warn_d.value(),
            "warn_ttc_sec": self.spin_cfg_warn_ttc.value(),
            "danger_distance_m": self.spin_cfg_danger_d.value(),
            "danger_ttc_sec": self.spin_cfg_danger_ttc.value(),
            "camera_hfov_deg": self.spin_cfg_hfov.value(),
            "offset_x_m": self.spin_cfg_ox.value(),
            "offset_y_m": self.spin_cfg_oy.value(),
            "yaw_offset_deg": self.spin_cfg_yaw.value() if hasattr(self, "spin_cfg_yaw") else 0.0,
            "invert_radar_x": self.check_cfg_invert_radar_x.isChecked(),
            "flip_camera_horizontal": self.check_cfg_flip_cam.isChecked(),
            "debug_radar_mode": is_dbg,
            "detector_model_path": model_path,
            "detect_all_obstacles": detect_all,
            "keep_static_targets": self.check_cfg_static.isChecked(),
            "show_radar_only_obstacles": show_radar_obs,
            "use_gpu": use_gpu,
            "depth_enabled": depth_on,
            "voice_alert_enabled": voice_on,
        }
        config_manager.update(new_settings)
        self._load_dynamic_settings()
        if hasattr(self, "detector_worker"):
            self.detector_worker.set_model_path(model_path)
            self.detector_worker.set_detect_all_obstacles(detect_all)
            self.detector_worker.set_use_gpu(use_gpu)
        if hasattr(self, "depth_worker"):
            self.depth_worker.set_enabled(depth_on)
            self.depth_worker.set_use_gpu(use_gpu)
            if not depth_on:
                self.current_depth_map = None
        if hasattr(self, "sound_worker"):
            self.sound_worker.set_voice_enabled(voice_on)
        if hasattr(self, "_refresh_ai_device_badge"):
            self._refresh_ai_device_badge()
        if hasattr(self, "radar_debug_group"):
            self.radar_debug_group.setVisible(is_dbg)
        if hasattr(self, "fusion_engine"):
            self.fusion_engine.update_calibration(
                self.spin_cfg_hfov.value(),
                self.spin_cfg_ox.value(),
                self.spin_cfg_oy.value(),
                self.check_cfg_invert_radar_x.isChecked(),
                yaw_offset_deg=self.spin_cfg_yaw.value() if hasattr(self, "spin_cfg_yaw") else 0.0
            )
        if hasattr(self, "camera_worker"):
            self.camera_worker.set_flip(self.check_cfg_flip_cam.isChecked())
        if hasattr(self, "radar_canvas"):
            self.radar_canvas.set_invert_x(self.check_cfg_invert_radar_x.isChecked())
        if hasattr(self, "alert_state_machine"):
            self.alert_state_machine.reload_config()
        show_info_dialog(self, "Cập nhật Thành Công", "Đã lưu và áp dụng toàn bộ cấu hình mới vào config.json!")

