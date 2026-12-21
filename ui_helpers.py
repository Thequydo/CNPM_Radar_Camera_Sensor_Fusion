# -*- coding: utf-8 -*-
"""
Các thành phần giao diện phụ trợ (Dialogs, Icons, Background Widget) cho ứng dụng PyQt6.
Được tách từ main.py để giảm kích thước tệp chính và tăng tính mô-đun hóa.
"""

import os
import sys
import ctypes
from ctypes import byref, c_int, sizeof
from typing import Optional

from PyQt6.QtWidgets import (
    QWidget, QLabel, QPushButton, QVBoxLayout, QHBoxLayout, QGridLayout,
    QMessageBox, QDialog, QApplication
)
from PyQt6.QtGui import (
    QImage, QPixmap, QFont, QColor, QIcon, QPainter, QPen,
    QBrush, QRadialGradient, QPolygonF
)
from PyQt6.QtCore import Qt, QPointF, QRectF

def show_confirm_dialog(parent, title, message, yes_text="Đăng xuất", no_text="Hủy bỏ", is_danger=True):
    """Hộp thoại xác nhận chuẩn Dark Mode với phông chữ độ tương phản cao, rõ ràng 100%"""
    msg_box = QMessageBox(parent)
    msg_box.setWindowTitle(title)
    msg_box.setText(f"<div style='font-family: \"Segoe UI\"; font-size: 14px; color: #F1F5F9; line-height: 1.5;'>{message}</div>")
    msg_box.setIcon(QMessageBox.Icon.Question)
    btn_yes = msg_box.addButton(yes_text, QMessageBox.ButtonRole.YesRole)
    btn_no = msg_box.addButton(no_text, QMessageBox.ButtonRole.NoRole)
    
    if is_danger:
        btn_yes.setStyleSheet("background-color: #E74C3C; color: #FFFFFF; font-weight: 600; font-size: 12px; padding: 6px 18px; border-radius: 4px; border: none;")
    else:
        btn_yes.setStyleSheet("background-color: #2B6CB0; color: #FFFFFF; font-weight: 600; font-size: 12px; padding: 6px 18px; border-radius: 4px; border: none;")
    btn_no.setStyleSheet("background-color: #1E2329; color: #F1F5F9; font-weight: 600; font-size: 12px; padding: 6px 18px; border-radius: 4px; border: 1px solid #2A313A;")
    
    msg_box.exec()
    return msg_box.clickedButton() == btn_yes

def show_info_dialog(parent, title, message):
    """Hộp thoại thông báo thông tin chuẩn Dark Mode siêu nét"""
    msg_box = QMessageBox(parent)
    msg_box.setWindowTitle(title)
    msg_box.setText(f"<div style='font-family: \"Segoe UI\"; font-size: 14px; color: #F1F5F9; line-height: 1.5;'>{message}</div>")
    msg_box.setIcon(QMessageBox.Icon.Information)
    btn = msg_box.addButton("Đã hiểu", QMessageBox.ButtonRole.AcceptRole)
    btn.setStyleSheet("background-color: #2ECC71; color: #161A1F; font-weight: 700; font-size: 12px; padding: 6px 20px; border-radius: 4px; border: none;")
    msg_box.exec()

def apply_dark_titlebar(window):
    """Kích hoạt thanh tiêu đề Dark Mode nguyên bản của Windows 10/11 qua DWM API (Yêu cầu 4)"""
    try:
        hwnd = int(window.winId())
        val = c_int(1)
        # Thuộc tính 20: DWMWA_USE_IMMERSIVE_DARK_MODE (Windows 11 / Windows 10 build 19041+)
        hr = ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, 20, byref(val), sizeof(val))
        if hr != 0:
            # Fallback thuộc tính 19 cho Windows 10 các build cũ hơn
            ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, 19, byref(val), sizeof(val))
    except Exception:
        pass

def _find_icon_path(filename: str = "radar_icon.ico") -> Optional[str]:
    search_dirs = []
    if hasattr(sys, "_MEIPASS"):
        search_dirs.append(getattr(sys, "_MEIPASS"))
    if getattr(sys, "frozen", False):
        search_dirs.append(os.path.dirname(os.path.abspath(sys.executable)))
    search_dirs.append(os.path.dirname(os.path.abspath(__file__)))
    for base_dir in search_dirs:
        p = os.path.join(base_dir, filename)
        if os.path.exists(p):
            return p
    return None


def apply_win32_window_icon(window):
    """Gắn trực tiếp icon Win32 (ICON_BIG/ICON_SMALL) vào HWND để Taskbar luôn giữ đúng logo."""
    if sys.platform != "win32" or window is None:
        return
    try:
        hwnd = int(window.winId())
        ico_path = _find_icon_path("radar_icon.ico")
        if ico_path:
            IMAGE_ICON = 1
            LR_LOADFROMFILE = 0x0010
            WM_SETICON = 0x0080
            h_big = ctypes.windll.user32.LoadImageW(0, ico_path, IMAGE_ICON, 32, 32, LR_LOADFROMFILE)
            h_small = ctypes.windll.user32.LoadImageW(0, ico_path, IMAGE_ICON, 16, 16, LR_LOADFROMFILE)
            if h_big:
                ctypes.windll.user32.SendMessageW(hwnd, WM_SETICON, 1, h_big)
            if h_small:
                ctypes.windll.user32.SendMessageW(hwnd, WM_SETICON, 0, h_small)
            if h_big or h_small:
                window._win32_hicons = (h_big, h_small)
    except Exception:
        pass


def ensure_window_resizable(window):
    """
    Đảm bảo cửa sổ có đầy đủ quyền phóng to (Maximize / Fullscreen),
    thu nhỏ (Minimize) và viền kéo giãn kích thước (ThickFrame / Resize) trên Windows
    mà không làm mất icon trên Taskbar do hủy tạo lại HWND.
    """
    try:
        needed = Qt.WindowType.WindowMaximizeButtonHint | Qt.WindowType.WindowMinimizeButtonHint
        cur_flags = window.windowFlags()
        if (cur_flags & needed) != needed:
            window.setWindowFlags(cur_flags | needed)
            app = QApplication.instance()
            if app is not None and not app.windowIcon().isNull():
                window.setWindowIcon(app.windowIcon())
        if sys.platform == "win32":
            hwnd = int(window.winId())
            GWL_STYLE = -16
            WS_MAXIMIZEBOX = 0x00010000
            WS_THICKFRAME = 0x00040000
            style = ctypes.windll.user32.GetWindowLongW(hwnd, GWL_STYLE)
            if (style & (WS_MAXIMIZEBOX | WS_THICKFRAME)) != (WS_MAXIMIZEBOX | WS_THICKFRAME):
                ctypes.windll.user32.SetWindowLongW(hwnd, GWL_STYLE, style | WS_MAXIMIZEBOX | WS_THICKFRAME)
                SWP_FLAGS = 0x0002 | 0x0001 | 0x0004 | 0x0020  # NOMOVE | NOSIZE | NOZORDER | FRAMECHANGED
                ctypes.windll.user32.SetWindowPos(hwnd, 0, 0, 0, 0, 0, SWP_FLAGS)
            apply_win32_window_icon(window)
    except Exception:
        pass

def create_system_logo_icon(size=76):
    """
    Logo nhận diện thương hiệu của hệ thống: Biểu tượng Radar phát sóng thông minh
    (Được chuyển thể chính xác từ logo Radar người dùng cung cấp)
    """
    base_dir = getattr(sys, '_MEIPASS', os.path.dirname(os.path.abspath(__file__)))
    logo_file = os.path.join(base_dir, "radar_logo_cyan.png")
    if os.path.exists(logo_file):
        pix = QPixmap(logo_file)
        if not pix.isNull():
            return pix.scaled(size, size, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)

    pix = QPixmap(size, size)
    pix.fill(Qt.GlobalColor.transparent)
    p = QPainter(pix)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)

    center_x = size / 2.0
    
    # 1. Vẽ hình Khiên an toàn (Security Shield)
    shield = QPolygonF([
        QPointF(center_x, 3),
        QPointF(size - 6, 8),
        QPointF(size - 6, size * 0.55),
        QPointF(center_x, size - 3),
        QPointF(6, size * 0.55),
        QPointF(6, 8),
    ])

    grad = QLinearGradient(0, 0, 0, size)
    grad.setColorAt(0.0, QColor(30, 41, 59))
    grad.setColorAt(1.0, QColor(15, 23, 42))

    p.setPen(QPen(QColor(56, 189, 248), 2.0))
    p.setBrush(grad)
    p.drawPolygon(shield)

    # 2. Sóng Radar phát xạ bên trong khiên (3 cung tròn hướng lên)
    p.setBrush(Qt.BrushStyle.NoBrush)
    
    # Cung 1
    p.setPen(QPen(QColor(56, 189, 248, 120), 1.5))
    p.drawArc(QRectF(center_x - 12, size * 0.42, 24, 24), 35 * 16, 110 * 16)
    
    # Cung 2
    p.setPen(QPen(QColor(56, 189, 248, 200), 1.8))
    p.drawArc(QRectF(center_x - 18, size * 0.30, 36, 36), 35 * 16, 110 * 16)

    # Cung 3
    p.setPen(QPen(QColor(56, 189, 248, 255), 2.0))
    p.drawArc(QRectF(center_x - 24, size * 0.18, 48, 48), 35 * 16, 110 * 16)

    # 3. Tâm phát sóng (Cảm biến Radar & Camera)
    p.setPen(QPen(QColor(15, 23, 42), 1.5))
    p.setBrush(QColor(56, 189, 248))
    p.drawEllipse(QPointF(center_x, size * 0.60), 4.5, 4.5)

    p.end()
    return pix

def format_short_datetime(dt_str: str) -> str:
    """Định dạng chuỗi ngày giờ gọn cho bảng: DD/MM HH:MM:SS"""
    if not dt_str:
        return "--"
    parts = str(dt_str).strip().split(" ")
    if len(parts) == 2:
        d_parts = parts[0].split("-")
        if len(d_parts) == 3:
            return f"{d_parts[2]}/{d_parts[1]} {parts[1]}"
    return str(dt_str)

def create_radar_vector_icon(size=72):
    """Tương thích ngược cho các header và thanh tiêu đề"""
    return create_system_logo_icon(size)

def create_user_icon(size=18):
    """Icon người dùng tinh tế đặt ở đầu ô nhập Tên đăng nhập"""
    pix = QPixmap(size, size)
    pix.fill(Qt.GlobalColor.transparent)
    p = QPainter(pix)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(148, 163, 184))
    p.drawEllipse(QPointF(size / 2.0, 5.5), 3.2, 3.2)
    p.drawChord(QRectF(2, 8.5, size - 4, 10), 0, 180 * 16)
    p.end()
    return QIcon(pix)

def create_lock_icon(size=18):
    """Icon ổ khóa bảo mật đặt ở đầu ô nhập Mật khẩu"""
    pix = QPixmap(size, size)
    pix.fill(Qt.GlobalColor.transparent)
    p = QPainter(pix)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    pen = QPen(QColor(148, 163, 184), 1.6)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    p.setPen(pen)
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawArc(QRectF(5, 2, 8, 8), 0, 180 * 16)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(148, 163, 184))
    p.drawRoundedRect(QRectF(3.5, 7.5, 11, 8.5), 1.5, 1.5)
    p.setBrush(QColor(15, 23, 42))
    p.drawEllipse(QPointF(size / 2.0, 11), 1.2, 1.2)
    p.end()
    return QIcon(pix)

def create_eye_icon(is_hidden: bool):
    """
    Tạo icon mắt xem/ẩn mật khẩu:
    - Khi đang ẩn (mật khẩu che): Mắt mở với đồng tử xanh cyan, tooltip 'Hiển thị mật khẩu'
    - Khi đang hiện (mật khẩu rõ): Mắt có đường gạch chéo đỏ nhẹ, tooltip 'Ẩn mật khẩu'
    """
    pix = QPixmap(22, 22)
    pix.fill(Qt.GlobalColor.transparent)
    p = QPainter(pix)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    
    pen = QPen(QColor(148, 163, 184), 1.5)
    p.setPen(pen)
    p.setBrush(Qt.BrushStyle.NoBrush)
    
    p.drawArc(2, 5, 18, 12, 35 * 16, 110 * 16)
    p.drawArc(2, 5, 18, 12, 215 * 16, 110 * 16)
    
    if is_hidden:
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(56, 189, 248))
        p.drawEllipse(QPointF(11, 11), 3.2, 3.2)
    else:
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(148, 163, 184))
        p.drawEllipse(QPointF(11, 11), 2.5, 2.5)
        pen_slash = QPen(QColor(239, 68, 68), 1.8)
        pen_slash.setCapStyle(Qt.PenCapStyle.RoundCap)
        p.setPen(pen_slash)
        p.drawLine(4, 18, 18, 4)
        
    p.end()
    return QIcon(pix)

def ensure_checkmark_icon():
    """Đảm bảo file checkmark.png luôn tồn tại để hiển thị dấu tick checkbox chuẩn"""
    base_dir = getattr(sys, '_MEIPASS', os.path.dirname(os.path.abspath(__file__)))
    target_path = os.path.join(base_dir, "checkmark.png")
    if not os.path.exists(target_path):
        try:
            size = 16
            pix = QPixmap(size, size)
            pix.fill(Qt.GlobalColor.transparent)
            p = QPainter(pix)
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            pen = QPen(QColor(255, 255, 255), 2.2)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            p.setPen(pen)
            p.drawLine(QPointF(3.8, 8.2), QPointF(6.8, 11.5))
            p.drawLine(QPointF(6.8, 11.5), QPointF(12.2, 4.8))
            p.end()
            pix.save(target_path)
        except Exception:
            pass
    return target_path.replace("\\", "/")

class LoginBackgroundWidget(QWidget):
    """Nền phong cách giám sát với lưới họa tiết mờ và vòng tròn radar tạo chiều sâu"""
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setStyleSheet("background-color: #0A0F1D;")

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.fillRect(self.rect(), QColor(10, 15, 29))

        # Lưới kỹ thuật rất mờ
        pen_grid = QPen(QColor(30, 41, 59, 45), 1.0)
        p.setPen(pen_grid)
        step = 40
        w = self.width()
        h = self.height()
        for x in range(0, w, step):
            p.drawLine(x, 0, x, h)
        for y in range(0, h, step):
            p.drawLine(0, y, w, y)

        # Vòng tròn radar rất mờ tạo chiều sâu
        cx = w / 2.0
        cy = h / 2.0
        pen_radar = QPen(QColor(56, 189, 248, 20), 1.0, Qt.PenStyle.DashLine)
        p.setPen(pen_radar)
        p.setBrush(Qt.BrushStyle.NoBrush)
        for r in (120, 240, 360, 480):
            p.drawEllipse(QPointF(cx, cy), r, r)

        p.end()
        super().paintEvent(event)


class TargetDetailDialog(QDialog):
    """Cửa sổ thông tin chi tiết mục tiêu khi người dùng nhấp chọn (Giai đoạn 8)"""
    def __init__(
        self,
        target,
        det_name="Chưa xác định",
        parent=None,
        angular_vel_deg_s: float = 0.0,
        assoc_mode: Optional[str] = "mahalanobis",
        assoc_conf: Optional[float] = None,
    ):
        super().__init__(parent)
        tid = getattr(target, 'target_id', getattr(target, 'id', 1))
        self.setWindowTitle(f"Chi tiết đối tượng #{tid}")
        self.setFixedSize(380, 370 if assoc_mode is not None else 340)
        self.setWindowFlags(self.windowFlags() & ~Qt.WindowType.WindowContextHelpButtonHint)

        apply_dark_titlebar(self)
        self.setStyleSheet("""
            QDialog {
                background-color: #161A1F;
                color: #F1F5F9;
                font-family: 'Segoe UI', Arial, sans-serif;
            }
            QLabel {
                color: #CBD5E1;
                font-size: 12px;
            }
            QPushButton {
                background-color: #1E2329;
                color: #FFFFFF;
                border: 1px solid #2A313A;
                border-radius: 4px;
                padding: 6px 16px;
                font-size: 12px;
                font-weight: 600;
            }
            QPushButton:hover {
                background-color: #2A313A;
            }
        """)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 18)
        layout.setSpacing(10)

        title = QLabel(f"THÔNG SỐ ĐỐI TƯỢNG #{tid}")
        title.setFont(QFont("Segoe UI", 13, QFont.Weight.Bold))
        title.setStyleSheet("color: #FFFFFF;")
        layout.addWidget(title)

        grid = QGridLayout()
        grid.setSpacing(8)

        grid.addWidget(QLabel("Loại đối tượng:"), 0, 0)
        lbl_type = QLabel(det_name)
        lbl_type.setStyleSheet("color: #2ECC71; font-weight: 700;")
        grid.addWidget(lbl_type, 0, 1)

        grid.addWidget(QLabel("Khoảng cách (d):"), 1, 0)
        d_val = getattr(target, 'distance_m', getattr(target, 'distance', 0.0))
        grid.addWidget(QLabel(f"<b>{d_val:.2f} m</b>"), 1, 1)

        grid.addWidget(QLabel("Tốc độ:"), 2, 0)
        from config import format_operator_speed
        v_status = format_operator_speed(getattr(target, 'speed_kmh', 0.0), getattr(target, 'closing_speed_mps', 0.0))
        grid.addWidget(QLabel(f"<b>{v_status}</b>"), 2, 1)

        grid.addWidget(QLabel("Tốc độ tiếp cận:"), 3, 0)
        v_close = getattr(target, 'closing_speed_mps', 0.0) or 0.0
        grid.addWidget(QLabel(f"<b>{v_close:+.2f} m/s</b>"), 3, 1)

        grid.addWidget(QLabel("Góc lệch phương vị:"), 4, 0)
        ang_val = getattr(target, 'angle_deg', 0.0)
        grid.addWidget(QLabel(f"<b>{ang_val:+.1f}°</b>"), 4, 1)

        grid.addWidget(QLabel("Tốc độ góc phương vị:"), 5, 0)
        grid.addWidget(QLabel(f"<b>{float(angular_vel_deg_s):+.1f} °/s</b>"), 5, 1)

        grid.addWidget(QLabel("Thời gian va chạm (TTC):"), 6, 0)
        ttc = getattr(target, 'ttc_sec', getattr(target, 'ttc_s', None))
        ttc_str = f"<b style='color:#E74C3C;'>{ttc:.1f} s</b>" if (ttc is not None and ttc > 0.0) else "<i>Không lại gần</i>"
        grid.addWidget(QLabel(ttc_str), 6, 1)

        x_val = getattr(target, 'x_m', getattr(target, 'x', 0.0))
        y_val = getattr(target, 'y_m', getattr(target, 'y', 0.0))
        grid.addWidget(QLabel("Tọa độ không gian:"), 7, 0)
        grid.addWidget(QLabel(f"<b>X = {x_val:+.2f} m &nbsp;|&nbsp; Y = {y_val:.2f} m</b>"), 7, 1)

        if assoc_mode is not None:
            grid.addWidget(QLabel("Ghép cặp Fusion:"), 8, 0)
            if str(assoc_mode).lower() == "ai_mlp":
                if assoc_conf is not None:
                    assoc_html = f"<b style='color:#A5B4FC;'>AI MLP (p={float(assoc_conf):.2f})</b>"
                else:
                    assoc_html = "<i style='color:#94A3B8;'>AI MLP (chưa ghép)</i>"
            else:
                assoc_html = "<b>Mahalanobis + Hungarian</b>"
            grid.addWidget(QLabel(assoc_html), 8, 1)

        layout.addLayout(grid)
        layout.addSpacing(6)

        btn_row = QHBoxLayout()
        btn_row.addStretch()
        btn_close = QPushButton("Đóng")
        btn_close.clicked.connect(self.accept)
        btn_row.addWidget(btn_close)
        layout.addLayout(btn_row)

