# -*- coding: utf-8 -*-
"""
HỆ THỐNG PHẦN MỀM CẢNH BÁO VA CHẠM TÍCH HỢP RADAR VÀ CAMERA
Smart Traffic & Collision Warning Desktop Application using Radar and Camera Fusion
Tuân thủ toàn diện Bản Đặc tả Yêu cầu Phần mềm (SRS - IEEE 830)
"""

import sys
import os
import time
import ctypes
import multiprocessing

from PyQt6.QtWidgets import QApplication, QMainWindow, QWidget, QStackedWidget, QDialog
from PyQt6.QtGui import QFont, QIcon, QPixmap
from PyQt6.QtCore import Qt, QEvent, QTimer

from config import LOGS_DIR, config_manager
import database
from alert_engine import AlertStateMachine, IncidentAggregator
from sound_worker import SoundWorker
from async_logger import AsyncLogWorker
from login_dialog import FirstRunSetupDialog
from ui_theme import DARK_STYLE, global_excepthook
from ui_helpers import apply_dark_titlebar, ensure_window_resizable, apply_win32_window_icon
from ui_auth import AuthPagesMixin
from ui_dashboard_tabs import DashboardTabsMixin
from ui_monitoring import MonitoringMixin
from ui_audit_settings import AuditSettingsMixin

sys.excepthook = global_excepthook


def _load_app_icon() -> QIcon:
    """Nạp icon ứng dụng đa kích thước (ưu tiên radar_icon.ico, dự phòng radar_icon.png)."""
    search_dirs = []
    if hasattr(sys, "_MEIPASS"):
        search_dirs.append(getattr(sys, "_MEIPASS"))
    if getattr(sys, "frozen", False):
        search_dirs.append(os.path.dirname(os.path.abspath(sys.executable)))
    search_dirs.append(os.path.dirname(os.path.abspath(__file__)))
    for base_dir in search_dirs:
        ico_path = os.path.join(base_dir, "radar_icon.ico")
        if os.path.exists(ico_path):
            ic = QIcon(ico_path)
            if not ic.isNull():
                return ic
        png_path = os.path.join(base_dir, "radar_icon.png")
        if os.path.exists(png_path):
            pix = QPixmap(png_path)
            if not pix.isNull():
                ic = QIcon()
                for sz in (16, 24, 32, 48, 64, 128, 256):
                    ic.addPixmap(pix.scaled(sz, sz, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation))
                return ic
    return QIcon()


class MainWindow(
    QMainWindow,
    AuthPagesMixin,
    DashboardTabsMixin,
    MonitoringMixin,
    AuditSettingsMixin,
):
    """Cửa sổ Chính Tích hợp Quản lý Phiên & Bàn điều khiển Giám sát Đa cảm biến"""
    def __init__(self):
        super().__init__()
        self.setWindowTitle("Hệ thống Giám sát Giao thông & Cảnh báo Va chạm")
        self.setStyleSheet(DARK_STYLE)

        # Nạp icon chương trình
        app_icon = _load_app_icon()
        if not app_icon.isNull():
            self.setWindowIcon(app_icon)

        # Dữ liệu nội bộ
        self.user_session = None
        self.current_targets = []
        self.smoothed_targets = []
        self.current_frame = None
        self.current_detections = []
        self.current_fused_objects = []
        self.selected_target = None
        self.selected_target_id = None
        self.last_snapshot_time = 0
        self.fps_counter = 0
        self.last_fps_time = time.time()
        self.current_fps = 30.0
        self._last_frame_render_t = 0.0
        self._last_telemetry_render_t = 0.0
        self._last_debug_table_t = 0.0
        self._last_telemetry_sev = None
        self._last_telemetry_tid = None
        self._telemetry_ema = {}
        self._prev_flow_gray = None
        self._detections_fresh = False

        # Động cơ Cảnh báo, Gom sự cố & Luồng âm thanh / ghi nền (Giai đoạn 2)
        self.alert_state_machine = AlertStateMachine()
        self.incident_aggregator = IncidentAggregator(cooldown_sec=float(config_manager.get("incident_cooldown_sec", 2.0)))
        self.sound_worker = SoundWorker(
            is_muted=not bool(config_manager.get("audio_alert_enabled", True)),
            voice_enabled=bool(config_manager.get("voice_alert_enabled", True)),
        )
        self.async_logger = AsyncLogWorker(self)
        self.async_logger.incident_saved.connect(self._on_new_incident_saved)

        # Bộ đếm nhấp nháy viền cảnh báo (Đỏ cho DANGER, Vàng cho WARN)
        self.flash_timer = QTimer(self)
        self.flash_state = False
        self.current_flash_color = "#E74C3C"
        self.flash_timer.timeout.connect(self._toggle_danger_flash)

        # Bộ đếm cập nhật tiến trình hiệu chuẩn nền 5 giây
        self.calib_timer = QTimer(self)
        self.calib_timer.timeout.connect(self._on_calib_tick)

        # Bộ đếm kiểm tra trạng thái kết nối CSDL (MySQL / SQLite) mỗi 3 giây ở luồng nền
        self.db_health_timer = QTimer(self)
        self.db_health_timer.timeout.connect(self._check_db_health_async)
        self.db_health_timer.start(3000)

        # Khởi tạo CSDL & nạp cấu hình
        try:
            database.init_db()
        except Exception as e:
            print("Lỗi CSDL:", e)
        self._load_dynamic_settings()

        # Kiến trúc QStackedWidget: Chuyển trang mượt mà không bao giờ bị đóng tiến trình
        self.stack = QStackedWidget()
        self.setCentralWidget(self.stack)

        # Trang 0: Đăng nhập Xác thực (Login Page - FR-01, US-01) - Giao diện đơn khối liền mạch
        self.page_login = QWidget()
        self.page_login.setStyleSheet("background-color: #141C2B;")
        self._build_login_page(self.page_login)
        self.stack.addWidget(self.page_login)

        # Trang 1: Bàn điều khiển Giám sát Thương mại (Dashboard Page)
        self.page_dashboard = QWidget()
        self._build_dashboard_page(self.page_dashboard)
        self.stack.addWidget(self.page_dashboard)

        # Trang 2: Đăng ký tài khoản mới (Register Page) - chuyển trang trực tiếp trong cùng cửa sổ
        self.page_register = QWidget()
        self.page_register.setStyleSheet("background-color: #141C2B;")
        self._build_register_page(self.page_register)
        self.stack.addWidget(self.page_register)

        # Khởi động hiển thị màn hình đăng nhập chuẩn kích thước gọn gàng, không bị lồng khối
        self.setMinimumSize(440, 560)
        self.resize(460, 620)
        self.stack.setCurrentIndex(0)
        apply_dark_titlebar(self)
        ensure_window_resizable(self)
        apply_win32_window_icon(self)

        # Khởi tạo luồng xử lý phần cứng
        self._init_workers()

    def showEvent(self, event):
        super().showEvent(event)
        apply_dark_titlebar(self)
        ensure_window_resizable(self)
        apply_win32_window_icon(self)
        # Kiểm tra thiết lập lần đầu nếu chưa có tài khoản nào (Giai đoạn 7)
        if not database.has_any_users():
            dlg = FirstRunSetupDialog(self)
            dlg.exec()

    def eventFilter(self, source, event):
        """Xử lý sự kiện nhấp chuột Camera View & Bắt trạng thái Caps Lock ô Mật khẩu"""
        if hasattr(self, 'login_pwd') and source == self.login_pwd:
            if event.type() in (QEvent.Type.KeyPress, QEvent.Type.KeyRelease, QEvent.Type.FocusIn):
                self._check_caps_lock()
            elif event.type() == QEvent.Type.FocusOut:
                if hasattr(self, 'lbl_caps_warn'):
                    self.lbl_caps_warn.hide()

        if hasattr(self, 'camera_view') and source == self.camera_view and event.type() == QEvent.Type.MouseButtonPress:
            self._on_camera_view_clicked(event.position())
            return True
        return super().eventFilter(source, event)

    def toggle_fullscreen(self):
        """Bật/tắt chế độ toàn màn hình (Fullscreen / F11)"""
        if self.isFullScreen():
            self.showNormal()
            ensure_window_resizable(self)
        else:
            self.showFullScreen()

    def keyPressEvent(self, event):
        """Xử lý phím tắt toàn cục F11 (Fullscreen) và Esc (Thoát Fullscreen)"""
        if event.key() == Qt.Key.Key_F11:
            self.toggle_fullscreen()
            event.accept()
            return
        elif event.key() == Qt.Key.Key_Escape and self.isFullScreen():
            self.toggle_fullscreen()
            event.accept()
            return
        super().keyPressEvent(event)

    def changeEvent(self, event):
        """Duy trì viền kéo giãn khi thay đổi trạng thái cửa sổ"""
        super().changeEvent(event)
        if event.type() == QEvent.Type.WindowStateChange:
            if not self.isFullScreen():
                ensure_window_resizable(self)

    def closeEvent(self, event):
        """Dừng sạch sẽ toàn bộ luồng phần cứng và công nhân nền trước khi thoát app để chống crash (Giai đoạn 6)"""
        try:
            self._stop_system()
            if hasattr(self, 'async_logger'):
                self.async_logger.stop()
            if hasattr(self, 'sound_worker'):
                self.sound_worker.stop()
            if hasattr(self, 'calib_timer') and self.calib_timer.isActive():
                self.calib_timer.stop()
            if hasattr(self, 'db_health_timer') and self.db_health_timer.isActive():
                self.db_health_timer.stop()
            worker = getattr(self, '_db_health_worker', None)
            if worker is not None and worker.isRunning():
                worker.wait(500)
        except Exception as e:
            try:
                with open(os.path.join(LOGS_DIR, "app.log"), "a", encoding="utf-8") as f:
                    f.write(f"\n[{time.strftime('%Y-%m-%d %H:%M:%S')}] Lỗi khi thoát: {e}\n")
            except Exception:
                pass
        event.accept()


def main():
    # Hỗ trợ PyInstaller multiprocessing an toàn
    multiprocessing.freeze_support()

    # Định danh ứng dụng độc lập trên Windows Taskbar để hiển thị đúng icon và không bị lồng tiến trình
    if sys.platform == "win32":
        try:
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("DUT.23KTMT.GiamSatGiaoThong.1.0")
        except Exception:
            pass

    app = QApplication(sys.argv)
    app_icon = _load_app_icon()
    if not app_icon.isNull():
        app.setWindowIcon(app_icon)
    
    # Nạp font chuẩn Segoe UI hỗ trợ tiếng Việt sắc nét, chống răng cưa
    font = QFont("Segoe UI", 10)
    font.setStyleStrategy(QFont.StyleStrategy.PreferAntialias)
    app.setFont(font)
    
    # Áp dụng Dark Mode toàn hệ thống (bao gồm mọi hộp thoại thông báo)
    app.setStyleSheet(DARK_STYLE)

    window = MainWindow()
    window.show()
    sys.exit(app.exec())

if __name__ == "__main__":
    main()
