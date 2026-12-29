"""Kiểm thử đường đo thật từ tracker đến camera, bản đồ và cảnh báo, không cần thiết bị."""
import time
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
import pytest

import ui_monitoring as ui
from alert_engine import AlertSeverity, AlertStateMachine, IncidentAggregator
from detector_worker import Detection
from fusion_engine import FusionEngine
from radar_parser import RadarTarget, RadarTracker


PERSON = Detection(460, 100, 820, 690, .92, 0, "Người", track_id=11)
BOOK = Detection(550, 260, 730, 480, .8, 28, "Sách", track_id=22)


def radar(distance, tid=1, speed=0.0):
    return RadarTarget(tid, 0., distance, speed_kmh=-3.6 * speed,
                       closing_speed_mps=speed, age_frames=8)


class Monitor(ui.MonitoringMixin):
    """Dùng logic thật, thay thiết bị, loa và các widget bằng đối tượng ghi nhận cuộc gọi."""
    def __init__(self):
        self.now = 100.
        self._calibrated_replay = False
        self._cam_vis_state = ("NORMAL", 100., 100.)
        self._last_radar_rx_t = self._last_camera_t = 0.
        self._raw_fusion_targets = []
        self._verified_radar_ids = {}
        self.show_radar_only_obstacles = False
        self._last_telemetry_render_t = 0.
        self._last_telemetry_sev = self.selected_target_id = None
        self.fusion_engine = FusionEngine(hfov_deg=65., invert_radar_x=False)
        self.warn_dist, self.warn_ttc, self.danger_dist, self.danger_ttc = 3.5, 3., 1., 1.8
        self.alert_state_machine = AlertStateMachine(dict(
            danger_distance_m=1., warn_distance_m=3.5, danger_ttc_sec=1.8, warn_ttc_sec=3.))
        self.incident_aggregator = IncidentAggregator()
        self._finalize_and_queue_incident = Mock()
        self._count_rendered_frame = self._present_frame_to_view = Mock()
        self._is_admin_session = lambda: False
        for name in ("radar_canvas", "sound_worker", "status_banner", "status_reason_label",
                     "lbl_telemetry", "obstacle_count_label", "camera_view", "flash_timer"):
            setattr(self, name, Mock())
        self.flash_timer.isActive.return_value = False

    def frame(self, targets, detections, radar_age=0., det_age=0.):
        self.now += .1
        self.current_frame = np.zeros((720, 1280, 3), dtype=np.uint8)
        self._last_vis_check_t = self._last_camera_t = self.current_depth_ts = self.now
        self._last_det_frame_ts = self.now - det_age
        self.current_detections = detections
        self.current_depth_map = np.full((224, 224), 10., np.float32)
        if BOOK in detections:
            self.current_depth_map[80:150, 95:130] = 24.
        if targets is not None:
            self._on_radar_targets_ready(targets, self.now - radar_age)
        self._render_fused_frame(self.current_frame, detections)
        return {o.detection.track_id: o.radar_target.distance_m
                for o in self.current_fused_objects if o.is_associated}

    @property
    def canvas_distances(self):
        return [t.distance_m for t in self.radar_canvas.update_targets.call_args.args[0]]


@pytest.fixture
def monitor(monkeypatch):
    m = Monitor()
    monkeypatch.setattr(ui, "time", SimpleNamespace(
        monotonic=lambda: m.now, time=lambda: m.now, strftime=time.strftime))
    return m


@pytest.mark.parametrize("reverse", [False, True])
def test_two_radars_one_person_is_not_first_match(monitor, reverse):
    points = [radar(2.), radar(.8, 2, .4)]
    if reverse:
        points.reverse()
    assert monitor.frame(points, [PERSON]) == {}
    assert monitor.canvas_distances == []
    assert monitor.current_fused_objects[0].threat_level == "UNMEASURED"
    assert monitor.status_banner.setText.call_args.args == ("CHƯA XÁC NHẬN",)
    assert monitor.frame(points, [PERSON, BOOK]) == {11: 2., 22: .8}


def test_book_and_alert_use_same_measurement(monitor):
    assert monitor.frame([radar(2.)], [PERSON]) == {11: 2.}
    assert monitor.frame([radar(2.)], [PERSON, BOOK]) == {11: 2.}
    assert monitor.frame([radar(1.4)], [PERSON, BOOK]) == {22: 1.4}
    assert monitor.canvas_distances == [1.4]
    assert monitor.frame([radar(.8, speed=.4)], [PERSON, BOOK]) == {22: .8}
    assert monitor.canvas_distances == [.8]
    assert monitor._last_alert_state == AlertSeverity.DANGER
    monitor.sound_worker.set_severity.assert_called_with(AlertSeverity.DANGER)
    assert monitor.current_fused_objects[0].threat_level == "DANGER"
    assert "0.80" in monitor.lbl_telemetry.setText.call_args.args[0]


def test_remove_book_never_transfers_predicted_range(monitor):
    tracker = RadarTracker(association_gate_m=.5, confirm_frames=3, max_missed_frames=5,
                           smoothing_alpha=.4, min_closing_speed_mps=.3)
    for i in range(24):
        held = 6 <= i < 15
        points = tracker.update([radar(1.4 if held else 2.)], timestamp=10 + i * .1)
        result = monitor.frame(points, [PERSON, BOOK] if held else [PERSON])
        if i == 5:
            assert result == {11: 2.}
        if 8 <= i < 15:
            assert result == {22: 1.4}
        if i in (15, 16):
            assert any(t.missed_frames for t in points)
            assert not result and not monitor.canvas_distances
        if i >= 17:
            assert result == {11: 2.}


@pytest.mark.parametrize("state", ["NORMAL", "LOW_LIGHT", "FOG_BLUR"])
def test_watchdog_without_sensor_callbacks_and_recovery(monitor, state):
    monitor._cam_vis_state = (state, 5., 10.)
    monitor.frame([radar(.8, speed=.4)], [PERSON])
    assert monitor.canvas_distances == [.8]
    for _ in range(100):
        monitor.now += .1
        monitor._check_live_timeout()
    assert monitor.canvas_distances == [] and monitor._last_obs_count == 0
    assert not monitor.current_fused_objects and not monitor._raw_fusion_targets
    monitor.sound_worker.set_severity.assert_called_with(AlertSeverity.SAFE)
    assert monitor.status_banner.setText.call_args.args == ("CHƯA XÁC NHẬN",)
    assert monitor.frame([radar(2.)], [PERSON]) == {11: 2.}
    assert monitor.canvas_distances == [2.]
    assert not monitor._measurement_notice


@pytest.mark.parametrize("state", ["NORMAL", "LOW_LIGHT", "FOG_BLUR"])
def test_expired_radar_with_camera_still_running(monitor, state):
    monitor._cam_vis_state = (state, 5., 10.)
    monitor.frame([radar(2.)], [PERSON])
    assert monitor.frame([radar(2.)], [PERSON], radar_age=.4) == {}
    assert not monitor.canvas_distances and not monitor._last_obs_count
    assert monitor.current_fused_objects[0].threat_level == "UNMEASURED"


def test_stale_detection_and_predicted_camera_box(monitor):
    monitor.frame([radar(2.)], [PERSON])
    assert not monitor.frame([radar(2.)], [PERSON], det_age=.4)
    assert not monitor.canvas_distances
    assert not monitor.frame([radar(2.)], [replace(PERSON, missed_frames=1)])
    assert not monitor.canvas_distances


def test_standing_on_saved_background_30_seconds(tmp_path):
    from radar_parser import BackgroundModel, RadarPipeline
    bg = BackgroundModel(storage_path=str(tmp_path / "bg.json"))
    bg.calibrate(duration_s=5., frames=[[radar(2.)] for _ in range(100)])
    assert bg.is_background(radar(2.))
    pipe = RadarPipeline(cfg={"auto_background_enabled": True}, background_model=bg)
    for i in range(300):
        tracks = pipe.process_raw_targets([radar(2.)], timestamp=100. + .1*i)
        if i >= 3:
            assert len(tracks) == 1 and tracks[0].distance_m == pytest.approx(2.)
            assert tracks[0].missed_frames == 0
    pipe.reload_config({"keep_static_targets": False})
    pipe.process_raw_targets([radar(2.)], timestamp=131.)
    assert pipe.last_raw_status[0]["status"] == "trùng nền"


def test_person_still_visible_when_radar_stops(monitor):
    monitor.frame([radar(2.)], [PERSON])
    for i in range(6):
        monitor.frame(None, [PERSON])
        monitor._check_live_timeout()
    assert monitor.canvas_distances == []
    assert monitor.obstacle_count_label.setText.call_args.args == ("Camera: 1 · Đã đo: 0",)
    assert "Người" in monitor.lbl_telemetry.setText.call_args.args[0]
    assert "2.00" not in monitor.lbl_telemetry.setText.call_args.args[0]
    assert monitor.current_fused_objects[0].display_label == "Người"
    assert monitor.frame([radar(1.7)], [PERSON]) == {11: 1.7}


def test_near_returns_no_fake_metres(monitor):
    for i in range(2):
        monitor._on_raw_status_ready([{"target": radar(.3), "status": "dưới min_range"}])
        monitor.frame([], [])
    assert not monitor.canvas_distances
    assert "dưới ngưỡng" in monitor._measurement_notice
    assert monitor.status_banner.setText.call_args.args == ("CHƯA XÁC NHẬN",)
    for i in range(6):
        monitor._on_raw_status_ready([{"target": radar(-.2), "status": "dưới min_range"}])
        monitor.frame([], [])
    assert not monitor._measurement_notice


@pytest.mark.parametrize("state", ["LOW_LIGHT", "FOG_BLUR"])
def test_camera_first_when_lens_is_covered(monitor, state):
    monitor._cam_vis_state = (state, 5., 10.)
    monitor.frame([radar(.6)], [])
    assert not monitor.canvas_distances
    assert "tầm nhìn" in monitor._measurement_notice
    monitor.show_radar_only_obstacles = True
    monitor.frame([radar(.6)], [])
    assert monitor.canvas_distances == [.6]


def test_depth_static_no_label_no_distance(monitor):
    from static_obstacles import StaticForeground
    z = np.ones((224, 224), dtype=np.float32)
    z[70:140, 95:125] = 9.
    s = StaticForeground()
    for _ in range(5):
        assert not s.detect(z, 1., 1., (720, 1280), [])
    assert not s.detect(z, 1.1, 1.1, (720, 1280), [PERSON])
    boxes = s.detect(z, 1.2, 1.2, (720, 1280), [])
    assert len(boxes) == 1
    visual = monitor._visual_only(boxes[0])
    assert visual.display_label == "Vật cản" and visual.radar_target is None
    assert not s.detect(z, 1.2, 2., (720, 1280), [])
    for t in (3., 3.1, 3.2):
        assert not s.detect(np.ones_like(z), t, t, (720, 1280), [])
        assert not s.detect(z * np.nan, t + .01, t + .01, (720, 1280), [])


def test_speed_and_ttc_use_closing_speed_when_raw_is_nearly_zero():
    from config import format_speed_status
    assert format_speed_status(-.2, .49) == "Tiến lại gần 1.8 km/h"
    assert format_speed_status(.1, 0.) == "Đứng yên"


@pytest.mark.parametrize("class_id,name", [(0, "Người"), (16, "Thùng hộp"), (17, "Cặp / Balo"), (28, "Sách")])
def test_named_stationary_obstacles_remain_measured(monitor, class_id, name):
    det = replace(PERSON, class_id=class_id, class_name=name)
    for _ in range(15):
        assert monitor.frame([radar(2.1)], [det]) == {11: 2.1}
        assert monitor.canvas_distances == [2.1]
        assert monitor._camera_names == (name,)
    assert monitor.frame([], [det]) == {}
    assert monitor._camera_names == (name,) and not monitor.canvas_distances
