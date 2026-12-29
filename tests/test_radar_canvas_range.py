# -*- coding: utf-8 -*-
from types import SimpleNamespace
from alert_engine import AlertStateMachine, AlertSeverity
from radar_canvas import RadarCanvas
from radar_parser import RadarTarget


def _t(dist: float, valid: bool = True):
    return SimpleNamespace(distance_m=dist, valid=valid)


def test_live_mode_keeps_hlk_ld2450_range():
    assert RadarCanvas._compute_display_range_and_step([_t(2.5)], simulation_mode=False) == (4.0, 1)
    assert RadarCanvas._compute_display_range_and_step([_t(5.2)], simulation_mode=False) == (6.0, 1)
    # Live mode never stretches beyond 6m from noisy far outliers
    assert RadarCanvas._compute_display_range_and_step([_t(25.0)], simulation_mode=False) == (6.0, 1)


def test_simulation_mode_auto_scales_cleanly():
    assert RadarCanvas._compute_display_range_and_step([_t(5.0)], simulation_mode=True) == (6.0, 1)
    assert RadarCanvas._compute_display_range_and_step([_t(5.0), _t(22.0), _t(180.0)], simulation_mode=True) == (30.0, 10)
    assert RadarCanvas._compute_display_range_and_step([_t(45.0), _t(72.0)], simulation_mode=True) == (80.0, 20)
    assert RadarCanvas._compute_display_range_and_step([_t(110.0)], simulation_mode=True) == (120.0, 20)


def test_alert_state_machine_long_range_ttc_matches_fusion():
    sm = AlertStateMachine(cfg={
        "warn_distance_m": 3.5,
        "warn_ttc_sec": 3.0,
        "danger_distance_m": 1.8,
        "danger_ttc_sec": 1.8,
        "min_closing_speed_mps": 0.3,
    })
    approaching_far = RadarTarget(
        1, x_m=-1.2, y_m=9.1, speed_kmh=-27.9, valid=True,
        closing_speed_mps=7.75, ttc_sec=1.2
    )
    state, primary, _ = sm.evaluate([approaching_far], timestamp=10.0)
    assert state == AlertSeverity.DANGER
    assert primary.target_id == 1

    # Mục tiêu ven đường ngoài hành lang phía trước (|x| > 1.8m) ở cự ly 3.2m chỉ WARN (không báo động ĐỎ giả)
    sm_side = AlertStateMachine(cfg={
        "warn_distance_m": 3.5,
        "warn_ttc_sec": 3.0,
        "danger_distance_m": 1.8,
        "danger_ttc_sec": 1.8,
        "min_closing_speed_mps": 0.3,
    })
    roadside_curb = RadarTarget(
        2, x_m=-2.6, y_m=1.9, speed_kmh=-18.6, valid=True,
        closing_speed_mps=5.17, ttc_sec=0.6
    )
    state_curb, _, _ = sm_side.evaluate([roadside_curb], timestamp=11.0)
    assert state_curb == AlertSeverity.WARN

    # Ở cự ly xa >= 3.5m ngoài hành lang (|x| > 1.8m) phải hoàn toàn SAFE
    roadside_pole = RadarTarget(
        3, x_m=4.9, y_m=7.0, speed_kmh=-28.5, valid=True,
        closing_speed_mps=7.9, ttc_sec=1.08
    )
    sm_far = AlertStateMachine(cfg={
        "warn_distance_m": 3.5,
        "warn_ttc_sec": 3.0,
        "danger_distance_m": 1.8,
        "danger_ttc_sec": 1.8,
        "min_closing_speed_mps": 0.3,
    })
    state_side, _, _ = sm_far.evaluate([roadside_pole], timestamp=12.0)
    assert state_side == AlertSeverity.SAFE


def test_dense_cloud_clustering_caps_and_keeps_selected():
    pts = [
        RadarTarget(i, x_m=(i % 4) * 0.4, y_m=10.0 + (i // 4) * 0.5, speed_kmh=0.0, valid=True)
        for i in range(40)
    ]
    kept = RadarCanvas._cluster_dense_targets(pts, max_display=12, cluster_radius_m=3.5, selected_id=35)
    assert len(kept) <= 12
    assert any(t.target_id == 35 for t in kept)


def test_alert_state_machine_reset_clears_hold():
    sm = AlertStateMachine(cfg={"warn_distance_m": 3.5, "danger_distance_m": 1.8, "danger_ttc_sec": 1.8, "min_closing_speed_mps": 0.3})
    rushing = RadarTarget(1, x_m=0.0, y_m=1.0, speed_kmh=-10.0, valid=True, closing_speed_mps=2.8, ttc_sec=0.35, age_frames=5)
    state, _, _ = sm.evaluate([rushing], timestamp=10.0)
    assert state == AlertSeverity.DANGER
    sm.reset()
    state_after, _, _ = sm.evaluate([], timestamp=10.1)
    assert state_after == AlertSeverity.SAFE
    assert sm.blind_zone_active is False


def test_calibrated_csv_supports_radar_only_targets(tmp_path):
    from simulation_player import SimulationPlayer
    csv_file = tmp_path / "rain_radar_only.csv"
    csv_file.write_text(
        "t_ms,id,x_m,y_m,speed_kmh,frame_index,bbox_x1,bbox_y1,bbox_x2,bbox_y2,radar_u,class_name,nexar_video_estimate,nexar_path_overlap\n"
        "100,2,-1.8,9.0,1.5,3,0.00,0.00,0.00,0.00,520.0,RADAR_ONLY,1,0\n",
        encoding="utf-8",
    )
    sp = SimulationPlayer()
    sp.load_radar_csv(str(csv_file), fps_override=30.0)
    assert sp.calibrated_replay is True
    tgts = sp.radar_timeline.get(3, [])
    assert len(tgts) == 1
    assert tgts[0].detection is None
    assert tgts[0].valid is True
    assert tgts[0].y_m == 9.0


def test_ensure_window_resizable_preserves_hwnd_and_icon(monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    from PyQt6.QtWidgets import QApplication, QMainWindow
    from main import _load_app_icon
    from ui_helpers import ensure_window_resizable

    app = QApplication.instance() or QApplication([])
    ic = _load_app_icon()
    assert not ic.isNull()
    win = QMainWindow()
    win.setWindowIcon(ic)
    wid_before = int(win.winId())
    ensure_window_resizable(win)
    wid_after = int(win.winId())
    assert wid_before == wid_after
    assert not win.windowIcon().isNull()


def test_resolve_live_radar_port_refreshes_when_stale(monkeypatch):
    import ui_monitoring
    from types import SimpleNamespace

    monkeypatch.setattr(ui_monitoring, "get_available_ports", lambda: ["COM5"])

    class DummyCombo:
        def __init__(self, text):
            self._text = text
        def currentText(self):
            return self._text
        def set_items_com5(self):
            self._text = "COM5"

    combo = DummyCombo("Không tìm thấy COM")
    dummy = SimpleNamespace(
        combo_ports=combo,
        _refresh_ports=combo.set_items_com5,
    )
    resolved = ui_monitoring.MonitoringMixin._resolve_live_radar_port(dummy, "Không tìm thấy COM")
    assert resolved == "COM5"


def test_db_proxy_cursor_fetchall_returns_list():
    import database

    class TupleCursor:
        def fetchall(self):
            return ((1, "a"), (2, "b"))

    cur = database.DBProxyCursor(TupleCursor(), is_mysql=True)
    res = cur.fetchall()
    assert isinstance(res, list)
    assert res == [(1, "a"), (2, "b")]


def test_on_new_incident_saved_handles_tuple_audit_records():
    from types import SimpleNamespace
    import ui_audit_settings

    class DummyTable:
        def __init__(self):
            self.rows = []
        def insertRow(self, idx):
            self.rows.insert(idx, {})
        def removeRow(self, idx):
            self.rows.pop(idx)
        def rowCount(self):
            return len(self.rows)
        def setItem(self, r, c, item):
            self.rows[r][c] = item
        def setCellWidget(self, r, c, widget):
            self.rows[r][c] = widget

    hot_tbl = DummyTable()
    aud_tbl = DummyTable()
    dummy = SimpleNamespace(
        user_session={"username": "ngoquangthe123", "role": "operator", "id": 2},
        hot_log_table=hot_tbl,
        audit_table=aud_tbl,
        audit_records=((10, "old"),),
        _create_severity_badge_widget=lambda sev: sev,
    )
    inc = {
        "id": 99,
        "start_time": "2026-12-19 14:35:00",
        "end_time": "2026-12-19 14:35:03",
        "object_type": "Người",
        "min_distance_m": 1.1,
        "max_speed_kmh": 4.2,
        "closing_speed_mps": 1.1,
        "speed_kmh_raw": -4.2,
        "min_ttc_sec": 1.0,
        "max_severity": "Nguy cơ va chạm",
        "image_path": "",
        "notes": "",
        "user_id": 2,
        "username": "ngoquangthe123",
    }
    ui_audit_settings.AuditSettingsMixin._on_new_incident_saved(dummy, inc)
    assert isinstance(dummy.audit_records, list)
    assert len(dummy.audit_records) == 2
    assert aud_tbl.rows[0][0].text() == "#99"
    assert aud_tbl.rows[0][3].text() == "Người"


def test_incident_aggregator_upgrades_unknown_object_type():
    from alert_engine import IncidentAggregator, AlertSeverity
    from types import SimpleNamespace

    agg = IncidentAggregator(cooldown_sec=2.0)
    t = SimpleNamespace(valid=True, distance_m=1.2, ttc_sec=1.1, speed_kmh=-4.0, closing_speed_mps=1.1)
    agg.update(AlertSeverity.DANGER, [t], timestamp=1.0, object_type="Chưa xác định")
    assert agg.current_incident.object_type == "Chưa xác định"
    agg.update(AlertSeverity.DANGER, [t], timestamp=1.2, object_type="Người")
    assert agg.current_incident.object_type == "Người"


def test_async_logger_stop_flushes_pending_save(monkeypatch):
    import async_logger
    import database

    saved = []
    monkeypatch.setattr(database, "insert_incident", lambda **kw: saved.append(kw) or 123)
    worker = async_logger.AsyncLogWorker()
    worker.queue_save_incident({
        "start_time": "2026-12-19 14:35:00",
        "end_time": "2026-12-19 14:35:01",
        "max_severity": "Nguy cơ va chạm",
        "object_type": "Người",
        "min_distance_m": 1.1,
    })
    worker.stop(timeout_sec=2.0)
    assert len(saved) == 1
    assert saved[0]["object_type"] == "Người"


def test_draw_fused_annotations_hides_camera_only_when_disabled():
    import numpy as np
    from detector_worker import Detection
    from fusion_engine import FusedObject, draw_fused_annotations

    frame = np.zeros((240, 320, 3), dtype=np.uint8)
    cam_only = FusedObject(
        id=-1,
        detection=Detection(40, 40, 120, 180, 0.7, 0, "Người", track_id=1),
        radar_target=None,
        projected_px=None,
        is_associated=False,
        threat_level="SAFE",
        threat_color_bgr=(140, 140, 140),
        display_label="Người (Chờ radar)",
        sensor_mode="CAMERA_ONLY",
    )
    out = draw_fused_annotations(frame, [cam_only], show_camera_only=False)
    assert np.array_equal(out, frame)


def test_live_mode_saves_only_danger_once_when_single_object_stops(monkeypatch):
    import numpy as np
    from types import SimpleNamespace
    from alert_engine import AlertSeverity, IncidentRecord
    import ui_monitoring

    snapshots = []
    saved_incs = []

    class DummyLogger:
        def queue_snapshot_capture(self, frame, incident_id, info):
            snapshots.append((incident_id, info))
            return f"captures/snap_{incident_id}.jpg"
        def queue_save_incident(self, d):
            saved_incs.append(d)

    tgt_slow = SimpleNamespace(valid=True, distance_m=0.8, speed_kmh=0.0, closing_speed_mps=0.0, ttc_sec=None)
    tgt_move = SimpleNamespace(valid=True, distance_m=1.1, speed_kmh=-4.5, closing_speed_mps=1.25, ttc_sec=0.88)

    dummy = SimpleNamespace(
        current_frame=np.zeros((120, 160, 3), dtype=np.uint8),
        current_targets=[tgt_slow],
        alert_state_machine=SimpleNamespace(min_closing_speed_mps=0.3),
        async_logger=DummyLogger(),
        user_session={"id": 1, "username": "admin"},
    )
    ui_monitoring.MonitoringMixin._reset_live_incident_state(dummy)

    # 1. WARN-only incident must NEVER be saved even when stopped
    inc_warn = IncidentRecord(id=1, object_type="Người", max_severity=AlertSeverity.WARN, min_distance_m=0.8)
    ui_monitoring.MonitoringMixin._maybe_save_live_incident_now(
        dummy, inc_warn, AlertSeverity.WARN, tgt_slow, "Người", "", mono_now=10.0
    )
    ui_monitoring.MonitoringMixin._maybe_save_live_incident_now(
        dummy, inc_warn, AlertSeverity.WARN, tgt_slow, "Người", "", mono_now=10.6
    )
    assert len(saved_incs) == 0

    # 2. Single object enters DANGER while moving -> wait until it stops after collision
    inc_danger = IncidentRecord(
        id=2,
        start_time="2026-12-19 14:58:00",
        object_type="Người",
        max_severity=AlertSeverity.DANGER,
        min_distance_m=1.1,
        max_speed_kmh=4.5,
        speed_kmh_raw=-4.5,
        closing_speed_mps=1.25,
        min_ttc_sec=0.88,
    )
    dummy.current_targets = [tgt_move]
    ui_monitoring.MonitoringMixin._maybe_save_live_incident_now(
        dummy, inc_danger, AlertSeverity.DANGER, tgt_move, "Người", "", mono_now=20.0
    )
    assert len(saved_incs) == 0

    # 3. Single object stops after collision -> saves exactly 1 snapshot + 1 DANGER record after 0.4s
    dummy.current_targets = [tgt_slow]
    ui_monitoring.MonitoringMixin._maybe_save_live_incident_now(
        dummy, inc_danger, AlertSeverity.WARN, tgt_slow, "Người", "", mono_now=20.2
    )
    assert len(saved_incs) == 0
    ui_monitoring.MonitoringMixin._maybe_save_live_incident_now(
        dummy, inc_danger, AlertSeverity.WARN, tgt_slow, "Người", "", mono_now=20.65
    )
    assert len(saved_incs) == 1
    assert saved_incs[0]["max_severity"] == AlertSeverity.DANGER
    assert snapshots[0][1]["severity"] == AlertSeverity.DANGER

    # 4. Same stopped object stays there -> never saves duplicate photos
    ui_monitoring.MonitoringMixin._maybe_save_live_incident_now(
        dummy, inc_danger, AlertSeverity.WARN, tgt_slow, "Người", "", mono_now=25.0
    )
    assert len(saved_incs) == 1

    # 5. Finalizing same incident does not duplicate-save
    dummy._reset_peak_incident_snapshot = lambda: None
    ui_monitoring.MonitoringMixin._finalize_and_queue_incident(dummy, inc_danger)
    assert len(saved_incs) == 1


def test_sync_bidirectional_pair_merges_without_duplicates(tmp_path):
    import sqlite3
    import database

    sq_path = tmp_path / "sq.db"
    my_path = tmp_path / "my_mock.db"
    sq_conn = sqlite3.connect(str(sq_path))
    my_raw = sqlite3.connect(str(my_path))
    database._init_sqlite_schema(sq_conn)
    database._init_sqlite_schema(my_raw)
    my_conn = database.DBProxyConnection(my_raw, is_mysql=False)

    # Seed users with different IDs across the two DBs
    sq_conn.execute(
        "INSERT INTO users (id, username, password_hash, salt, full_name, role, created_at) VALUES (3, 'ngoquangthe123', 'h', 's', 'The', 'operator', '2026-12-19')"
    )
    my_raw.execute(
        "INSERT INTO users (id, username, password_hash, salt, full_name, role, created_at) VALUES (2, 'ngoquangthe123', 'h', 's', 'The', 'operator', '2026-12-19')"
    )
    # Record 1 only in SQLite (offline capture)
    sq_conn.execute(
        "INSERT INTO incidents (start_time, end_time, max_severity, object_type, min_distance_m, min_ttc_sec, max_speed_kmh, image_path, notes, created_at, closing_speed_mps, speed_kmh_raw, user_id, username) "
        "VALUES ('2026-12-19 15:00:00', '2026-12-19 15:00:02', 'Nguy cơ va chạm', 'Người', 1.1, 0.9, 4.0, 'captures/a.jpg', '', '2026-12-19 15:00:02', 1.1, -4.0, 3, 'ngoquangthe123')"
    )
    # Record 2 only in MySQL (earlier online capture)
    my_raw.execute(
        "INSERT INTO incidents (start_time, end_time, max_severity, object_type, min_distance_m, min_ttc_sec, max_speed_kmh, image_path, notes, created_at, closing_speed_mps, speed_kmh_raw, user_id, username) "
        "VALUES ('2026-12-19 14:40:19', '2026-12-19 14:40:20', 'Nguy cơ va chạm', 'Người', 0.52, NULL, 0.0, 'captures/b.jpg', '', '2026-12-19 14:40:20', 0.0, 0.0, 2, 'ngoquangthe123')"
    )
    sq_conn.commit()
    my_raw.commit()

    stats1 = database._sync_bidirectional_pair(sq_conn, my_conn)
    assert stats1["inc_to_my"] == 1
    assert stats1["inc_to_sq"] == 1

    # Running a second time produces zero duplicates
    stats2 = database._sync_bidirectional_pair(sq_conn, my_conn)
    assert stats2["inc_to_my"] == 0
    assert stats2["inc_to_sq"] == 0

    sq_rows = sq_conn.execute("SELECT user_id, username, image_path FROM incidents ORDER BY start_time").fetchall()
    my_rows = my_raw.execute("SELECT user_id, username, image_path FROM incidents ORDER BY start_time").fetchall()
    assert len(sq_rows) == 2 and len(my_rows) == 2
    assert all(r[0] == 3 and r[1] == "ngoquangthe123" for r in sq_rows)
    assert all(r[0] == 2 and r[1] == "ngoquangthe123" for r in my_rows)

    sq_conn.close()
    my_raw.close()


def test_live_radar_filter_hides_unverified_ghost_targets():
    import numpy as np
    from types import SimpleNamespace
    import ui_monitoring

    t1 = SimpleNamespace(target_id=1, valid=True, distance_m=2.0)
    t2 = SimpleNamespace(target_id=2, valid=True, distance_m=3.8)
    dummy = SimpleNamespace(
        check_sim=SimpleNamespace(isChecked=lambda: False),
        _calibrated_replay=False,
        current_frame=np.zeros((120, 160, 3), dtype=np.uint8),
        current_detections=[],
        _cam_vis_state=("NORMAL", 100.0, 100.0),
        _verified_radar_ids={1: 10.0},
        _last_cam_det_t=0.0,
    )
    # Only target 1 (associated with camera person/vehicle) passes when no active detection
    kept = ui_monitoring.MonitoringMixin._filter_live_radar_targets_by_camera(dummy, [t1, t2], now_mono=10.3)
    assert [t.target_id for t in kept] == [1]

    # After 0.8s grace window expires and camera sees nothing, all ghost targets are hidden
    kept_after = ui_monitoring.MonitoringMixin._filter_live_radar_targets_by_camera(dummy, [t1, t2], now_mono=11.0)
    assert kept_after == []

    # Strict Camera-first: even when camera sees a Person elsewhere, unverified radar noise (id=2) stays HIDDEN,
    # while verified target (id=1) passes!
    dummy.current_detections = [SimpleNamespace(class_name="Người")]
    dummy._verified_radar_ids = {1: 11.1}
    kept_with_person = ui_monitoring.MonitoringMixin._filter_live_radar_targets_by_camera(dummy, [t1, t2], now_mono=11.2)
    assert [t.target_id for t in kept_with_person] == [1]

    # When camera is FOG_BLUR or LOW_LIGHT, Radar fallback shows all valid targets
    dummy.current_detections = []
    dummy._last_cam_det_t = 0.0
    dummy._cam_vis_state = ("FOG_BLUR", 10.0, 100.0)
    kept_fog = ui_monitoring.MonitoringMixin._filter_live_radar_targets_by_camera(dummy, [t1, t2], now_mono=12.5)
    assert [t.target_id for t in kept_fog] == [1, 2]


def test_live_snapshot_prefers_peak_frame_with_object_over_empty_frame():
    import numpy as np
    from types import SimpleNamespace
    from alert_engine import AlertSeverity, IncidentRecord
    import ui_monitoring

    captured_frames = []

    class DummyLogger:
        def queue_snapshot_capture(self, frame, incident_id, info):
            captured_frames.append(int(frame[0, 0, 0]))
            return f"captures/snap_{incident_id}.jpg"
        def queue_save_incident(self, d):
            pass

    frame_with_person = np.full((60, 80, 3), 200, dtype=np.uint8)
    frame_empty_room = np.full((60, 80, 3), 10, dtype=np.uint8)
    tgt_slow = SimpleNamespace(valid=True, distance_m=0.4, speed_kmh=0.0, closing_speed_mps=0.0, ttc_sec=None)
    inc = IncidentRecord(id=5, object_type="Người", max_severity=AlertSeverity.DANGER, min_distance_m=0.9)

    dummy = SimpleNamespace(
        current_frame=frame_empty_room,
        current_detections=[],
        current_targets=[tgt_slow],
        alert_state_machine=SimpleNamespace(min_closing_speed_mps=0.3),
        async_logger=DummyLogger(),
        user_session={"id": 1, "username": "admin"},
        _peak_inc_id=5,
        _peak_inc_frame=frame_with_person,
        _peak_inc_has_det=True,
    )
    ui_monitoring.MonitoringMixin._reset_live_incident_state(dummy)
    ui_monitoring.MonitoringMixin._maybe_save_live_incident_now(dummy, inc, AlertSeverity.WARN, tgt_slow, "Người", "", mono_now=1.0)
    ui_monitoring.MonitoringMixin._maybe_save_live_incident_now(dummy, inc, AlertSeverity.WARN, tgt_slow, "Người", "", mono_now=1.5)
    assert captured_frames == [200]


def test_sound_worker_builds_valid_wav_and_plays_via_snd_memory(monkeypatch):
    import sound_worker

    wav_bytes = sound_worker.build_beep_wav_bytes(freq=1600, duration_ms=150)
    assert wav_bytes[:4] == b"RIFF"
    assert wav_bytes[8:12] == b"WAVE"
    assert len(wav_bytes) > 1000

    played = []
    class DummyWinsound:
        SND_MEMORY = 4
        def PlaySound(self, data, flags):
            played.append((len(data), flags))
        def Beep(self, f, d):
            raise AssertionError("Should not fall back to Beep when PlaySound succeeds")

    monkeypatch.setattr(sound_worker, "HAS_WINSOUND", True)
    monkeypatch.setattr(sound_worker, "winsound", DummyWinsound(), raising=False)
    sw = sound_worker.SoundWorker(is_muted=True)
    try:
        sw._play_beep(1600, 150)
    finally:
        sw.stop()
    assert len(played) == 1
    assert played[0][1] == DummyWinsound.SND_MEMORY
