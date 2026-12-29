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
    LoginBackgroundWidget, TargetDetailDialog, IncidentStatsWidget
)

class DashboardTabsMixin:
    """Khởi tạo giao diện chính và 6 tab chức năng trên Dashboard."""

    def _build_dashboard_page(self, parent):
        main_layout = QVBoxLayout(parent)
        main_layout.setContentsMargins(16, 16, 16, 16)
        main_layout.setSpacing(16)

        # Header một hàng duy nhất: tên hệ thống | trạng thái | người dùng
        header_frame = QFrame()
        header_frame.setStyleSheet("background-color: #1E2329; border: 1px solid #2A313A; border-radius: 4px; padding: 4px 8px;")
        header_layout = QHBoxLayout(header_frame)
        header_layout.setContentsMargins(8, 4, 8, 4)
        header_layout.setSpacing(6)

        header_icon = QLabel()
        header_icon.setPixmap(create_radar_vector_icon(24))
        header_layout.addWidget(header_icon)

        title_label = QLabel("HỆ THỐNG GIÁM SÁT GIAO THÔNG AI")
        title_label.setFont(QFont("Segoe UI", 11, QFont.Weight.Bold))
        title_label.setStyleSheet("color: #E2E8F0; letter-spacing: 0.4px;")
        title_label.setToolTip("Hệ thống giám sát giao thông và cảnh báo va chạm thông minh (Radar 24GHz & Camera)")

        # Dải chip trạng thái kỹ thuật đồng nhất (chấm màu: xám = chờ/dừng, xanh = hoạt động, đỏ = lỗi)
        chip_style = (
            "background-color: #161A1F; border: 1px solid #2A313A; border-radius: 4px; "
            "padding: 3px 8px; font-size: 11px; font-weight: 600; color: #E2E8F0;"
        )

        self.radar_conn_label = QLabel("<font color='#64748B'>●</font> Radar: Chờ kết nối")
        self.radar_conn_label.setStyleSheet(chip_style)
        self.radar_conn_label.setToolTip("Trạng thái kết nối cảm biến Radar (UART)")

        self.cam_conn_label = QLabel("<font color='#64748B'>●</font> Camera: Đã dừng")
        self.cam_conn_label.setStyleSheet(chip_style)
        self.cam_conn_label.setToolTip("Trạng thái thiết bị Camera (USB/RTSP)")

        self.btn_mute = QPushButton("● Âm thanh: Bật")
        self.btn_mute.setFont(QFont("Segoe UI", 11))
        self.btn_mute.setStyleSheet(
            "background-color: #161A1F; border: 1px solid #2A313A; border-radius: 4px; "
            "padding: 3px 8px; font-size: 11px; font-weight: 600; color: #2ECC71;"
        )
        self.btn_mute.setToolTip("Bật / tắt âm thanh cảnh báo")
        self.btn_mute.clicked.connect(self._toggle_sound_mute)

        self.fps_label = QLabel("<font color='#94A3B8'>●</font> FPS: --")
        self.fps_label.setStyleSheet(chip_style)
        self.fps_label.setToolTip("Tốc độ khung hình xử lý thời gian thực")

        self.gpu_status_label = QLabel("<font color='#64748B'>●</font> AI: --")
        self.gpu_status_label.setStyleSheet(chip_style)
        self.gpu_status_label.setToolTip("Thiết bị chạy suy luận YOLOv8n (GPU DirectML/CUDA hoặc CPU)")

        self.obstacle_count_label = QLabel("<font color='#F59E0B'>●</font> Đối tượng: 0")
        self.obstacle_count_label.setStyleSheet(chip_style)
        self.obstacle_count_label.setToolTip("Số lượng đối tượng phát hiện trong vùng quét cảm biến")

        self.db_status_label = QLabel("<font color='#64748B'>●</font> CSDL: Đang kết nối...")
        self.db_status_label.setStyleSheet(chip_style)
        self.db_status_label.setToolTip("Trạng thái kết nối cơ sở dữ liệu (MySQL / SQLite)")

        # Menu tài khoản gom "Đổi mật khẩu", "Quản lý người dùng", "Đăng xuất"
        self.btn_account_menu = QPushButton("👤 User ▾")
        self.btn_account_menu.setStyleSheet("""
            QPushButton {
                background-color: #161A1F;
                color: #F1F5F9;
                border: 1px solid #2A313A;
                border-radius: 4px;
                padding: 4px 10px;
                font-size: 11px;
                font-weight: 600;
            }
            QPushButton:hover {
                background-color: #1E2329;
                border-color: #475569;
            }
            QPushButton::menu-indicator { image: none; }
        """)
        account_menu = QMenu(self)
        account_menu.setStyleSheet("""
            QMenu {
                background-color: #161A1F;
                color: #F1F5F9;
                border: 1px solid #2A313A;
                padding: 4px;
            }
            QMenu::item {
                padding: 6px 20px;
                border-radius: 3px;
                font-size: 11px;
            }
            QMenu::item:selected {
                background-color: #2B6CB0;
            }
        """)
        self.act_change_pwd = account_menu.addAction("Đổi mật khẩu", self._open_change_password)
        self.act_user_mgmt = account_menu.addAction("Quản lý người dùng", self._open_user_management)
        account_menu.addSeparator()
        self.act_logout = account_menu.addAction("Đăng xuất", self._handle_logout)
        self.btn_account_menu.setMenu(account_menu)

        # Các thuộc tính tương thích ngược cho kiểm thử & các hàm nội bộ (gắn parent=parent chống bung tab độc lập)
        self.user_badge = QLabel("", parent=parent)
        self.user_badge.setVisible(False)
        self.btn_user_mgmt = QPushButton("Quản lý người dùng", parent=parent)
        self.btn_user_mgmt.setVisible(False)
        self.btn_user_mgmt.clicked.connect(self._open_user_management)
        btn_change_pwd = QPushButton("Đổi mật khẩu", parent=parent)
        btn_change_pwd.setVisible(False)
        btn_change_pwd.clicked.connect(self._open_change_password)
        btn_logout = QPushButton("Đăng xuất", parent=parent)
        btn_logout.setVisible(False)
        btn_logout.clicked.connect(self._handle_logout)
        self.btn_change_pwd = btn_change_pwd
        self.btn_logout = btn_logout

        header_layout.addWidget(title_label)
        header_layout.addStretch()
        header_layout.addWidget(self.radar_conn_label)
        header_layout.addWidget(self.cam_conn_label)
        header_layout.addWidget(self.btn_mute)
        header_layout.addWidget(self.fps_label)
        header_layout.addWidget(self.gpu_status_label)
        header_layout.addWidget(self.obstacle_count_label)
        header_layout.addWidget(self.db_status_label)
        header_layout.addWidget(self.btn_account_menu)
        main_layout.addWidget(header_frame)

        # Tabs không emoji, chữ chuẩn tiếng Việt
        self.tabs = QTabWidget()

        # TAB 0: Giám sát trực tiếp
        self.tab_monitor = QWidget()
        self._build_monitor_content(self.tab_monitor)
        self.tabs.addTab(self.tab_monitor, "Giám sát trực tiếp")

        # TAB 1: Nhật ký sự cố
        self.tab_audit = QWidget()
        self._build_audit_content(self.tab_audit)
        self.tabs.addTab(self.tab_audit, "Nhật ký sự cố")

        # TAB 2: Thiết bị (Chỉ Quản trị viên)
        self.tab_device = QWidget()
        self._build_device_content(self.tab_device)
        self.tabs.addTab(self.tab_device, "Thiết bị")

        # Khởi tạo ngầm các widget chẩn đoán để giữ tương thích thuộc tính nội bộ, không gắn lên thanh Tab
        self.tab_diagnostics = QWidget()
        self._build_diagnostics_content(self.tab_diagnostics)

        # TAB 3: Mô phỏng (Chỉ Quản trị viên)
        self.tab_simulation = QWidget()
        self._build_simulation_content(self.tab_simulation)
        self.tabs.addTab(self.tab_simulation, "Mô phỏng")

        # TAB 4: Cấu hình an toàn (Chỉ Quản trị viên)
        self.tab_settings = QWidget()
        self._build_settings_content(self.tab_settings)
        self.tabs.addTab(self.tab_settings, "Cấu hình")

        main_layout.addWidget(self.tabs)

    def _build_monitor_content(self, parent_widget):
        layout = QVBoxLayout(parent_widget)
        layout.setContentsMargins(16, 12, 16, 12)
        layout.setSpacing(12)

        # 1. Băng thông báo Mô phỏng (ở đầu trang, chỉ hiện khi chạy Chế độ mô phỏng)
        self.sim_banner = QLabel("⚠ ĐANG CHẠY MÔ PHỎNG (DỮ LIỆU THỬ NGHIỆM)")
        self.sim_banner.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.sim_banner.setStyleSheet("""
            QLabel {
                background-color: #1F242D;
                color: #D9A441;
                font-size: 12px;
                font-weight: 600;
                padding: 5px 12px;
                border: 1px solid #2A313A;
                border-radius: 4px;
            }
        """)
        self.sim_banner.setVisible(False)
        layout.addWidget(self.sim_banner)

        # 2. Thanh trạng thái lớn (SRS: An toàn / Cảnh báo / Báo động kèm lý do)
        self.status_bar_frame = QFrame()
        self.status_bar_frame.setStyleSheet("background-color: #161A1F; border: 1px solid #2A313A; border-radius: 6px; padding: 4px 8px;")
        status_layout = QHBoxLayout(self.status_bar_frame)
        status_layout.setContentsMargins(12, 6, 12, 6)
        status_layout.setSpacing(14)

        lbl_status_title = QLabel("TRẠNG THÁI:")
        lbl_status_title.setStyleSheet("color: #94A3B8; font-size: 11px; font-weight: 700; letter-spacing: 0.5px;")
        status_layout.addWidget(lbl_status_title)

        self.status_banner = QLabel("CHƯA GIÁM SÁT")
        self.status_banner.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.status_banner.setMinimumWidth(130)
        self.status_banner.setStyleSheet("background-color: #334155; color: #94A3B8; border: 1px solid #475569; border-radius: 4px; padding: 5px 16px; font-weight: 800; font-size: 14px;")
        self.status_banner.setToolTip("Trạng thái: Hệ thống đang dừng - Chưa kích hoạt cảm biến")
        status_layout.addWidget(self.status_banner)

        self.status_reason_label = QLabel("Hệ thống đang dừng - Nhấn 'Bắt đầu giám sát' để kích hoạt cảm biến")
        self.status_reason_label.setStyleSheet("color: #E2E8F0; font-size: 13px; font-weight: 500;")
        status_layout.addWidget(self.status_reason_label, stretch=1)
        layout.addWidget(self.status_bar_frame)

        # 3. Dual view: Camera (Trái) & Bản đồ Radar (Phải)
        dual_view = QHBoxLayout()
        dual_view.setSpacing(16)

        # Cột Trái: Camera (Giữ đúng tỉ lệ, không viền thừa)
        self.cam_group = QGroupBox("Camera giám sát")
        cam_layout = QVBoxLayout(self.cam_group)
        cam_layout.setContentsMargins(4, 8, 4, 4)
        self.camera_view = QLabel()
        self.camera_view.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.camera_view.setMinimumSize(320, 200)
        self.camera_view.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.camera_view.setMouseTracking(True)
        self.camera_view.installEventFilter(self)
        self._set_camera_idle_placeholder()
        cam_layout.addWidget(self.camera_view)
        dual_view.addWidget(self.cam_group, stretch=5)

        # Cột Phải: Bản đồ radar
        radar_group = QGroupBox("Bản đồ radar")
        radar_layout = QVBoxLayout(radar_group)
        radar_layout.setContentsMargins(8, 8, 8, 8)
        self.radar_canvas = RadarCanvas()
        self.radar_canvas.target_clicked.connect(self._on_radar_target_clicked)
        radar_layout.addWidget(self.radar_canvas)
        dual_view.addWidget(radar_group, stretch=4)

        layout.addLayout(dual_view, stretch=7)

        # 4. Bottom Panel: Chỉ có 3 thành phần cho Người vận hành
        bottom_panel = QHBoxLayout()
        bottom_panel.setSpacing(16)

        # Panel 1: Điều khiển giám sát (Nút chính giãn đều + cụm kỹ thuật riêng cho Admin)
        ctrl_group = QGroupBox("Điều khiển giám sát")
        ctrl_group.setMinimumWidth(260)
        ctrl_layout = QVBoxLayout(ctrl_group)
        ctrl_layout.setContentsMargins(18, 14, 18, 14)
        ctrl_layout.setSpacing(10)

        ctrl_layout.addStretch(1)

        self.lbl_system_status = QLabel("Trạng thái: <font color='#94A3B8'><b>Đã dừng</b></font>")
        self.lbl_system_status.setStyleSheet("font-size: 13px; font-weight: 600;")
        self.lbl_system_status.setAlignment(Qt.AlignmentFlag.AlignCenter)
        ctrl_layout.addWidget(self.lbl_system_status)

        self.btn_monitor_toggle = QPushButton("Bắt đầu giám sát")
        self.btn_monitor_toggle.setMinimumHeight(46)
        self.btn_monitor_toggle.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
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
        self.btn_monitor_toggle.clicked.connect(self._toggle_monitoring)
        ctrl_layout.addWidget(self.btn_monitor_toggle)

        self.lbl_operator_hint = QLabel("Nhấn để kích hoạt Camera & Radar cảnh báo tự động")
        self.lbl_operator_hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_operator_hint.setWordWrap(True)
        self.lbl_operator_hint.setStyleSheet("color: #64748B; font-size: 11px;")
        ctrl_layout.addWidget(self.lbl_operator_hint)

        ctrl_layout.addStretch(1)


        # Nút ẩn duy trì tính tương thích ngược cho backend & test scripts
        self.btn_start = QPushButton("Bắt đầu")
        self.btn_start.setObjectName("btnSuccess")
        self.btn_start.setVisible(False)
        self.btn_start.clicked.connect(self._start_system)
        self.btn_stop = QPushButton("Tạm dừng")
        self.btn_stop.setObjectName("btnDanger")
        self.btn_stop.setVisible(False)
        self.btn_stop.clicked.connect(self._stop_system)
        ctrl_layout.addWidget(self.btn_start)
        ctrl_layout.addWidget(self.btn_stop)

        bottom_panel.addWidget(ctrl_group, stretch=3)

        # Panel 2: Thẻ Đối tượng gần nhất
        telemetry_group = QGroupBox("Đối tượng gần nhất")
        telemetry_group.setMinimumWidth(345)
        telemetry_layout = QVBoxLayout(telemetry_group)
        telemetry_layout.setContentsMargins(12, 12, 12, 12)
        telemetry_layout.setSpacing(6)
        telemetry_layout.setAlignment(Qt.AlignmentFlag.AlignTop)

        self.lbl_telemetry = QLabel()
        self.lbl_telemetry.setStyleSheet("color: #F1F5F9; padding: 2px;")
        self._update_telemetry_default()
        telemetry_layout.addWidget(self.lbl_telemetry)

        self.btn_detail = QPushButton("🔍 Xem chi tiết đối tượng")
        self.btn_detail.setStyleSheet("background-color: #262C36; color: #E2E8F0; border: 1px solid #334155; border-radius: 4px; padding: 6px 12px; font-size: 11px; font-weight: 600;")
        self.btn_detail.setToolTip("Xem cửa sổ thông số chi tiết của đối tượng")
        self.btn_detail.clicked.connect(self._open_selected_target_detail)
        telemetry_layout.addWidget(self.btn_detail)

        # Nút ẩn duy trì tương thích ngược
        self.btn_nearest = QPushButton("Đối tượng gần nhất")
        self.btn_nearest.setVisible(False)
        self.btn_nearest.clicked.connect(self._reset_selection_to_nearest)
        telemetry_layout.addWidget(self.btn_nearest)

        bottom_panel.addWidget(telemetry_group, stretch=4)

        # Panel 3: Sự cố gần đây (3 dòng, 4 cột, nút Xem tất cả)
        hot_log_group = QGroupBox("Sự cố gần đây")
        hot_log_group.setMinimumWidth(360)
        hot_log_layout = QVBoxLayout(hot_log_group)
        hot_log_layout.setContentsMargins(12, 12, 12, 12)
        hot_log_layout.setSpacing(6)
        hot_log_layout.setAlignment(Qt.AlignmentFlag.AlignTop)

        self.hot_log_table = QTableWidget(0, 4)
        self.hot_log_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.hot_log_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.hot_log_table.verticalHeader().setVisible(False)
        self.hot_log_table.setHorizontalHeaderLabels(["Ngày giờ", "Đối tượng", "Khoảng cách", "Mức độ"])
        hl_hdr = self.hot_log_table.horizontalHeader()
        hl_hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        self.hot_log_table.setColumnWidth(0, 110)
        hl_hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)          # Đối tượng co giãn
        hl_hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.Fixed)
        self.hot_log_table.setColumnWidth(2, 85)
        hl_hdr.setSectionResizeMode(3, QHeaderView.ResizeMode.Fixed)
        self.hot_log_table.setColumnWidth(3, 95)
        hl_hdr.setMinimumSectionSize(40)

        # Căn lề tiêu đề cột đồng nhất:
        self.hot_log_table.horizontalHeaderItem(0).setTextAlignment(Qt.AlignmentFlag.AlignCenter)
        self.hot_log_table.horizontalHeaderItem(1).setTextAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self.hot_log_table.horizontalHeaderItem(2).setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.hot_log_table.horizontalHeaderItem(3).setTextAlignment(Qt.AlignmentFlag.AlignCenter)

        self.hot_log_table.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.hot_log_table.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.hot_log_table.setFixedHeight(120)
        hot_log_layout.addWidget(self.hot_log_table)

        self.btn_view_all = QPushButton("Xem tất cả sự cố ➔")
        self.btn_view_all.setStyleSheet("padding: 5px 12px; font-size: 11px; background-color: #262C36; color: #E2E8F0; border: 1px solid #334155; border-radius: 4px;")
        self.btn_view_all.clicked.connect(lambda: self.tabs.setCurrentIndex(1))
        hot_log_layout.addWidget(self.btn_view_all)

        bottom_panel.addWidget(hot_log_group, stretch=4)
        layout.addLayout(bottom_panel, stretch=3)

    def _build_audit_content(self, parent_widget):
        layout = QVBoxLayout(parent_widget)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(16)

        filter_bar = QHBoxLayout()
        filter_bar.setSpacing(12)

        lbl_u = QLabel("Tài khoản:")
        lbl_u.setStyleSheet("color: #CBD5E1; font-weight: 600;")
        filter_bar.addWidget(lbl_u)
        self.combo_user_filter = QComboBox()
        self.combo_user_filter.addItem("Tất cả tài khoản", None)
        self.combo_user_filter.currentIndexChanged.connect(self._refresh_incident_table)
        filter_bar.addWidget(self.combo_user_filter)

        lbl_sev = QLabel("Mức độ:")
        lbl_sev.setStyleSheet("color: #CBD5E1; font-weight: 600;")
        filter_bar.addWidget(lbl_sev)
        self.combo_filter_sev = QComboBox()
        self.combo_filter_sev.addItems(["Tất cả", "Nguy cơ va chạm", "Có vật trong vùng cảnh báo"])
        self.combo_filter_sev.currentIndexChanged.connect(self._refresh_incident_table)
        filter_bar.addWidget(self.combo_filter_sev)

        self.check_filter_date = QCheckBox("Theo ngày:")
        self.check_filter_date.setStyleSheet("color: #CBD5E1; font-weight: 600;")
        self.check_filter_date.stateChanged.connect(self._refresh_incident_table)
        filter_bar.addWidget(self.check_filter_date)

        self.date_filter_edit = QDateEdit()
        self.date_filter_edit.setDate(QDate.currentDate())
        self.date_filter_edit.setCalendarPopup(True)
        self.date_filter_edit.setDisplayFormat("yyyy-MM-dd")
        self.date_filter_edit.setStyleSheet("background-color: #161A1F; color: #FFFFFF; border: 1px solid #2A313A; padding: 4px; border-radius: 4px;")
        self.date_filter_edit.dateChanged.connect(self._refresh_incident_table)
        filter_bar.addWidget(self.date_filter_edit)

        lbl_s = QLabel("Tìm kiếm:")
        lbl_s.setStyleSheet("color: #CBD5E1; font-weight: 600;")
        filter_bar.addWidget(lbl_s)
        self.txt_search = QLineEdit()
        self.txt_search.setPlaceholderText("Nhập mã sự cố, đối tượng, ghi chú hoặc thời gian...")
        self.txt_search.returnPressed.connect(self._refresh_incident_table)
        self._search_debounce_timer = QTimer(self)
        self._search_debounce_timer.setSingleShot(True)
        self._search_debounce_timer.setInterval(250)
        self._search_debounce_timer.timeout.connect(self._refresh_incident_table)
        self.txt_search.textChanged.connect(lambda _t: self._search_debounce_timer.start())
        filter_bar.addWidget(self.txt_search)

        btn_filter = QPushButton("Lọc dữ liệu")
        btn_filter.clicked.connect(self._refresh_incident_table)
        filter_bar.addWidget(btn_filter)

        btn_reset_filter = QPushButton("Xóa lọc")
        btn_reset_filter.clicked.connect(self._reset_audit_filters)
        filter_bar.addWidget(btn_reset_filter)

        filter_bar.addStretch()

        btn_export = QPushButton("Xuất báo cáo")
        btn_export.setStyleSheet("background-color: #2B6CB0; color: #FFFFFF; font-weight: 600; border: none; border-radius: 4px; padding: 6px 16px;")
        btn_export.clicked.connect(self._export_csv)
        filter_bar.addWidget(btn_export)

        layout.addLayout(filter_bar)

        # Biểu đồ thống kê nhanh sự cố theo loại đối tượng & khung giờ cao điểm
        self.incident_stats_widget = IncidentStatsWidget()
        layout.addWidget(self.incident_stats_widget)

        splitter = QSplitter(Qt.Orientation.Horizontal)

        self.audit_table = QTableWidget(0, 8)
        self.audit_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.audit_table.setHorizontalHeaderLabels([
            "ID", "Tài khoản", "Thời gian", "Đối tượng", "Cự ly (m)", "Tốc độ (km/h)", "TTC (s)", "Mức độ"
        ])
        a_hdr = self.audit_table.horizontalHeader()
        a_hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        a_hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        a_hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        a_hdr.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        a_hdr.setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        a_hdr.setSectionResizeMode(5, QHeaderView.ResizeMode.ResizeToContents)
        a_hdr.setSectionResizeMode(6, QHeaderView.ResizeMode.ResizeToContents)
        a_hdr.setSectionResizeMode(7, QHeaderView.ResizeMode.ResizeToContents)
        a_hdr.setMinimumSectionSize(45)
        self.audit_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.audit_table.verticalHeader().setVisible(False)
        self.audit_table.itemSelectionChanged.connect(self._on_audit_selection_changed)
        self.audit_table.itemDoubleClicked.connect(self._on_audit_double_clicked)
        splitter.addWidget(self.audit_table)

        preview_box = QGroupBox("Hình ảnh hiện trường")
        preview_layout = QVBoxLayout(preview_box)
        self.lbl_preview_img = QLabel("Chọn một dòng sự cố để xem ảnh")
        self.lbl_preview_img.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_preview_img.setStyleSheet("background-color: #161A1F; border: 1px solid #2A313A; border-radius: 4px; color: #94A3B8;")
        self.lbl_preview_img.setMinimumSize(200, 140)
        self.lbl_preview_img.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        preview_layout.addWidget(self.lbl_preview_img)
        
        self.btn_open_full_img = QPushButton("Xem ảnh phóng to")
        self.btn_open_full_img.setEnabled(False)
        self.btn_open_full_img.clicked.connect(self._open_current_selected_dialog)
        preview_layout.addWidget(self.btn_open_full_img)

        splitter.addWidget(preview_box)
        splitter.setSizes([750, 450])
        layout.addWidget(splitter)

    def _build_device_content(self, parent_widget):
        scroll = QScrollArea(parent_widget)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setStyleSheet("background-color: transparent;")

        content = QWidget()
        layout = QVBoxLayout(content)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(14)

        # 1. Cấu hình Cổng kết nối Radar
        grp_radar_conn = QGroupBox("Cổng kết nối Cảm biến Radar (HLK-LD2450)")
        gl_r = QGridLayout(grp_radar_conn)
        gl_r.setContentsMargins(12, 16, 12, 12)
        gl_r.setSpacing(10)

        lbl_port = QLabel("Cổng COM kết nối:")
        lbl_port.setStyleSheet("color: #CBD5E1;")
        gl_r.addWidget(lbl_port, 0, 0)
        self.combo_ports = QComboBox()
        self.combo_ports.setMinimumWidth(160)
        self._refresh_ports()
        gl_r.addWidget(self.combo_ports, 0, 1)

        self.btn_refresh_ports = QPushButton("Quét cổng COM")
        self.btn_refresh_ports.clicked.connect(self._refresh_ports)
        gl_r.addWidget(self.btn_refresh_ports, 0, 2)

        lbl_baud = QLabel("Tốc độ truyền (Baudrate):")
        lbl_baud.setStyleSheet("color: #CBD5E1;")
        gl_r.addWidget(lbl_baud, 1, 0)
        self.combo_baud = QComboBox()
        self.combo_baud.addItems(["256000", "115200", "9600"])
        gl_r.addWidget(self.combo_baud, 1, 1, 1, 2)
        layout.addWidget(grp_radar_conn)

        # 2. Cấu hình Nguồn hình ảnh Camera
        grp_cam_conn = QGroupBox("Nguồn hình ảnh Camera & Đồng bộ hướng")
        gl_c = QGridLayout(grp_cam_conn)
        gl_c.setContentsMargins(12, 16, 12, 12)
        gl_c.setSpacing(10)

        lbl_cam = QLabel("Nguồn hình ảnh:")
        lbl_cam.setStyleSheet("color: #CBD5E1;")
        gl_c.addWidget(lbl_cam, 0, 0)
        self.combo_camera = QComboBox()
        self.combo_camera.setMinimumWidth(160)
        self._refresh_cameras()
        gl_c.addWidget(self.combo_camera, 0, 1)

        self.btn_refresh_cams = QPushButton("Quét camera")
        self.btn_refresh_cams.clicked.connect(self._refresh_cameras)
        gl_c.addWidget(self.btn_refresh_cams, 0, 2)

        self.check_invert_x = QCheckBox("Lật ngang hình ảnh Radar (Đồng bộ hướng quan sát)")
        self.check_invert_x.setChecked(True)
        self.check_invert_x.setToolTip("Lật ngang để góc nhìn Radar và Camera đồng bộ hướng Trái/Phải")
        self.check_invert_x.stateChanged.connect(self._toggle_invert_x)
        gl_c.addWidget(self.check_invert_x, 1, 0, 1, 3)
        layout.addWidget(grp_cam_conn)

        # 3. Hiệu chuẩn quang học & bù lệch không gian cảm biến
        grp_calib = QGroupBox("Hiệu chuẩn quang học & Bù lệch không gian cảm biến")
        gl_cal = QGridLayout(grp_calib)
        gl_cal.setContentsMargins(12, 16, 12, 12)
        gl_cal.setSpacing(10)

        cfg = config_manager.get_all() if hasattr(config_manager, 'get_all') else config_manager.data
        curr_hfov = float(cfg.get("camera_hfov_deg", 65.0))
        gl_cal.addWidget(QLabel("Góc mở ngang Camera HFOV (°):"), 0, 0)
        self.spin_cfg_hfov = QDoubleSpinBox()
        self.spin_cfg_hfov.setRange(40.0, 120.0)
        self.spin_cfg_hfov.setSingleStep(1.0)
        self.spin_cfg_hfov.setValue(curr_hfov)
        self.slider_cfg_hfov = QSlider(Qt.Orientation.Horizontal)
        self.slider_cfg_hfov.setRange(40, 120)
        self.slider_cfg_hfov.setValue(int(curr_hfov))
        self.slider_cfg_hfov.valueChanged.connect(lambda v: self.spin_cfg_hfov.setValue(float(v)))
        self.spin_cfg_hfov.valueChanged.connect(lambda v: self.slider_cfg_hfov.setValue(int(v)))
        gl_cal.addWidget(self.slider_cfg_hfov, 0, 1)
        gl_cal.addWidget(self.spin_cfg_hfov, 0, 2)

        gl_cal.addWidget(QLabel("Bù lệch ngang Offset X (m):"), 1, 0)
        self.spin_cfg_ox = QDoubleSpinBox()
        self.spin_cfg_ox.setRange(-1.0, 1.0)
        self.spin_cfg_ox.setSingleStep(0.05)
        self.spin_cfg_ox.setValue(self.offset_x)
        self.slider_cfg_ox = QSlider(Qt.Orientation.Horizontal)
        self.slider_cfg_ox.setRange(-100, 100)
        self.slider_cfg_ox.setValue(int(self.offset_x * 100))
        self.slider_cfg_ox.valueChanged.connect(lambda v: self.spin_cfg_ox.setValue(v / 100.0))
        self.spin_cfg_ox.valueChanged.connect(lambda v: self.slider_cfg_ox.setValue(int(v * 100)))
        gl_cal.addWidget(self.slider_cfg_ox, 1, 1)
        gl_cal.addWidget(self.spin_cfg_ox, 1, 2)

        gl_cal.addWidget(QLabel("Bù lệch dọc Offset Y (m):"), 2, 0)
        self.spin_cfg_oy = QDoubleSpinBox()
        self.spin_cfg_oy.setRange(-1.0, 1.0)
        self.spin_cfg_oy.setSingleStep(0.05)
        self.spin_cfg_oy.setValue(self.offset_y)
        self.slider_cfg_oy = QSlider(Qt.Orientation.Horizontal)
        self.slider_cfg_oy.setRange(-100, 100)
        self.slider_cfg_oy.setValue(int(self.offset_y * 100))
        self.slider_cfg_oy.valueChanged.connect(lambda v: self.spin_cfg_oy.setValue(v / 100.0))
        self.spin_cfg_oy.valueChanged.connect(lambda v: self.slider_cfg_oy.setValue(int(v * 100)))
        gl_cal.addWidget(self.slider_cfg_oy, 2, 1)
        gl_cal.addWidget(self.spin_cfg_oy, 2, 2)

        curr_yaw = float(cfg.get("yaw_offset_deg", 0.0))
        gl_cal.addWidget(QLabel("Bù lệch góc xoay Yaw (°):"), 3, 0)
        self.spin_cfg_yaw = QDoubleSpinBox()
        self.spin_cfg_yaw.setRange(-15.0, 15.0)
        self.spin_cfg_yaw.setSingleStep(0.5)
        self.spin_cfg_yaw.setValue(curr_yaw)
        self.slider_cfg_yaw = QSlider(Qt.Orientation.Horizontal)
        self.slider_cfg_yaw.setRange(-150, 150)
        self.slider_cfg_yaw.setValue(int(round(curr_yaw * 10)))
        self.slider_cfg_yaw.valueChanged.connect(lambda v: self.spin_cfg_yaw.setValue(v / 10.0))
        self.spin_cfg_yaw.valueChanged.connect(lambda v: self.slider_cfg_yaw.setValue(int(round(v * 10))))
        gl_cal.addWidget(self.slider_cfg_yaw, 3, 1)
        gl_cal.addWidget(self.spin_cfg_yaw, 3, 2)

        self.check_cfg_invert_radar_x = QCheckBox("Lật ngang hình ảnh Radar (Invert Radar X)")
        self.check_cfg_invert_radar_x.setChecked(bool(cfg.get("invert_radar_x", True)))
        gl_cal.addWidget(self.check_cfg_invert_radar_x, 4, 0, 1, 2)

        self.check_cfg_flip_cam = QCheckBox("Lật ngang hình ảnh Camera (Flip Camera Horizontal)")
        self.check_cfg_flip_cam.setChecked(bool(cfg.get("flip_camera_horizontal", False)))
        gl_cal.addWidget(self.check_cfg_flip_cam, 4, 2)
        layout.addWidget(grp_calib)

        # Hàng nút lưu cấu hình
        row_act = QHBoxLayout()
        row_act.addStretch()
        btn_save = QPushButton("Lưu cấu hình thiết bị")
        btn_save.setStyleSheet("padding: 8px 20px; font-weight: 700; background-color: #10B981; color: #FFFFFF; border: 1px solid #059669; border-radius: 4px;")
        btn_save.clicked.connect(self._save_admin_settings)
        row_act.addWidget(btn_save)
        layout.addLayout(row_act)
        layout.addStretch()

        outer = QVBoxLayout(parent_widget)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(scroll)
        scroll.setWidget(content)

    def _build_diagnostics_content(self, parent_widget):
        scroll = QScrollArea(parent_widget)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setStyleSheet("background-color: transparent;")

        content = QWidget()
        layout = QVBoxLayout(content)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(14)

        # 1. Bảng Gỡ lỗi Radar (Đối tượng thô 1..3)
        self.radar_debug_group = QGroupBox("Chẩn đoán & Gỡ lỗi Radar (Đối tượng thô 1..3)")
        dbg_layout = QVBoxLayout(self.radar_debug_group)
        dbg_layout.setContentsMargins(12, 16, 12, 12)
        dbg_layout.setSpacing(10)

        cfg = config_manager.get_all() if hasattr(config_manager, 'get_all') else config_manager.data
        self.check_cfg_debug_radar = QCheckBox("Bật chế độ gỡ lỗi Radar (Cập nhật bảng 3 đối tượng thô và trạng thái lọc)")
        self.check_cfg_debug_radar.setChecked(bool(cfg.get("debug_radar_mode", True)))
        dbg_layout.addWidget(self.check_cfg_debug_radar)

        self.radar_debug_table = QTableWidget(3, 5)
        self.radar_debug_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.radar_debug_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.radar_debug_table.setHorizontalHeaderLabels(["Đối tượng", "X (m)", "Y (m)", "V (km/h)", "Trạng thái"])
        rd_hdr = self.radar_debug_table.horizontalHeader()
        rd_hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        self.radar_debug_table.setColumnWidth(0, 100)
        rd_hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.Fixed)
        self.radar_debug_table.setColumnWidth(1, 80)
        rd_hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.Fixed)
        self.radar_debug_table.setColumnWidth(2, 80)
        rd_hdr.setSectionResizeMode(3, QHeaderView.ResizeMode.Fixed)
        self.radar_debug_table.setColumnWidth(3, 100)
        rd_hdr.setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        rd_hdr.setMinimumSectionSize(50)
        self.radar_debug_table.verticalHeader().setVisible(False)
        for r_idx in range(3):
            self.radar_debug_table.setItem(r_idx, 0, QTableWidgetItem(f"Đối tượng {r_idx+1}"))
            self.radar_debug_table.setItem(r_idx, 1, QTableWidgetItem("--"))
            self.radar_debug_table.setItem(r_idx, 2, QTableWidgetItem("--"))
            self.radar_debug_table.setItem(r_idx, 3, QTableWidgetItem("--"))
            self.radar_debug_table.setItem(r_idx, 4, QTableWidgetItem("trống"))
        dbg_layout.addWidget(self.radar_debug_table)
        layout.addWidget(self.radar_debug_group)

        # 2. Hiệu chuẩn Lọc nền tĩnh Radar
        grp_bg = QGroupBox("Hiệu chuẩn Lọc nền tĩnh Radar (Background Calibration)")
        gl_bg = QVBoxLayout(grp_bg)
        gl_bg.setContentsMargins(12, 16, 12, 12)
        gl_bg.setSpacing(10)

        lbl_bg_desc = QLabel(
            "Hệ thống sẽ thu thập các đối tượng đứng yên liên tục trong 5 giây (cột mốc, bờ tường, biển báo)<br>"
            "và loại bỏ chúng khỏi cảnh báo va chạm động để giảm thiểu báo động giả."
        )
        lbl_bg_desc.setStyleSheet("color: #94A3B8; font-size: 12px;")
        gl_bg.addWidget(lbl_bg_desc)

        calib_ctrl_row = QHBoxLayout()
        self.btn_calib_bg = QPushButton("Bắt đầu hiệu chuẩn nền (5 giây)")
        self.btn_calib_bg.clicked.connect(self._start_bg_calibration)
        calib_ctrl_row.addWidget(self.btn_calib_bg)

        self.btn_clear_bg = QPushButton("Xóa dữ liệu nền")
        self.btn_clear_bg.clicked.connect(self._clear_background)
        calib_ctrl_row.addWidget(self.btn_clear_bg)
        calib_ctrl_row.addStretch()
        gl_bg.addLayout(calib_ctrl_row)

        self.calib_prog_bar = QProgressBar()
        self.calib_prog_bar.setRange(0, 100)
        self.calib_prog_bar.setValue(0)
        gl_bg.addWidget(self.calib_prog_bar)

        bg_pts_count = self._get_bg_points_count()
        bg_info_txt = (
            f"Điểm nền đang áp dụng: {bg_pts_count} điểm (từ background.json)."
            if bg_pts_count > 0
            else "Điểm nền đang áp dụng: 0 điểm (không lọc nền tĩnh; hãy hiệu chuẩn khi khu vực quan sát trống)."
        )
        if config_manager.get("keep_static_targets", True):
            bg_info_txt = "Đang giữ mục tiêu đứng yên. Các điểm nền đã lưu được bỏ qua."
        self.lbl_calib_info = QLabel(bg_info_txt)
        self.lbl_calib_info.setStyleSheet("color: #94A3B8; font-size: 12px; font-style: italic;")
        gl_bg.addWidget(self.lbl_calib_info)
        layout.addWidget(grp_bg)

        # 3. Thông số xử lý & chẩn đoán hiệu năng AI
        grp_perf = QGroupBox("Thời gian xử lý & Hiệu năng nhận diện AI")
        perf_layout = QVBoxLayout(grp_perf)
        perf_layout.setContentsMargins(12, 16, 12, 12)
        self.lbl_perf_diag = QLabel(
            "• Nhận diện bằng mô hình YOLO đã chọn trong cài đặt<br>"
            "• Độ sâu tương đối hỗ trợ phát hiện vùng vật cản chưa rõ loại<br>"
            "• Thuật toán theo vết: DetectionTracker (Kalman Filter + Hungarian Algorithm)<br>"
            "• Ghép cặp Radar–Camera: Chiếu phối cảnh lỗ kim + Mahalanobis + Hungarian 1-1 + Vật cản Radar độc lập"
        )
        self.lbl_perf_diag.setStyleSheet("color: #CBD5E1; font-size: 12px; line-height: 1.6;")
        perf_layout.addWidget(self.lbl_perf_diag)
        layout.addWidget(grp_perf)
        layout.addStretch()

        outer = QVBoxLayout(parent_widget)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(scroll)
        scroll.setWidget(content)

    def _build_simulation_content(self, parent_widget):
        scroll = QScrollArea(parent_widget)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setStyleSheet("background-color: transparent;")

        content = QWidget()
        layout = QVBoxLayout(content)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(14)

        # Group Mô phỏng
        grp_sim = QGroupBox("Chế độ Mô phỏng Kiểm thử (Offline Simulation)")
        sim_layout = QVBoxLayout(grp_sim)
        sim_layout.setContentsMargins(12, 16, 12, 12)
        sim_layout.setSpacing(12)

        self.check_sim = QCheckBox("Kích hoạt Chế độ Mô phỏng (Dữ liệu ngoại tuyến thay cho cảm biến thật)")
        self.check_sim.setChecked(False)
        self.check_sim.setStyleSheet("font-size: 13px; font-weight: 600; color: #FCD34D;")
        self.check_sim.stateChanged.connect(self._toggle_simulation_mode)
        sim_layout.addWidget(self.check_sim)

        self.sim_controls_box = QWidget()
        sim_box_layout = QGridLayout(self.sim_controls_box)
        sim_box_layout.setContentsMargins(0, 6, 0, 6)
        sim_box_layout.setSpacing(10)

        lbl_sim = QLabel("Kịch bản video kiểm thử:")
        lbl_sim.setStyleSheet("color: #CBD5E1;")
        sim_box_layout.addWidget(lbl_sim, 0, 0)

        self.combo_sim_scenario = QComboBox()
        self.combo_sim_scenario.setMinimumWidth(260)
        sim_box_layout.addWidget(self.combo_sim_scenario, 0, 1)

        self.btn_browse_sim = QPushButton("Chọn video khác...")
        self.btn_browse_sim.clicked.connect(self._browse_sim_video)
        sim_box_layout.addWidget(self.btn_browse_sim, 0, 2)

        self.check_sim_jump = QCheckBox("Vào trước sự cố (-5s) để demo nhanh cảnh báo va chạm")
        self.check_sim_jump.setChecked(True)
        self.check_sim_jump.setToolTip("Tự động tua đến trước mốc cảnh báo 5 giây đối với video có sự cố")
        sim_box_layout.addWidget(self.check_sim_jump, 1, 0, 1, 3)

        self.check_sim_fog = QCheckBox("Giả lập sương mù / mờ ống kính (Kiểm thử dự phòng Radar khi Camera suy giảm)")
        self.check_sim_fog.setChecked(False)
        self.check_sim_fog.setToolTip("Làm mờ và phủ sương khung hình camera để kiểm chứng chế độ ưu tiên Radar dự phòng")
        sim_box_layout.addWidget(self.check_sim_fog, 2, 0, 1, 3)

        self._refresh_sim_scenarios()
        self.sim_controls_box.setEnabled(False)
        sim_layout.addWidget(self.sim_controls_box)

        lbl_sim_desc = QLabel(
            "Chế độ mô phỏng cho phép phát lại video hiện trường kết hợp tập dữ liệu CSV của Radar<br>"
            "đã được ghi đồng bộ thời gian thực để kiểm tra tính năng phát hiện, cảnh báo và nhật ký."
        )
        lbl_sim_desc.setStyleSheet("color: #94A3B8; font-size: 12px; line-height: 1.5;")
        sim_layout.addWidget(lbl_sim_desc)
        layout.addWidget(grp_sim)
        layout.addStretch()

        outer = QVBoxLayout(parent_widget)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(scroll)
        scroll.setWidget(content)

    def _build_settings_content(self, parent_widget):
        scroll = QScrollArea(parent_widget)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setStyleSheet("background-color: transparent;")

        content = QWidget()
        layout = QVBoxLayout(content)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(14)

        # Màn hình khóa khi là Operator (Phân quyền RBAC)
        self.tab_settings_locked = QFrame()
        self.tab_settings_locked.setStyleSheet("background-color: #1E2329; border: 1px solid #E74C3C; border-radius: 4px; padding: 32px;")
        l_layout = QVBoxLayout(self.tab_settings_locked)
        lbl_lock = QLabel("Truy cập bị giới hạn")
        lbl_lock.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lbl_lock.setFont(QFont("Segoe UI", 20, QFont.Weight.Bold))
        lbl_lock.setStyleSheet("color: #E74C3C;")
        lbl_desc = QLabel(
            "Tài khoản hiện tại có vai trò <b>User</b>.<br>"
            "Chỉ Quản trị viên mới có quyền thay đổi ngưỡng cảnh báo và tham số hiệu chuẩn phần cứng.<br><br>"
            "<i>Vui lòng đăng xuất và đăng nhập tài khoản Quản trị viên để thực hiện cấu hình.</i>"
        )
        lbl_desc.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lbl_desc.setStyleSheet("color: #94A3B8; font-size: 12px; line-height: 1.6;")
        l_layout.addWidget(lbl_lock)
        l_layout.addWidget(lbl_desc)
        layout.addWidget(self.tab_settings_locked)

        # Màn hình Admin
        self.tab_settings_admin = QWidget()
        a_layout = QVBoxLayout(self.tab_settings_admin)
        a_layout.setContentsMargins(0, 0, 0, 0)
        a_layout.setSpacing(14)

        grp_th = QGroupBox("Ngưỡng đánh giá an toàn & Thời gian va chạm (TTC)")
        gl_th = QGridLayout(grp_th)
        gl_th.setContentsMargins(12, 16, 12, 12)
        gl_th.setSpacing(10)

        gl_th.addWidget(QLabel("Khoảng cách cảnh báo vàng (m):"), 0, 0)
        self.spin_cfg_warn_d = QDoubleSpinBox()
        self.spin_cfg_warn_d.setRange(0.5, 6.0)
        self.spin_cfg_warn_d.setSingleStep(0.1)
        self.spin_cfg_warn_d.setValue(self.warn_dist)
        gl_th.addWidget(self.spin_cfg_warn_d, 0, 1)

        gl_th.addWidget(QLabel("Thời gian va chạm TTC vàng (s):"), 0, 2)
        self.spin_cfg_warn_ttc = QDoubleSpinBox()
        self.spin_cfg_warn_ttc.setRange(0.5, 10.0)
        self.spin_cfg_warn_ttc.setSingleStep(0.1)
        self.spin_cfg_warn_ttc.setValue(self.warn_ttc)
        gl_th.addWidget(self.spin_cfg_warn_ttc, 0, 3)

        gl_th.addWidget(QLabel("Khoảng cách nguy cơ đỏ (m):"), 1, 0)
        self.spin_cfg_danger_d = QDoubleSpinBox()
        self.spin_cfg_danger_d.setRange(0.3, 4.0)
        self.spin_cfg_danger_d.setSingleStep(0.1)
        self.spin_cfg_danger_d.setValue(self.danger_dist)
        gl_th.addWidget(self.spin_cfg_danger_d, 1, 1)

        gl_th.addWidget(QLabel("Thời gian va chạm TTC đỏ (s):"), 1, 2)
        self.spin_cfg_danger_ttc = QDoubleSpinBox()
        self.spin_cfg_danger_ttc.setRange(0.3, 5.0)
        self.spin_cfg_danger_ttc.setSingleStep(0.1)
        self.spin_cfg_danger_ttc.setValue(self.danger_ttc)
        gl_th.addWidget(self.spin_cfg_danger_ttc, 1, 3)
        a_layout.addWidget(grp_th)

        # Nhóm cấu hình mô hình nhận diện AI & Cảnh báo giọng nói
        grp_obs = QGroupBox("Mô hình nhận diện AI (GPU) & Cảnh báo thông minh")
        obs_layout = QVBoxLayout(grp_obs)
        obs_layout.setContentsMargins(12, 16, 12, 12)
        obs_layout.setSpacing(8)
        cfg_obs = config_manager.get_all() if hasattr(config_manager, 'get_all') else config_manager.data

        model_row = QHBoxLayout()
        model_row.addWidget(QLabel("Mô hình nhận diện AI:"))
        self.combo_cfg_ai_model = QComboBox()
        self.combo_cfg_ai_model.addItem(
            "YOLO-World v2 Medium (Mở rộng 30 lớp: Người, Xe, Cột điện, Cây cối, Cái bút, Cặp sách...)",
            "models/yolov8m-worldv2.onnx",
        )
        self.combo_cfg_ai_model.addItem(
            "YOLOv8n Chuẩn (80 lớp COCO cơ bản, siêu nhẹ)",
            "models/yolov8n.onnx",
        )
        cur_mpath = str(cfg_obs.get("detector_model_path", "models/yolov8m-worldv2.onnx"))
        self.combo_cfg_ai_model.setCurrentIndex(0 if "world" in cur_mpath.lower() else 1)
        model_row.addWidget(self.combo_cfg_ai_model, stretch=1)
        obs_layout.addLayout(model_row)

        self.check_cfg_all_obstacles = QCheckBox(
            "Mở rộng nhận diện vật cản toàn diện (Cột điện, cây cối, cặp sách, cái bút, biển báo, trụ cứu hỏa, động vật...)"
        )
        self.check_cfg_all_obstacles.setChecked(bool(cfg_obs.get("detect_all_obstacles", True)))
        obs_layout.addWidget(self.check_cfg_all_obstacles)
        self.check_cfg_static = QCheckBox("Giữ mục tiêu đứng yên (bỏ qua bộ lọc nền radar)")
        self.check_cfg_static.setChecked(bool(cfg_obs.get("keep_static_targets", True)))
        self.check_cfg_static.setToolTip(
            "Giữ cả người đứng yên. Bật nhận diện mở rộng và độ sâu để tìm thêm vật chưa rõ loại.")
        obs_layout.addWidget(self.check_cfg_static)

        self.check_cfg_radar_only_obs = QCheckBox(
            "Hiển thị vật cản Radar độc lập khi Camera không thấy (tắt để chạy chế độ Camera-first chống nhiễu)"
        )
        self.check_cfg_radar_only_obs.setChecked(bool(cfg_obs.get("show_radar_only_obstacles", False)))
        obs_layout.addWidget(self.check_cfg_radar_only_obs)

        self.check_cfg_depth = QCheckBox(
            "Dùng Depth Anything V2 phân biệt vật trước – vật sau (chỉ xếp thứ tự gần–xa, không bịa số mét)"
        )
        self.check_cfg_depth.setChecked(bool(cfg_obs.get("depth_enabled", True)))
        obs_layout.addWidget(self.check_cfg_depth)

        self.check_cfg_voice = QCheckBox(
            "Phát giọng nói tiếng Việt cảnh báo chỉ hướng (bên Trái / phía Trước / bên Phải) khi có nguy cơ va chạm"
        )
        self.check_cfg_voice.setChecked(bool(cfg_obs.get("voice_alert_enabled", True)))
        obs_layout.addWidget(self.check_cfg_voice)

        self.check_cfg_use_gpu = QCheckBox(
            "Tăng tốc suy luận AI bằng GPU rời (DirectML / CUDA — tận dụng tối đa RTX 4060)"
        )
        self.check_cfg_use_gpu.setChecked(bool(cfg_obs.get("use_gpu", True)))
        obs_layout.addWidget(self.check_cfg_use_gpu)
        a_layout.addWidget(grp_obs)

        btn_action_row = QHBoxLayout()
        btn_action_row.setSpacing(12)
        btn_action_row.addStretch()

        self.btn_reset_cfg = QPushButton("Khôi phục mặc định")
        self.btn_reset_cfg.setStyleSheet("padding: 8px 16px; font-weight: 600; background-color: #2A313A; color: #CBD5E1; border: 1px solid #3E4856; border-radius: 4px;")
        self.btn_reset_cfg.clicked.connect(self._reset_default_settings)
        btn_action_row.addWidget(self.btn_reset_cfg)

        self.btn_save_cfg = QPushButton("Lưu cấu hình an toàn")
        self.btn_save_cfg.setStyleSheet("padding: 8px 20px; font-weight: 700; background-color: #10B981; color: #FFFFFF; border: 1px solid #059669; border-radius: 4px;")
        self.btn_save_cfg.clicked.connect(self._save_admin_settings)
        btn_action_row.addWidget(self.btn_save_cfg)

        a_layout.addLayout(btn_action_row)
        a_layout.addStretch()

        layout.addWidget(self.tab_settings_admin)

        outer = QVBoxLayout(parent_widget)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(scroll)
        scroll.setWidget(content)

    # ================= 3. ĐIỀU KHIỂN & LUỒNG DỮ LIỆU THỜI GIAN THỰC =================
