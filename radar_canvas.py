# -*- coding: utf-8 -*-
"""
Widget Bản đồ Không gian Radar 2D (Bird's-Eye View)
Chuẩn giao diện HMI Công nghiệp (Grafana / Foxglove)
Chính xác, tin cậy, không hiệu ứng trang trí thừa.
"""

import math
import time
from collections import deque
from PyQt6.QtWidgets import QWidget, QSizePolicy
from PyQt6.QtGui import QPainter, QColor, QPen, QBrush, QFont, QFontMetrics, QPolygonF, QPixmap
from PyQt6.QtCore import Qt, QPointF, pyqtSignal, QRect, QRectF
from config import (
    RADAR_MAX_RANGE_M, DANGER_DISTANCE_M, WARN_DISTANCE_M,
    DANGER_TTC_SEC, WARN_TTC_SEC, format_speed_status, format_operator_speed, config_manager
)
from alert_engine import AlertSeverity, SEVERITY_LEVELS

class RadarCanvas(QWidget):
    """Bản đồ Quét Radar 2D chuẩn HMI Kỹ thuật Công nghiệp"""
    target_clicked = pyqtSignal(object)  # Phát tín hiệu khi người dùng click vào mục tiêu

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumSize(220, 180)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.targets = []
        self.selected_target_id = None
        self.invert_x = True  # Đảo chiều X để đồng bộ với góc nhìn Camera
        self.is_monitoring = False
        self.simulation_mode = False
        self.calibrated_replay = False
        self._sim_hold_range = None
        self._sim_hold_frames = 0
        self._held_alert_state = None
        self._held_primary_id = None
        self._bg_cache_key = None
        self._bg_cache_pixmap = None
        self._trails = {}  # target_id -> deque of (x_m, y_m, ts)
        self._trail_max_pts = 18
        self.setMouseTracking(True)

    def set_primary_alert(self, alert_state, primary_target_id):
        """Đồng bộ trạng thái cảnh báo đang giữ (hysteresis) từ AlertStateMachine cho mục tiêu chính."""
        if (self._held_alert_state, self._held_primary_id) != (alert_state, primary_target_id):
            self._held_alert_state = alert_state
            self._held_primary_id = primary_target_id
            self.update()

    def set_simulation_mode(self, sim: bool, calibrated: bool = False):
        """Mở rộng thang đo khi mô phỏng và giữ trục của dữ liệu đã hiệu chuẩn."""
        new_mode = bool(sim)
        new_calibrated = new_mode and bool(calibrated)
        if (self.simulation_mode, self.calibrated_replay) != (new_mode, new_calibrated):
            self.simulation_mode = new_mode
            self.calibrated_replay = new_calibrated
            self._sim_hold_range = None
            self._sim_hold_frames = 0
            self._trails.clear()
            self.update()

    @staticmethod
    def _cluster_dense_targets(targets, max_display: int = 12, cluster_radius_m: float = 3.0, selected_id=None):
        """Gom cụm điểm radar dày đặc (nuScenes) theo bán kính không gian để bản đồ sạch, giữ nguyên mục tiêu ưu tiên."""
        if len(targets) <= max_display:
            return list(targets)
        ordered = sorted(
            targets,
            key=lambda t: (0 if t.target_id == selected_id else 1, float(t.distance_m)),
        )
        kept = []
        for t in ordered:
            if t.target_id == selected_id or all(
                math.hypot(t.x_m - k.x_m, t.y_m - k.y_m) >= cluster_radius_m for k in kept
            ):
                kept.append(t)
            if len(kept) >= max_display:
                break
        return kept

    @staticmethod
    def _compute_display_range_and_step(targets, simulation_mode: bool = False):
        """Tính thang đo radar (m) và bước vòng cự ly (m) phù hợp cho cả Live 6m và Mô phỏng tầm xa."""
        valid_targets = [t for t in targets if getattr(t, "valid", False)]
        max_dist = max((t.distance_m for t in valid_targets), default=0.0)
        if not simulation_mode or max_dist <= RADAR_MAX_RANGE_M:
            display_range = 4.0 if (valid_targets and max_dist <= 3.2) else RADAR_MAX_RANGE_M
            return display_range, 1

        # Trong mô phỏng tầm xa (nuScenes), ưu tiên gom cụm mục tiêu ADAS trong <= 80 m
        # để xe ở gần (5-30 m) không bị thu nhỏ quá mức bởi 1 điểm nhiễu ở 200+ m.
        near_dists = [t.distance_m for t in valid_targets if t.distance_m <= 80.0]
        ref_dist = max(near_dists) if near_dists else max_dist
        steps = (15.0, 30.0, 50.0, 80.0, 120.0, 160.0, 220.0, 280.0)
        display_range = next((s for s in steps if ref_dist <= s), math.ceil(ref_dist / 50.0) * 50.0)

        if display_range <= 20.0:
            ring_step = 5
        elif display_range <= 60.0:
            ring_step = 10
        elif display_range <= 120.0:
            ring_step = 20
        else:
            ring_step = 50
        return display_range, ring_step

    @staticmethod
    def _ring_step_for_range(display_range: float) -> int:
        if display_range <= 10.0:
            return 1
        if display_range <= 20.0:
            return 5
        if display_range <= 60.0:
            return 10
        if display_range <= 120.0:
            return 20
        return 50

    def _get_stabilized_range_and_step(self, targets, advance_hold: bool = False):
        """Giữ thang đo mô phỏng ổn định trong vài giây trước khi thu nhỏ để tránh nhảy vòng cự ly liên tục."""
        raw_range, raw_step = self._compute_display_range_and_step(targets, self.simulation_mode)
        if not self.simulation_mode:
            self._sim_hold_range = None
            self._sim_hold_frames = 0
            return raw_range, raw_step

        if self._sim_hold_range is None or raw_range >= self._sim_hold_range:
            self._sim_hold_range = raw_range
            self._sim_hold_frames = 0
        elif advance_hold:
            # Nếu không còn mục tiêu nào cần thang cũ, đợi ~45 nhịp (~1.5s) mới thu nhỏ dần
            self._sim_hold_frames += 1
            if self._sim_hold_frames >= 45:
                self._sim_hold_range = raw_range
                self._sim_hold_frames = 0

        eff_range = self._sim_hold_range
        return eff_range, self._ring_step_for_range(eff_range)

    def set_monitoring(self, active: bool):
        """Cập nhật trạng thái đang giám sát hay đã dừng"""
        if not active:
            self._sim_hold_range = None
            self._sim_hold_frames = 0
            self._held_alert_state = None
            self._held_primary_id = None
            self._trails.clear()
        if self.is_monitoring != active:
            self.is_monitoring = active
            self.update()

    def set_selected_target_id(self, target_id):
        """Đặt mục tiêu được chọn từ Camera hoặc giao diện điều khiển"""
        if self.selected_target_id != target_id:
            self.selected_target_id = target_id
            self.update()

    def set_invert_x(self, invert: bool):
        """Bật/Tắt đảo chiều trục X (Lật Trái/Phải)"""
        self.invert_x = invert
        self.update()

    def update_targets(self, targets):
        """Cập nhật danh sách mục tiêu, lưu vệt quỹ đạo di chuyển và làm tươi canvas"""
        self.targets = targets
        now_t = time.monotonic()
        active_ids = set()
        for t in targets:
            if not getattr(t, "valid", False):
                continue
            tid = t.target_id
            active_ids.add(tid)
            trail = self._trails.get(tid)
            if trail is None:
                trail = deque(maxlen=self._trail_max_pts)
                self._trails[tid] = trail
            if not trail or math.hypot(t.x_m - trail[-1][0], t.y_m - trail[-1][1]) >= 0.03:
                trail.append((float(t.x_m), float(t.y_m), now_t))
        # Dọn quỹ đạo cũ của mục tiêu đã rời khỏi vùng quét quá 1.5s
        for tid in list(self._trails.keys()):
            if tid not in active_ids:
                tr = self._trails[tid]
                if not tr or (now_t - tr[-1][2]) > 1.5:
                    del self._trails[tid]
        self.update()

    def mousePressEvent(self, event):
        """Xử lý nhấp chuột chọn mục tiêu để kiểm tra chi tiết"""
        click_pos = event.position()
        w = self.width()
        h = self.height()
        origin_x = w / 2.0
        origin_y = h - 40.0
        max_r_px = origin_y - 28.0

        display_max_range, _ = self._get_stabilized_range_and_step(self.targets, advance_hold=False)
        scale = max_r_px / display_max_range

        found = None
        for t in self.targets:
            if not t.valid or t.distance_m > display_max_range:
                continue
            eff_x = -t.x_m if (self.invert_x and not self.calibrated_replay) else t.x_m
            px = origin_x + (eff_x * scale)
            py = origin_y - (t.y_m * scale)
            
            dist = math.hypot(click_pos.x() - px, click_pos.y() - py)
            if dist < 18:
                found = t
                break

        if found:
            self.selected_target_id = found.target_id
            self.target_clicked.emit(found)
        else:
            self.selected_target_id = None
            self.target_clicked.emit(None)
        self.update()

    def _get_static_backdrop(self, w: int, h: int, display_max_range: float, ring_step: int, warn_d: float, danger_d: float) -> QPixmap:
        """Cache lớp nền tĩnh của bản đồ radar (quạt quét, vòng cự ly, tia góc, chú giải) vào QPixmap."""
        key = (w, h, round(display_max_range, 2), int(ring_step), round(warn_d, 2), round(danger_d, 2))
        if self._bg_cache_pixmap is not None and self._bg_cache_key == key:
            return self._bg_cache_pixmap

        pix = QPixmap(max(1, w), max(1, h))
        p = QPainter(pix)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)

        # 1. Nền Panel xám than trung tính (#1E2329)
        p.fillRect(0, 0, w, h, QColor(0x1E, 0x23, 0x29))

        origin_x = w / 2.0
        origin_y = h - 40.0
        max_r_px = origin_y - 28.0
        scale = max_r_px / display_max_range

        # 2. Vùng quạt quét FOV 120 độ (-60 đến +60 độ), nền #161A1F
        p.setPen(QPen(QColor(0x2A, 0x31, 0x3A), 1))
        p.setBrush(QColor(0x16, 0x1A, 0x1F))
        p.drawPie(
            int(origin_x - max_r_px), int(origin_y - max_r_px),
            int(max_r_px * 2), int(max_r_px * 2), 30 * 16, 120 * 16,
        )

        # 3. Phân vùng an toàn kỹ thuật (vàng & đỏ bán trong suốt)
        r_warn_px = warn_d * scale
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(245, 158, 11, 45))
        p.drawPie(
            int(origin_x - r_warn_px), int(origin_y - r_warn_px),
            int(r_warn_px * 2), int(r_warn_px * 2), 30 * 16, 120 * 16,
        )

        r_danger_px = danger_d * scale
        p.setBrush(QColor(239, 68, 68, 70))
        p.drawPie(
            int(origin_x - r_danger_px), int(origin_y - r_danger_px),
            int(r_danger_px * 2), int(r_danger_px * 2), 30 * 16, 120 * 16,
        )

        # Chú giải vùng
        p.setPen(QPen(QColor(0x2A, 0x31, 0x3A), 1))
        p.setBrush(QColor(0x16, 0x1A, 0x1F, 220))
        p.drawRoundedRect(12, 12, 165, 64, 4, 4)

        p.setFont(QFont("Segoe UI", 8))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(239, 68, 68))
        p.drawEllipse(22, 22, 8, 8)
        p.setPen(QColor(241, 245, 249))
        p.drawText(36, 30, f"Báo động (< {danger_d:.1f}m)")

        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(245, 158, 11))
        p.drawEllipse(22, 38, 8, 8)
        p.setPen(QColor(241, 245, 249))
        p.drawText(36, 46, f"Cảnh báo (< {warn_d:.1f}m)")

        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(46, 204, 113))
        p.drawEllipse(22, 54, 8, 8)
        p.setPen(QColor(241, 245, 249))
        p.drawText(36, 62, f"An toàn (≥ {warn_d:.1f}m)")

        if display_max_range > RADAR_MAX_RANGE_M:
            badge_w = 138
            badge_x = max(12, w - badge_w - 12)
            p.setPen(QPen(QColor(0x2A, 0x31, 0x3A), 1))
            p.setBrush(QColor(0x16, 0x1A, 0x1F, 220))
            p.drawRoundedRect(badge_x, 12, badge_w, 26, 4, 4)
            p.setPen(QColor(148, 163, 184))
            p.drawText(badge_x + 10, 29, f"Thang đo: {int(display_max_range)} m (Auto)")

        # 4. Các cung tròn cự ly kỹ thuật
        p.setFont(QFont("Segoe UI", 9))
        pen_ring = QPen(QColor(0x2A, 0x31, 0x3A), 1, Qt.PenStyle.SolidLine)
        for m in range(ring_step, int(display_max_range) + 1, ring_step):
            r_px = m * scale
            p.setPen(pen_ring)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawArc(
                int(origin_x - r_px), int(origin_y - r_px),
                int(r_px * 2), int(r_px * 2), 30 * 16, 120 * 16,
            )
            p.setPen(QColor(148, 163, 184))
            p.drawText(int(origin_x + 6), int(origin_y - r_px + 12), f"{m}m")

        # 5. Các tia phân chia góc quét (-60, -30, 0, +30, +60 độ)
        pen_ray = QPen(QColor(0x2A, 0x31, 0x3A), 1)
        p.setPen(pen_ray)
        for ang in (-60, -30, 0, 30, 60):
            rad = math.radians(ang)
            end_x = origin_x + max_r_px * math.sin(rad)
            end_y = origin_y - max_r_px * math.cos(rad)
            p.drawLine(QPointF(origin_x, origin_y), QPointF(end_x, end_y))
            lbl_text = "0°" if ang == 0 else f"{ang:+d}°"
            lbl_x = origin_x + (max_r_px + 14) * math.sin(rad) - (8 if ang == 0 else 12)
            lbl_y = origin_y - (max_r_px + 14) * math.cos(rad) + 4
            p.setPen(QColor(148, 163, 184))
            p.drawText(int(lbl_x), int(lbl_y), lbl_text)
            p.setPen(pen_ray)

        # 6. Vị trí cảm biến Radar trung tâm (HOST)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(43, 108, 176))
        p.drawPolygon(QPolygonF([
            QPointF(origin_x, origin_y - 10),
            QPointF(origin_x - 8, origin_y + 6),
            QPointF(origin_x + 8, origin_y + 6),
        ]))
        p.setPen(QColor(148, 163, 184))
        p.setFont(QFont("Segoe UI", 9, QFont.Weight.Bold))
        p.drawText(int(origin_x - 18), int(origin_y + 20), "Radar")
        p.end()

        self._bg_cache_key = key
        self._bg_cache_pixmap = pix
        return pix

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        w = self.width()
        h = self.height()

        origin_x = w / 2.0
        origin_y = h - 40.0
        max_r_px = origin_y - 28.0

        display_max_range, ring_step = self._get_stabilized_range_and_step(self.targets, advance_hold=True)
        scale = max_r_px / display_max_range

        cfg = config_manager.data
        warn_d = float(cfg.get("warn_distance_m", WARN_DISTANCE_M))
        danger_d = float(cfg.get("danger_distance_m", DANGER_DISTANCE_M))
        warn_ttc = float(cfg.get("warn_ttc_sec", WARN_TTC_SEC))
        danger_ttc = float(cfg.get("danger_ttc_sec", DANGER_TTC_SEC))
        min_closing = float(cfg.get("min_closing_speed_mps", 0.3))

        # Vẽ nhanh toàn bộ nền tĩnh từ QPixmap cache (chỉ vẽ lại khi thay đổi kích thước/thang đo/ngưỡng)
        backdrop = self._get_static_backdrop(w, h, display_max_range, ring_step, warn_d, danger_d)
        painter.drawPixmap(0, 0, backdrop)

        # 7. Vẽ các mục tiêu quan trắc thực tế (Không dùng glow, không dùng neon)
        in_range_targets = []
        for t in self.targets:
            if not t.valid or t.y_m < 0.0 or t.distance_m > display_max_range:
                continue
            eff_x = -t.x_m if (self.invert_x and not self.calibrated_replay) else t.x_m
            ang_deg = abs(math.degrees(math.atan2(eff_x, max(t.y_m, 1e-6))))
            if ang_deg <= 62.0:
                in_range_targets.append(t)

        # Khi mô phỏng điểm dày (nuScenes), gom cụm theo không gian để tránh nhiễu 50+ chấm trùng lặp
        if self.simulation_mode and not self.calibrated_replay and len(in_range_targets) > 10:
            in_range_targets = self._cluster_dense_targets(
                in_range_targets,
                max_display=12,
                cluster_radius_m=3.5 if display_max_range >= 30.0 else 2.0,
                selected_id=self.selected_target_id,
            )

        # Vùng cấm đè chữ (bảng chú giải, badge thang đo, biểu tượng Radar ở gốc)
        occupied_rects = [
            QRect(8, 8, 175, 74),
            QRect(int(origin_x - 45), int(origin_y - 18), 90, 44),
        ]
        if display_max_range > RADAR_MAX_RANGE_M:
            occupied_rects.append(QRect(max(8, w - 154), 8, 146, 34))

        # Sắp xếp ưu tiên vẽ nhãn: mục tiêu chọn -> gần nhất
        draw_order = sorted(
            in_range_targets,
            key=lambda item: (0 if item.target_id == self.selected_target_id else 1, float(item.distance_m)),
        )
        label_font = QFont("Segoe UI", 9)
        fm = QFontMetrics(label_font)
        max_labels = 3 if self.simulation_mode else len(draw_order)
        labels_drawn = 0

        for t in draw_order:
            eff_x = -t.x_m if (self.invert_x and not self.calibrated_replay) else t.x_m
            tx_px = origin_x + (eff_x * scale)
            ty_px = origin_y - (t.y_m * scale)

            # Màu trạng thái theo 3 mức chuẩn (vật đứng yên không bao giờ ra Đỏ)
            closing_v = getattr(t, 'closing_speed_mps', None)
            eff_closing = closing_v if closing_v is not None else (-t.speed_kmh / 3.6)
            is_closing = eff_closing > min_closing
            is_in_lane = abs(float(t.x_m)) <= 1.8 if t.distance_m >= danger_d else True
            is_ttc_danger = (t.ttc_sec is not None and 0.0 < t.ttc_sec < danger_ttc and is_in_lane)
            is_dist_danger = (t.distance_m < danger_d and is_closing)

            if is_closing and (is_ttc_danger or is_dist_danger):
                raw_sev = AlertSeverity.DANGER
            elif t.distance_m < warn_d or (t.ttc_sec is not None and 0.0 < t.ttc_sec < warn_ttc and is_closing and is_in_lane):
                raw_sev = AlertSeverity.WARN
            else:
                raw_sev = AlertSeverity.SAFE

            if (
                self._held_primary_id is not None
                and t.target_id == self._held_primary_id
                and self._held_alert_state in SEVERITY_LEVELS
                and getattr(t, "in_ego_path", True)
                and SEVERITY_LEVELS[self._held_alert_state] > SEVERITY_LEVELS[raw_sev]
            ):
                raw_sev = self._held_alert_state

            if raw_sev == AlertSeverity.DANGER:
                core_color = QColor(231, 76, 60)   # #E74C3C - Nguy cơ va chạm
            elif raw_sev == AlertSeverity.WARN:
                core_color = QColor(243, 156, 18)  # #F39C12 - Vùng cảnh báo vàng
            else:
                core_color = QColor(46, 204, 113)  # #2ECC71 - An toàn

            # Vệt quỹ đạo chuyển động mờ dần trong ~1.8s gần nhất (Trajectory Trail)
            trail = self._trails.get(t.target_id)
            if trail and len(trail) >= 2:
                pts_px = []
                for hx, hy, _hts in trail:
                    heff_x = -hx if (self.invert_x and not self.calibrated_replay) else hx
                    pts_px.append(QPointF(origin_x + heff_x * scale, origin_y - hy * scale))
                n_seg = len(pts_px) - 1
                for si in range(n_seg):
                    frac = (si + 1) / float(n_seg)
                    tr_col = QColor(core_color.red(), core_color.green(), core_color.blue(), int(35 + 145 * frac))
                    painter.setPen(QPen(tr_col, 1.2 + 1.4 * frac, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
                    painter.drawLine(pts_px[si], pts_px[si + 1])

            # Nếu mục tiêu đang được chọn: vẽ vòng viền trắng nét liền mảnh
            if t.target_id == self.selected_target_id:
                painter.setPen(QPen(QColor(255, 255, 255), 1.5, Qt.PenStyle.SolidLine))
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.drawEllipse(QPointF(tx_px, ty_px), 12, 12)

            # Điểm mục tiêu đặc sắc nét (không quầng sáng glow)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(core_color)
            painter.drawEllipse(QPointF(tx_px, ty_px), 5, 5)

            # Véc-tơ vận tốc (đường thẳng chỉ hướng di chuyển khi thực sự chuyển động)
            if abs(eff_closing) >= min_closing or abs(t.speed_kmh) >= 0.5:
                vel_len = min(32, max(10, int(abs(t.speed_kmh) * 1.2)))
                angle_to_origin = math.atan2(origin_y - ty_px, origin_x - tx_px)
                if t.speed_kmh > 0:
                    angle_to_origin += math.pi

                arrow_end_x = tx_px + vel_len * math.cos(angle_to_origin)
                arrow_end_y = ty_px + vel_len * math.sin(angle_to_origin)

                painter.setPen(QPen(core_color, 1.5))
                painter.drawLine(QPointF(tx_px, ty_px), QPointF(arrow_end_x, arrow_end_y))

            # Nhãn thông số có kiểm tra va chạm 2D để tuyệt đối không đè chữ lên nhau
            if labels_drawn < max_labels or t.target_id == self.selected_target_id:
                speed_txt = format_operator_speed(t.speed_kmh, closing_v)
                dist_txt = f"{t.distance_m:.1f} m"
                if self.simulation_mode and display_max_range > RADAR_MAX_RANGE_M:
                    lbl_full = f"#{t.target_id}: {dist_txt}" if speed_txt == "Đứng yên" else f"#{t.target_id}: {dist_txt} ({speed_txt})"
                else:
                    lbl_full = f"Đối tượng {t.target_id}: {dist_txt}" if speed_txt == "Đứng yên" else f"Đối tượng {t.target_id}: {dist_txt} ({speed_txt})"

                tw = fm.horizontalAdvance(lbl_full) + 8
                th = fm.height() + 2
                candidates = [
                    (int(tx_px + 9), int(ty_px - 4)),
                    (int(tx_px + 9), int(ty_px + th)),
                    (int(tx_px - tw - 6), int(ty_px - 4)),
                    (int(tx_px - tw - 6), int(ty_px + th)),
                    (int(tx_px + 9), int(ty_px - th - 6)),
                ]
                chosen_pos = None
                for cx, cy in candidates:
                    crect = QRect(cx - 2, cy - fm.ascent() - 1, tw + 4, th + 2)
                    if crect.left() < 6 or crect.right() > w - 6 or crect.top() < 6 or crect.bottom() > h - 6:
                        continue
                    if not any(crect.intersects(r) for r in occupied_rects):
                        chosen_pos = (cx, cy, crect)
                        break

                if chosen_pos is not None:
                    cx, cy, crect = chosen_pos
                    painter.setPen(QColor(241, 245, 249))
                    painter.setFont(label_font)
                    painter.drawText(cx, cy, lbl_full)
                    occupied_rects.append(crect)
                    labels_drawn += 1

        # 7. Lớp phủ mờ khi chưa kích hoạt giám sát
        if not getattr(self, "is_monitoring", False):
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(15, 23, 42, 190))
            painter.drawPie(int(origin_x - max_r_px), int(origin_y - max_r_px), 
                            int(max_r_px * 2), int(max_r_px * 2), 30 * 16, 120 * 16)
            
            painter.setPen(QColor(148, 163, 184))
            font_overlay = QFont("Segoe UI", 10, QFont.Weight.Bold)
            painter.setFont(font_overlay)
            overlay_rect = QRectF(origin_x - 130, origin_y - max_r_px * 0.55, 260, 48)
            painter.drawText(overlay_rect, Qt.AlignmentFlag.AlignCenter, "Chưa có dữ liệu radar\n(Hệ thống đang dừng)")
