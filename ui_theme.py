# -*- coding: utf-8 -*-
"""
Quản lý giao diện Dark Mode chuẩn công nghiệp (QSS) và xử lý ngoại lệ toàn cục.
"""

import sys
import os
import time
import traceback
from config import LOGS_DIR

# Bắt lỗi toàn cục ghi vào file log chống treo ứng dụng
def global_excepthook(exctype, value, tb):
    log_file = os.path.join(LOGS_DIR, "app.log")
    debug_file = os.path.join(os.path.dirname(os.path.abspath(__file__)), "crash_debug.log")
    for fpath in (log_file, debug_file):
        try:
            with open(fpath, "a", encoding="utf-8") as f:
                f.write(f"\n[{time.strftime('%Y-%m-%d %H:%M:%S')}] NGOẠI LỆ CHƯA XỬ LÝ:\n")
                traceback.print_exception(exctype, value, tb, file=f)
        except Exception:
            pass
    print("Ngoại lệ bắt được:", value)

sys.excepthook = global_excepthook

# Phong cách giao diện Dark Mode Công nghiệp chuẩn HMI Kỹ thuật (Grafana / Foxglove)
DARK_STYLE = """
* {
    font-family: 'Segoe UI', Arial, sans-serif;
    outline: none;
}
QMainWindow, QDialog, QMessageBox {
    background-color: #161A1F;
    color: #F1F5F9;
}
QWidget {
    color: #F1F5F9;
    font-size: 12px;
}

/* --- TABS --- */
QTabWidget::pane {
    border: 1px solid #2A313A;
    background-color: #161A1F;
    border-radius: 4px;
}
QTabBar::tab {
    background: #1E2329;
    color: #94A3B8;
    padding: 8px 20px;
    font-weight: 600;
    font-size: 12px;
    border-top-left-radius: 4px;
    border-top-right-radius: 4px;
    margin-right: 4px;
    border: 1px solid #2A313A;
    border-bottom: none;
}
QTabBar::tab:selected {
    background: #2B6CB0;
    color: #FFFFFF;
    font-weight: 700;
}
QTabBar::tab:hover:!selected {
    background: #2A313A;
    color: #FFFFFF;
}

/* --- GROUP BOX (PANELS) --- */
QGroupBox {
    color: #F1F5F9;
    font-weight: 600;
    font-size: 12px;
    border: 1px solid #2A313A;
    border-radius: 4px;
    margin-top: 12px;
    padding-top: 14px;
    background-color: #1E2329;
}
QGroupBox::title {
    subcontrol-origin: margin;
    left: 12px;
    padding: 0 6px;
    background-color: #1E2329;
    color: #CBD5E1;
}

/* --- INPUTS & CONTROLS --- */
QComboBox, QLineEdit, QDoubleSpinBox {
    background-color: #161A1F;
    color: #FFFFFF;
    border: 1px solid #2A313A;
    border-radius: 4px;
    padding: 6px 10px;
    font-size: 12px;
    font-weight: 500;
}
QComboBox:focus, QLineEdit:focus, QDoubleSpinBox:focus {
    border: 1px solid #2B6CB0;
    background-color: #161A1F;
}
QComboBox::drop-down {
    border: none;
    padding-right: 8px;
}
QComboBox QAbstractItemView {
    background-color: #1E2329;
    color: #FFFFFF;
    selection-background-color: #2B6CB0;
    border: 1px solid #2A313A;
    padding: 4px;
}
QCheckBox {
    color: #F1F5F9;
    font-size: 12px;
    font-weight: 500;
    spacing: 8px;
}

/* --- TABLE --- */
QTableWidget {
    background-color: #1E2329;
    alternate-background-color: #161A1F;
    color: #F1F5F9;
    gridline-color: #2A313A;
    border: 1px solid #2A313A;
    border-radius: 4px;
    font-size: 12px;
    selection-background-color: #2B6CB0;
}
QHeaderView::section {
    background-color: #161A1F;
    color: #94A3B8;
    font-weight: 600;
    font-size: 12px;
    padding: 6px;
    border: none;
    border-bottom: 1px solid #2A313A;
}

/* --- BUTTONS --- */
QPushButton {
    background-color: #1E2329;
    color: #F1F5F9;
    border: 1px solid #2A313A;
    border-radius: 4px;
    padding: 6px 14px;
    font-weight: 600;
    font-size: 12px;
}
QPushButton:hover {
    background-color: #2A313A;
    border: 1px solid #3F4753;
}
QPushButton:pressed {
    background-color: #161A1F;
}
QPushButton#btnSuccess {
    background-color: #2ECC71;
    color: #161A1F;
    font-weight: 700;
    border: none;
}
QPushButton#btnSuccess:hover {
    background-color: #27AE60;
}
QPushButton#btnSuccess:disabled {
    background-color: #1B3B2B;
    color: #64748B;
}
QPushButton#btnDanger {
    background-color: #E74C3C;
    color: #FFFFFF;
    font-weight: 700;
    border: none;
}
QPushButton#btnDanger:hover {
    background-color: #C0392B;
}
QPushButton#btnDanger:disabled {
    background-color: #3B1E1E;
    color: #64748B;
}
QComboBox:disabled, QPushButton:disabled {
    color: #64748B;
}
QPushButton#btnLoginAction {
    background-color: #2B6CB0;
    color: #FFFFFF;
    font-size: 14px;
    font-weight: 700;
    border-radius: 4px;
    padding: 10px;
    border: none;
}
QPushButton#btnLoginAction:hover {
    background-color: #3182CE;
}

/* --- DIALOGS & POPUPS --- */
QDialog {
    background-color: #161A1F;
    color: #F1F5F9;
}
QMessageBox {
    background-color: #1E2329;
    border: 1px solid #2A313A;
    border-radius: 4px;
}
QMessageBox QLabel {
    color: #F1F5F9;
    font-size: 12px;
    font-weight: 500;
    min-width: 300px;
    padding: 8px;
}
QMessageBox QPushButton {
    background-color: #161A1F;
    color: #F1F5F9;
    border: 1px solid #2A313A;
    border-radius: 4px;
    padding: 6px 18px;
    font-size: 12px;
    font-weight: 600;
    min-width: 80px;
    min-height: 26px;
}
QMessageBox QPushButton:hover {
    background-color: #2A313A;
}
"""
