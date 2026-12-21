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
from PyQt6.QtCore import Qt, QTimer, QThread, pyqtSignal, QPointF, QRectF, QDate, QEvent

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


class _DBHealthWorker(QThread):
    """Luồng nền kiểm tra trạng thái kết nối MySQL mà không làm đơ giao diện."""
    result_ready = pyqtSignal(dict)

    def run(self):
        try:
            info = database.probe_and_update_db_status(timeout_sec=0.4)
            self.result_ready.emit(info)
        except Exception:
            pass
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

class AuthPagesMixin:
    """Quản lý trang Đăng nhập, Đăng ký, Phân quyền RBAC và Đổi mật khẩu."""

    def _build_login_page(self, parent):
        layout = QVBoxLayout(parent)
        layout.setContentsMargins(44, 28, 44, 24)
        layout.setSpacing(10)

        layout.addStretch()

        # 1. Logo vector kỹ thuật cố định của hệ thống (Radar + Cảm biến kết hợp, không spinner)
        logo = QLabel()
        logo.setAlignment(Qt.AlignmentFlag.AlignCenter)
        logo.setStyleSheet("background: transparent;")
        logo.setPixmap(create_system_logo_icon(74))
        layout.addWidget(logo)

        # 2. Typography tiêu đề HMI phân cấp rõ ràng
        lbl_title = QLabel("Hệ thống giám sát giao thông\nvà cảnh báo va chạm")
        lbl_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lbl_title.setFont(QFont("Segoe UI", 16, QFont.Weight.Bold))
        lbl_title.setStyleSheet("color: #FFFFFF; line-height: 1.25; margin-top: 4px; background: transparent;")
        layout.addWidget(lbl_title)

        lbl_sub = QLabel("Đăng nhập tài khoản của bạn")
        lbl_sub.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lbl_sub.setFont(QFont("Segoe UI", 11))
        lbl_sub.setStyleSheet("color: #94A3B8; margin-top: 4px; margin-bottom: 12px; background: transparent;")
        layout.addWidget(lbl_sub)

        # Kiểu dáng ô nhập đồng bộ: viền hover/focus mượt mà
        field_style = """
            QLineEdit {
                background-color: #0F172A;
                border: 1px solid #334155;
                border-radius: 6px;
                color: #F8FAFC;
                font-size: 13px;
                padding: 8px 10px;
            }
            QLineEdit:hover {
                border: 1px solid #475569;
            }
            QLineEdit:focus {
                border: 1px solid #2563EB;
                background-color: #0B1120;
            }
        """

        # 3. Ô Tên đăng nhập (Bỏ dấu hai chấm, placeholder, icon người dùng)
        lbl_user_title = QLabel("Tên đăng nhập")
        lbl_user_title.setStyleSheet("color: #CBD5E1; font-size: 12px; font-weight: 600; margin-top: 2px; background: transparent;")
        layout.addWidget(lbl_user_title)

        self.login_user = QLineEdit()
        self.login_user.setStyleSheet(field_style)
        self.login_user.setPlaceholderText("Nhập tên đăng nhập")
        self.login_user.addAction(create_user_icon(18), QLineEdit.ActionPosition.LeadingPosition)

        saved_user = config_manager.get("remembered_username", "")
        saved_pwd = config_manager.get("remembered_password", "")
        remember_checked = bool(config_manager.get("remember_login", True))

        if remember_checked and saved_user:
            self.login_user.setText(saved_user)
        elif not saved_user:
            self.login_user.setText("admin")

        self.login_user.returnPressed.connect(self._do_login)
        layout.addWidget(self.login_user)

        # 4. Ô Mật khẩu (Bỏ dấu hai chấm, placeholder, icon ổ khóa, icon mắt đổi trạng thái)
        lbl_pwd_title = QLabel("Mật khẩu")
        lbl_pwd_title.setStyleSheet("color: #CBD5E1; font-size: 12px; font-weight: 600; margin-top: 6px; background: transparent;")
        layout.addWidget(lbl_pwd_title)

        self.login_pwd = QLineEdit()
        self.login_pwd.setStyleSheet(field_style)
        self.login_pwd.setEchoMode(QLineEdit.EchoMode.Password)
        self.login_pwd.setPlaceholderText("Nhập mật khẩu")

        if remember_checked and saved_user:
            self.login_pwd.setText(saved_pwd)
        elif not saved_user:
            self.login_pwd.setText("admin123")

        self.login_pwd.addAction(create_lock_icon(18), QLineEdit.ActionPosition.LeadingPosition)
        self.login_pwd.returnPressed.connect(self._do_login)

        # Lắng nghe thay đổi tên đăng nhập sau khi cả 2 ô đã khởi tạo
        self.login_user.textChanged.connect(self._on_login_user_changed)

        # Action xem/ẩn mật khẩu: Icon đổi theo trạng thái và có Tooltip
        self.action_toggle_pwd = self.login_pwd.addAction(
            create_eye_icon(is_hidden=True),
            QLineEdit.ActionPosition.TrailingPosition
        )
        self.action_toggle_pwd.setToolTip("Hiển thị mật khẩu")
        self.action_toggle_pwd.triggered.connect(self._toggle_pwd_visibility)
        layout.addWidget(self.login_pwd)

        # Cảnh báo khi bật Caps Lock
        self.lbl_caps_warn = QLabel("⚠️ Đang bật Caps Lock")
        self.lbl_caps_warn.setStyleSheet("color: #F59E0B; font-size: 11px; font-weight: 600; padding: 2px 0; background: transparent;")
        self.lbl_caps_warn.hide()
        layout.addWidget(self.lbl_caps_warn)
        self.login_pwd.installEventFilter(self)

        # 5. Tiện ích: Ghi nhớ đăng nhập (với dấu tick chuẩn) + Quên mật khẩu
        util_row = QHBoxLayout()
        util_row.setContentsMargins(0, 4, 0, 6)

        chk_icon_url = ensure_checkmark_icon()

        self.chk_remember = QCheckBox("Ghi nhớ đăng nhập")
        self.chk_remember.setChecked(remember_checked)
        self.chk_remember.toggled.connect(self._on_chk_remember_toggled)
        self.chk_remember.setStyleSheet(f"""
            QCheckBox {{
                color: #94A3B8;
                font-size: 11.5px;
                background: transparent;
            }}
            QCheckBox::indicator {{
                width: 15px;
                height: 15px;
                border: 1px solid #475569;
                border-radius: 4px;
                background-color: #0F172A;
            }}
            QCheckBox::indicator:hover {{
                border-color: #38BDF8;
            }}
            QCheckBox::indicator:checked {{
                background-color: #2563EB;
                border-color: #2563EB;
                image: url('{chk_icon_url}');
            }}
        """)

        lbl_forgot = QLabel("<a href='#forgot' style='color: #60A5FA; text-decoration: none;'>Quên mật khẩu?</a>")
        lbl_forgot.setStyleSheet("font-size: 11.5px; background: transparent;")
        lbl_forgot.setCursor(Qt.CursorShape.PointingHandCursor)
        lbl_forgot.linkActivated.connect(self._on_forgot_password)

        util_row.addWidget(self.chk_remember)
        util_row.addStretch()
        util_row.addWidget(lbl_forgot)
        layout.addLayout(util_row)

        # 6. Thông báo lỗi rõ ràng inline bằng màu đỏ nhẹ, không dùng popup
        self.login_err = QLabel("")
        self.login_err.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.login_err.setWordWrap(True)
        self.login_err.setStyleSheet("""
            QLabel {
                background: transparent;
                border: none;
                color: #F87171;
                font-size: 12px;
                font-weight: 500;
                padding: 2px 0;
            }
        """)
        self.login_err.hide()
        layout.addWidget(self.login_err)

        # 7. Nút Đăng nhập xanh đồng nhất với màu toàn app, hiệu ứng hover & loading
        self.btn_login = QPushButton("Đăng nhập")
        self.btn_login.setObjectName("btnLoginAction")
        self.btn_login.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_login.setStyleSheet("""
            QPushButton#btnLoginAction {
                background-color: #2563EB;
                color: #FFFFFF;
                font-size: 13.5px;
                font-weight: bold;
                border-radius: 6px;
                padding: 10px;
                border: none;
                margin-top: 4px;
            }
            QPushButton#btnLoginAction:hover {
                background-color: #1D4ED8;
            }
            QPushButton#btnLoginAction:pressed {
                background-color: #1E40AF;
            }
            QPushButton#btnLoginAction:disabled {
                background-color: #1E3A5F;
                color: #94A3B8;
            }
        """)
        self.btn_login.clicked.connect(self._do_login)
        layout.addWidget(self.btn_login)

        # 8. Mục Đăng ký / Tạo tài khoản mới trực tiếp bên ngoài
        reg_row = QHBoxLayout()
        reg_row.setContentsMargins(0, 8, 0, 0)
        reg_row.setAlignment(Qt.AlignmentFlag.AlignCenter)

        lbl_no_account = QLabel("Chưa có tài khoản?")
        lbl_no_account.setStyleSheet("color: #94A3B8; font-size: 12px; background: transparent;")

        self.btn_open_register = QPushButton("Tạo tài khoản")
        self.btn_open_register.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_open_register.setStyleSheet("""
            QPushButton {
                background: transparent;
                color: #38BDF8;
                font-size: 12px;
                font-weight: 600;
                border: none;
                padding: 0 4px;
                text-decoration: underline;
            }
            QPushButton:hover {
                color: #7DD3FC;
            }
        """)
        self.btn_open_register.clicked.connect(self._switch_to_register)
        reg_row.addWidget(lbl_no_account)
        reg_row.addWidget(self.btn_open_register)
        layout.addLayout(reg_row)

        # Footer phiên bản
        lbl_footer = QLabel("v1.0.0 | DUT - 23KTMT")
        lbl_footer.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lbl_footer.setStyleSheet("color: #64748B; font-size: 11px; margin-top: 10px; background: transparent;")
        layout.addWidget(lbl_footer)

        layout.addStretch()

    # ================= 1.1 TRANG ĐĂNG KÝ TÀI KHOẢN (REGISTER PAGE) =================
    def _build_register_page(self, parent):
        layout = QVBoxLayout(parent)
        layout.setContentsMargins(44, 20, 44, 20)
        layout.setSpacing(8)

        layout.addStretch()

        # 1. Logo vector cố định của hệ thống
        logo = QLabel()
        logo.setAlignment(Qt.AlignmentFlag.AlignCenter)
        logo.setStyleSheet("background: transparent;")
        logo.setPixmap(create_system_logo_icon(60))
        layout.addWidget(logo)

        # 2. Typography tiêu đề phân cấp rõ ràng
        lbl_title = QLabel("Hệ thống giám sát giao thông\nvà cảnh báo va chạm")
        lbl_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lbl_title.setFont(QFont("Segoe UI", 15, QFont.Weight.Bold))
        lbl_title.setStyleSheet("color: #FFFFFF; line-height: 1.25; margin-top: 2px; background: transparent;")
        layout.addWidget(lbl_title)

        lbl_sub = QLabel("Đăng ký tài khoản mới")
        lbl_sub.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lbl_sub.setFont(QFont("Segoe UI", 12, QFont.Weight.Bold))
        lbl_sub.setStyleSheet("color: #38BDF8; margin-top: 2px; margin-bottom: 8px; background: transparent;")
        layout.addWidget(lbl_sub)

        # Kiểu dáng ô nhập đồng bộ
        field_style = """
            QLineEdit {
                background-color: #0F172A;
                border: 1px solid #334155;
                border-radius: 6px;
                color: #F8FAFC;
                font-size: 13px;
                padding: 7px 10px;
            }
            QLineEdit:hover {
                border: 1px solid #475569;
            }
            QLineEdit:focus {
                border: 1px solid #2563EB;
                background-color: #0B1120;
            }
        """

        # Tên đăng nhập
        lbl_user_title = QLabel("Tên đăng nhập")
        lbl_user_title.setStyleSheet("color: #CBD5E1; font-size: 12px; font-weight: 600; margin-top: 2px; background: transparent;")
        layout.addWidget(lbl_user_title)

        self.reg_user = QLineEdit()
        self.reg_user.setStyleSheet(field_style)
        self.reg_user.setPlaceholderText("Nhập tên đăng nhập (tối thiểu 3 ký tự)")
        self.reg_user.addAction(create_user_icon(18), QLineEdit.ActionPosition.LeadingPosition)
        layout.addWidget(self.reg_user)

        # Họ và tên
        lbl_name_title = QLabel("Họ và tên")
        lbl_name_title.setStyleSheet("color: #CBD5E1; font-size: 12px; font-weight: 600; margin-top: 4px; background: transparent;")
        layout.addWidget(lbl_name_title)

        self.reg_name = QLineEdit()
        self.reg_name.setStyleSheet(field_style)
        self.reg_name.setPlaceholderText("Nhập họ và tên đầy đủ")
        layout.addWidget(self.reg_name)

        # Mật khẩu
        lbl_pwd_title = QLabel("Mật khẩu")
        lbl_pwd_title.setStyleSheet("color: #CBD5E1; font-size: 12px; font-weight: 600; margin-top: 4px; background: transparent;")
        layout.addWidget(lbl_pwd_title)

        self.reg_pwd = QLineEdit()
        self.reg_pwd.setStyleSheet(field_style)
        self.reg_pwd.setEchoMode(QLineEdit.EchoMode.Password)
        self.reg_pwd.setPlaceholderText("Nhập mật khẩu (tối thiểu 6 ký tự)")
        self.reg_pwd.addAction(create_lock_icon(18), QLineEdit.ActionPosition.LeadingPosition)
        self.action_toggle_reg_pwd = self.reg_pwd.addAction(
            create_eye_icon(is_hidden=True),
            QLineEdit.ActionPosition.TrailingPosition
        )
        self.action_toggle_reg_pwd.setToolTip("Hiển thị mật khẩu")
        self.action_toggle_reg_pwd.triggered.connect(lambda: self._toggle_line_edit_pwd(self.reg_pwd, self.action_toggle_reg_pwd))
        layout.addWidget(self.reg_pwd)

        # Xác nhận mật khẩu
        lbl_confirm_title = QLabel("Xác nhận mật khẩu")
        lbl_confirm_title.setStyleSheet("color: #CBD5E1; font-size: 12px; font-weight: 600; margin-top: 4px; background: transparent;")
        layout.addWidget(lbl_confirm_title)

        self.reg_confirm = QLineEdit()
        self.reg_confirm.setStyleSheet(field_style)
        self.reg_confirm.setEchoMode(QLineEdit.EchoMode.Password)
        self.reg_confirm.setPlaceholderText("Nhập lại mật khẩu để xác nhận")
        self.reg_confirm.addAction(create_lock_icon(18), QLineEdit.ActionPosition.LeadingPosition)
        self.action_toggle_reg_confirm = self.reg_confirm.addAction(
            create_eye_icon(is_hidden=True),
            QLineEdit.ActionPosition.TrailingPosition
        )
        self.action_toggle_reg_confirm.setToolTip("Hiển thị mật khẩu")
        self.action_toggle_reg_confirm.triggered.connect(lambda: self._toggle_line_edit_pwd(self.reg_confirm, self.action_toggle_reg_confirm))
        layout.addWidget(self.reg_confirm)

        # Thông báo lỗi
        self.reg_err = QLabel("")
        self.reg_err.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.reg_err.setWordWrap(True)
        self.reg_err.setStyleSheet("""
            QLabel {
                background: transparent;
                border: none;
                color: #F87171;
                font-size: 12px;
                font-weight: 500;
                padding: 2px 0;
                margin-top: 4px;
            }
        """)
        self.reg_err.hide()
        layout.addWidget(self.reg_err)

        # Nút Đăng ký tài khoản (CSS chống đè chữ, chiều cao rõ ràng)
        self.btn_submit_reg = QPushButton("Đăng ký tài khoản")
        self.btn_submit_reg.setObjectName("btnRegisterSubmit")
        self.btn_submit_reg.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_submit_reg.setStyleSheet("""
            QPushButton#btnRegisterSubmit {
                background-color: #2563EB;
                color: #FFFFFF;
                font-size: 13.5px;
                font-weight: bold;
                border-radius: 6px;
                padding: 8px 12px;
                min-height: 24px;
                border: none;
                margin-top: 6px;
            }
            QPushButton#btnRegisterSubmit:hover {
                background-color: #1D4ED8;
            }
            QPushButton#btnRegisterSubmit:pressed {
                background-color: #1E40AF;
            }
        """)
        self.btn_submit_reg.clicked.connect(self._do_register)
        layout.addWidget(self.btn_submit_reg)

        # Nút Quay lại đăng nhập
        self.btn_back_login = QPushButton("Quay lại đăng nhập")
        self.btn_back_login.setObjectName("btnBackToLogin")
        self.btn_back_login.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_back_login.setStyleSheet("""
            QPushButton#btnBackToLogin {
                background-color: transparent;
                color: #94A3B8;
                font-size: 12px;
                font-weight: 500;
                border: 1px solid #334155;
                border-radius: 6px;
                padding: 6px 10px;
                min-height: 20px;
                margin-top: 2px;
            }
            QPushButton#btnBackToLogin:hover {
                color: #F8FAFC;
                border-color: #64748B;
                background-color: #1E293B;
            }
        """)
        self.btn_back_login.clicked.connect(self._switch_to_login)
        layout.addWidget(self.btn_back_login)

        # Enter triggers register
        self.reg_user.returnPressed.connect(self._do_register)
        self.reg_name.returnPressed.connect(self._do_register)
        self.reg_pwd.returnPressed.connect(self._do_register)
        self.reg_confirm.returnPressed.connect(self._do_register)

        layout.addStretch()

    def _switch_to_register(self):
        """Chuyển trực tiếp từ màn hình đăng nhập sang đăng ký tài khoản (không mở cửa sổ mới)"""
        self.reg_user.clear()
        self.reg_name.clear()
        self.reg_pwd.clear()
        self.reg_confirm.clear()
        if hasattr(self, 'reg_err'):
            self.reg_err.hide()
        self.stack.setCurrentWidget(self.page_register)
        self.reg_user.setFocus()

    def _switch_to_login(self):
        """Chuyển trực tiếp từ màn hình đăng ký quay lại đăng nhập"""
        if hasattr(self, 'login_err'):
            self.login_err.hide()
        self.stack.setCurrentWidget(self.page_login)
        self.login_user.setFocus()

    def _toggle_line_edit_pwd(self, line_edit, action):
        """Ẩn/hiện mật khẩu cho ô nhập liệu bất kỳ"""
        if line_edit.echoMode() == QLineEdit.EchoMode.Password:
            line_edit.setEchoMode(QLineEdit.EchoMode.Normal)
            action.setIcon(create_eye_icon(is_hidden=False))
            action.setToolTip("Ẩn mật khẩu")
        else:
            line_edit.setEchoMode(QLineEdit.EchoMode.Password)
            action.setIcon(create_eye_icon(is_hidden=True))
            action.setToolTip("Hiển thị mật khẩu")

    def _show_reg_error(self, text: str):
        """Hiển thị thông báo lỗi trên trang đăng ký"""
        if hasattr(self, 'reg_err'):
            self.reg_err.setText(text)
            self.reg_err.setStyleSheet("""
                QLabel {
                    background: transparent;
                    border: none;
                    color: #F87171;
                    font-size: 12px;
                    font-weight: 500;
                    padding: 2px 0;
                    margin-top: 4px;
                }
            """)
            self.reg_err.show()

    def _show_login_success(self, text: str):
        """Hiển thị thông báo thành công xanh ngọc trên trang đăng nhập"""
        if hasattr(self, 'login_err'):
            self.login_err.setText(text)
            self.login_err.setStyleSheet("""
                QLabel {
                    background: transparent;
                    border: none;
                    color: #34D399;
                    font-size: 12px;
                    font-weight: 500;
                    padding: 2px 0;
                }
            """)
            self.login_err.show()

    def _do_register(self):
        """Xử lý đăng ký tài khoản người dùng mới và kiểm tra chặt chẽ tính hợp lệ"""
        username = self.reg_user.text().strip()
        full_name = self.reg_name.text().strip()
        pwd = self.reg_pwd.text()
        confirm = self.reg_confirm.text()

        if not username:
            self._show_reg_error("Vui lòng nhập tên đăng nhập.")
            self.reg_user.setFocus()
            return

        if len(username) < 3:
            self._show_reg_error("Tên đăng nhập phải có ít nhất 3 ký tự.")
            self.reg_user.setFocus()
            return

        if not full_name:
            self._show_reg_error("Vui lòng nhập họ và tên.")
            self.reg_name.setFocus()
            return

        if len(pwd) < 6:
            self._show_reg_error("Mật khẩu phải có độ dài từ 6 ký tự trở lên.")
            self.reg_pwd.setFocus()
            return

        if pwd != confirm:
            self._show_reg_error("Mật khẩu xác nhận không khớp.")
            self.reg_confirm.setFocus()
            return

        ok, msg = database.register_user(username, pwd, full_name)
        if ok:
            # Thành công: Chuyển về màn hình đăng nhập, điền sẵn tài khoản & mật khẩu vừa tạo
            self.login_user.setText(username)
            self.login_pwd.setText(pwd)
            if hasattr(self, 'chk_remember') and self.chk_remember.isChecked():
                config_manager.update({
                    "remembered_username": username,
                    "remembered_password": pwd,
                    "remember_login": True
                })
            self._show_login_success(f"Tạo tài khoản '{username}' thành công! Bạn có thể đăng nhập ngay.")
            self.stack.setCurrentWidget(self.page_login)
            self.btn_login.setFocus()
        else:
            # Lỗi (bao gồm trùng tên đăng nhập): Hiển thị thông báo màu đỏ
            self._show_reg_error(msg)

    def _on_login_user_changed(self, text: str):
        """Tự động kiểm tra tài khoản khi người dùng nhập tên đăng nhập:
        Nếu khớp với tài khoản ghi nhớ gần nhất, tự động khôi phục mật khẩu tương ứng.
        Nếu thay đổi sang tên đăng nhập khác, xóa trường mật khẩu để tránh nhầm lẫn mật khẩu tài khoản khác."""
        input_user = text.strip()
        saved_user = str(config_manager.get("remembered_username", "")).strip()
        saved_pwd = str(config_manager.get("remembered_password", ""))

        if hasattr(self, 'login_pwd'):
            if input_user and input_user == saved_user:
                if saved_pwd:
                    self.login_pwd.setText(saved_pwd)
            else:
                self.login_pwd.clear()

    def _on_chk_remember_toggled(self, checked: bool):
        """Cập nhật tùy chọn ghi nhớ đăng nhập"""
        config_manager.update({"remember_login": checked})
        if not checked:
            config_manager.update({
                "remembered_username": "",
                "remembered_password": ""
            })



    def _toggle_pwd_visibility(self):
        """Chuyển đổi hiển thị mật khẩu bằng mắt thần và cập nhật icon tooltip"""
        if self.login_pwd.echoMode() == QLineEdit.EchoMode.Password:
            self.login_pwd.setEchoMode(QLineEdit.EchoMode.Normal)
            self.action_toggle_pwd.setIcon(create_eye_icon(is_hidden=False))
            self.action_toggle_pwd.setToolTip("Ẩn mật khẩu")
        else:
            self.login_pwd.setEchoMode(QLineEdit.EchoMode.Password)
            self.action_toggle_pwd.setIcon(create_eye_icon(is_hidden=True))
            self.action_toggle_pwd.setToolTip("Hiển thị mật khẩu")

    def _on_forgot_password(self):
        """Hiển thị hướng dẫn liên hệ quản trị viên khi quên mật khẩu"""
        self.login_err.setStyleSheet("""
            QLabel {
                background: transparent;
                border: none;
                color: #60A5FA;
                font-size: 12px;
                font-weight: 500;
                padding: 2px 0;
            }
        """)
        self.login_err.setText("Vui lòng liên hệ Admin để được cấp lại mật khẩu !")
        self.login_err.show()

    def _do_login(self):
        """Xử lý đăng nhập và chuyển trang mượt mà không phá hủy cửa sổ (Giai đoạn 7)"""
        username = self.login_user.text().strip()
        password = self.login_pwd.text().strip()

        # Đặt lại phong cách chữ đỏ đơn giản (không khung viền)
        self.login_err.setStyleSheet("""
            QLabel {
                background: transparent;
                border: none;
                color: #F87171;
                font-size: 12px;
                font-weight: 500;
                padding: 2px 0;
            }
        """)

        if not username or not password:
            self.login_err.setText("Vui lòng nhập đầy đủ tên đăng nhập và mật khẩu.")
            self.login_err.show()
            return

        # Hiển thị trạng thái loading trong nút đăng nhập
        self.btn_login.setEnabled(False)
        self.btn_login.setText("Đang xác thực...")
        QApplication.processEvents()

        try:
            ok, user, msg = database.authenticate_user(username, password)
            if ok and user:
                # Lưu tùy chọn ghi nhớ tài khoản và mật khẩu gần nhất
                if hasattr(self, 'chk_remember') and self.chk_remember.isChecked():
                    config_manager.update({
                        "remembered_username": username,
                        "remembered_password": password,
                        "remember_login": True
                    })
                else:
                    config_manager.update({
                        "remembered_username": "",
                        "remembered_password": "",
                        "remember_login": False
                    })

                self.user_session = user
                self.login_err.hide()
                self.btn_login.setEnabled(True)
                self.btn_login.setText("Đăng nhập")
                self._enter_dashboard()
            else:
                self.btn_login.setEnabled(True)
                self.btn_login.setText("Đăng nhập")
                self.login_err.setText(msg)
                self.login_err.show()
                self.login_pwd.selectAll()
                self.login_pwd.setFocus()
        except Exception as e:
            self.btn_login.setEnabled(True)
            self.btn_login.setText("Đăng nhập")
            self.login_err.setText(f"Lỗi xác thực: {str(e)}")
            self.login_err.show()

    def _enter_dashboard(self):
        """Kích hoạt giao diện chính theo quyền hạn người dùng (RBAC)"""
        user_role_str = "Quản trị viên" if self.user_session['role'] == 'admin' else "User"
        role_color = "#38BDF8" if self.user_session['role'] == 'admin' else "#2ECC71"
        if hasattr(self, 'btn_account_menu'):
            self.btn_account_menu.setText(f"👤 {user_role_str} ▾")
        if hasattr(self, 'user_badge'):
            self.user_badge.setText(f"Vai trò : <font color='{role_color}'><b>{user_role_str}</b></font>")

        # Áp dụng phân quyền RBAC cho Menu Quản lý Người dùng & Các tab quản trị nâng cao
        is_admin = (self.user_session['role'] == 'admin')
        if hasattr(self, 'act_user_mgmt'):
            self.act_user_mgmt.setVisible(is_admin)

        # Cập nhật huy hiệu trạng thái Cơ sở dữ liệu (MySQL / SQLite)
        self._apply_db_status_badge(database.get_active_db_info())
        self._check_db_health_async()

        # Cập nhật danh sách tài khoản cho bộ lọc sự cố (Lưu riêng theo từng tài khoản)
        if hasattr(self, 'combo_user_filter'):
            self.combo_user_filter.blockSignals(True)
            self.combo_user_filter.clear()
            if is_admin:
                self.combo_user_filter.addItem("Tất cả tài khoản", None)
                try:
                    all_u = database.get_all_users()
                    for u in all_u:
                        self.combo_user_filter.addItem(f"👤 {u[1]}", u[0])
                except Exception:
                    pass
                self.combo_user_filter.setEnabled(True)
            else:
                self.combo_user_filter.addItem(f"👤 {self.user_session['username']} (Cá nhân)", self.user_session['id'])
                self.combo_user_filter.setEnabled(False)
            self.combo_user_filter.blockSignals(False)

        if hasattr(self, 'tab_settings_locked') and hasattr(self, 'tab_settings_admin'):
            if is_admin:
                self.tab_settings_locked.hide()
                self.tab_settings_admin.show()
            else:
                self.tab_settings_locked.show()
                self.tab_settings_admin.hide()

        # Người vận hành chỉ thấy: Giám sát trực tiếp (Tab 0) và Nhật ký sự cố (Tab 1)
        # Quản trị viên thấy thêm: Thiết bị (Tab 2), Mô phỏng (Tab 3), Cấu hình (Tab 4)
        if hasattr(self, 'tabs'):
            for t_idx in range(2, self.tabs.count()):
                self.tabs.setTabVisible(t_idx, is_admin)
            if not is_admin and self.tabs.currentIndex() >= 2:
                self.tabs.setCurrentIndex(0)

        # Các công cụ kỹ thuật trên tab Giám sát chỉ hiển thị cho Quản trị viên
        if hasattr(self, 'admin_ctrl_container'):
            self.admin_ctrl_container.setVisible(is_admin)
        if hasattr(self, 'lbl_operator_hint'):
            self.lbl_operator_hint.setVisible(not is_admin)
        if hasattr(self, 'btn_record_session'):
            self.btn_record_session.setVisible(is_admin)
        if hasattr(self, 'check_calib_overlay'):
            self.check_calib_overlay.setVisible(is_admin)
            if not is_admin:
                self.check_calib_overlay.setChecked(False)
        if hasattr(self, 'check_ai_assoc'):
            self.check_ai_assoc.setVisible(is_admin)
        if hasattr(self, 'fusion_mode_badge'):
            self.fusion_mode_badge.setVisible(is_admin)
            if is_admin and hasattr(self, '_refresh_fusion_mode_badge'):
                self._refresh_fusion_mode_badge()

        # Nạp dữ liệu sự cố
        self._refresh_incident_table()

        # Chuyển trang và mở rộng cửa sổ làm việc (tối thiểu 1200x680 tương thích 1366x768 và 1920x1080)
        self.setMinimumSize(1200, 680)
        self.setMaximumSize(16777215, 16777215)
        self.stack.setCurrentIndex(1)
        self.showMaximized()
        apply_dark_titlebar(self)
        ensure_window_resizable(self)

    # ================= 2. TRANG BÀN ĐIỀU KHIỂN (DASHBOARD) =================
    def _check_caps_lock(self):
        """Kiểm tra phím Caps Lock qua Win32 API GetKeyState"""
        try:
            if sys.platform == "win32":
                caps_on = bool(ctypes.windll.user32.GetKeyState(0x14) & 1)
                if hasattr(self, 'lbl_caps_warn'):
                    self.lbl_caps_warn.setVisible(caps_on)
        except Exception:
            pass

    def _open_user_management(self):
        """Mở cửa sổ Quản lý Người dùng (Chỉ Quản trị viên - Giai đoạn 7)"""
        if self.user_session and self.user_session.get("role") == "admin":
            dlg = UserManagementDialog(self.user_session, self)
            dlg.exec()
        else:
            show_info_dialog(self, "Từ chối truy cập", "Chỉ Quản trị viên mới có quyền mở Quản lý Người dùng.")

    def _open_change_password(self):
        if self.user_session:
            dlg = ChangePasswordDialog(self.user_session['username'], self)
            dlg.exec()

    def _handle_logout(self):
        if show_confirm_dialog(self, "Xác nhận Đăng xuất", "Bạn có chắc chắn muốn đăng xuất khỏi phiên làm việc hiện tại?", "Đăng xuất", "Hủy bỏ", is_danger=True):
            self._stop_system()
            self.user_session = None
            self.login_pwd.clear()
            if hasattr(self, 'login_err'):
                self.login_err.hide()
            if hasattr(self, 'btn_login'):
                self.btn_login.setEnabled(True)
                self.btn_login.setText("Đăng nhập")
            self.showNormal()
            self.setMinimumSize(420, 520)
            self.setMaximumSize(16777215, 16777215)
            self.resize(460, 580)
            self.stack.setCurrentIndex(0)
            apply_dark_titlebar(self)
            ensure_window_resizable(self)

    def _apply_db_status_badge(self, db_info: dict):
        """Cập nhật huy hiệu trạng thái CSDL trên thanh tiêu đề (MySQL / SQLite)."""
        if not hasattr(self, 'db_status_label') or not isinstance(db_info, dict):
            return
        is_mysql = bool(db_info.get("is_mysql"))
        if is_mysql:
            self.db_status_label.setText(f"<font color='#10B981'>●</font> CSDL: MySQL ({db_info.get('mysql_database')})")
            self.db_status_label.setToolTip(f"Đang kết nối CSDL MySQL tại {db_info.get('mysql_host')}:{db_info.get('mysql_port')}")
        else:
            self.db_status_label.setText("<font color='#F59E0B'>●</font> CSDL: SQLite Cục bộ")
            self.db_status_label.setToolTip("MySQL chưa kết nối - Bật XAMPP (Port 3306) để chuyển sang MySQL")
        prev_backend = getattr(self, '_last_is_mysql', None)
        self._last_is_mysql = is_mysql
        if (
            prev_backend is not None
            and prev_backend != is_mysql
            and getattr(self, 'user_session', None) is not None
            and hasattr(self, 'stack')
            and self.stack.currentIndex() == 1
        ):
            self._refresh_incident_table()

    def _check_db_health_async(self):
        """Khởi chạy kiểm tra kết nối MySQL ở luồng nền nếu chưa có luồng nào đang chạy."""
        worker = getattr(self, '_db_health_worker', None)
        if worker is not None and worker.isRunning():
            return
        self._db_health_worker = _DBHealthWorker(self)
        self._db_health_worker.result_ready.connect(self._apply_db_status_badge)
        self._db_health_worker.start()

