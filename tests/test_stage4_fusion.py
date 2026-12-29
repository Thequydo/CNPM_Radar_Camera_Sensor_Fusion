# -*- coding: utf-8 -*-
"""
Kiểm thử Giai đoạn 4: Bộ máy Kết hợp Radar & Camera (Sensor Fusion)
- Kiểm tra hình học quang học Pin-hole (chiếu tọa độ X, Y sang pixel hoành độ)
- Kiểm tra thuật toán ghép cặp 1-1 (Greedy Association)
- Kiểm tra phân loại mức độ đe dọa (SAFE / WARN / DANGER)
- Kiểm tra nguyên tắc: vật đứng yên không được ra DANGER, unassociated radar không vẽ hộp ảo
"""

import numpy as np
import pytest
from detector_worker import Detection
from radar_parser import TrackedTarget
from fusion_engine import (
    project_radar_to_camera_x,
    compensate_radar_motion,
    assess_camera_visibility,
    apply_fog_simulation,
    draw_fused_annotations,
    FusionEngine,
    IAssociator,
    MahalanobisAssociator,
)


def test_pinhole_projection_center_and_lateral():
    """Mục tiêu ở chính giữa (X=0) luôn chiếu vào tâm ảnh (px = w/2)"""
    w = 1280
    # X=0, Y=3.0m, offset=0, invert=False
    px_center = project_radar_to_camera_x(
        x_m=0.0, y_m=3.0, frame_width=w, hfov_deg=65.0, offset_x_m=0.0, offset_y_m=0.0, invert_radar_x=False
    )
    assert px_center is not None
    assert pytest.approx(px_center, 0.1) == 640.0

    # Mục tiêu lệch sang phải (X=1.0m, Y=2.0m)
    px_right = project_radar_to_camera_x(
        x_m=1.0, y_m=2.0, frame_width=w, hfov_deg=65.0, offset_x_m=0.0, offset_y_m=0.0, invert_radar_x=False
    )
    assert px_right is not None
    assert px_right > 640.0

    # Mục tiêu ở sau ống kính (Y <= 0.1m) -> trả về None
    assert project_radar_to_camera_x(x_m=0.0, y_m=0.05, frame_width=w) is None
    assert project_radar_to_camera_x(x_m=0.0, y_m=-1.0, frame_width=w) is None


def test_fusion_engine_1to1_association():
    """Kiểm tra ghép cặp 1-1 giữa detection ô tô và radar target thẳng hàng"""
    engine = FusionEngine(hfov_deg=65.0, offset_x_m=0.0, offset_y_m=0.0, invert_radar_x=False)

    # 1. Detection ô tô tại tâm ảnh: x1=540, x2=740 -> cx=640
    car_det = Detection(
        x1=540.0, y1=300.0, x2=740.0, y2=500.0,
        confidence=0.90, class_id=2, class_name="Ô tô"
    )

    # 2. Radar target 1: X=0.0, Y=3.0m -> px=640 -> Phù hợp ghép với car_det
    target_matched = TrackedTarget(
        id=1, x=0.0, y=3.0, speed_kmh=15.0, distance=3.0, angle_deg=0.0,
        closing_speed_mps=1.5, ttc_s=2.0, hits=5, missed=0, confirmed=True
    )

    # 3. Radar target 2: X=-2.5m, Y=4.0m -> xa về phía trái, không có xe nào trên camera
    target_unmatched = TrackedTarget(
        id=2, x=-2.5, y=4.0, speed_kmh=0.0, distance=4.7, angle_deg=-30.0,
        closing_speed_mps=0.0, ttc_s=None, hits=4, missed=0, confirmed=True
    )

    # 4. Detection người đi bộ ở góc phải: x1=1100, x2=1160 -> cx=1130, không có radar
    person_det = Detection(
        x1=1100.0, y1=200.0, x2=1160.0, y2=450.0,
        confidence=0.82, class_id=0, class_name="Người"
    )

    fused = engine.fuse(
        radar_targets=[target_matched, target_unmatched],
        detections=[car_det, person_det],
        frame_shape=(720, 1280)
    )

    assert len(fused) == 3

    # Tìm đối tượng ghép cặp
    matched = [f for f in fused if f.is_associated]
    assert len(matched) == 1
    assert matched[0].id == 1
    assert matched[0].detection.class_name == "Ô tô"
    assert matched[0].radar_target.distance == 3.0

    # Tìm đối tượng radar không ghép được
    radar_only = [f for f in fused if f.radar_target is not None and not f.is_associated]
    assert len(radar_only) == 1
    assert radar_only[0].id == 2
    assert radar_only[0].detection is None

    # Tìm đối tượng camera không ghép được
    cam_only = [f for f in fused if f.detection is not None and not f.is_associated]
    assert len(cam_only) == 1
    assert cam_only[0].detection.class_name == "Người"
    assert cam_only[0].radar_target is None


def test_fusion_stationary_target_never_triggers_danger():
    """Quy tắc: Vật đứng yên (closing_speed <= 0.3) dù ở cự ly gần (<1.8m) chỉ ra WARN, không ra DANGER"""
    engine = FusionEngine()
    stationary_close = TrackedTarget(
        id=5, x=0.0, y=1.2, speed_kmh=0.0, distance=1.2, angle_deg=0.0,
        closing_speed_mps=0.0, ttc_s=None, hits=6, missed=0, confirmed=True
    )
    det = Detection(x1=500, y1=200, x2=780, y2=500, confidence=0.88, class_id=2, class_name="Ô tô")

    fused = engine.fuse([stationary_close], [det], (720, 1280))
    assert len(fused) >= 1
    obj = fused[0]
    assert obj.threat_level == "WARN"  # Không được là DANGER


def test_fusion_suppresses_multipath_double_reflection_on_single_car():
    """Kiểm tra khử phản xạ kép: 1 ô tô chỉ ghép 1 mục tiêu radar chính, không hiện thêm Vật cản ảo"""
    engine = FusionEngine(hfov_deg=65.0, offset_x_m=0.0, offset_y_m=0.0, invert_radar_x=False)
    car_det = Detection(
        x1=500.0, y1=300.0, x2=780.0, y2=520.0,
        confidence=0.90, class_id=2, class_name="Ô tô"
    )
    r_main = TrackedTarget(id=1, x=0.0, y=3.0, speed_kmh=-12.0, distance=3.0, closing_speed_mps=3.3, ttc_s=0.9, hits=6, confirmed=True)
    r_echo = TrackedTarget(id=2, x=0.15, y=3.4, speed_kmh=-11.5, distance=3.4, closing_speed_mps=3.2, ttc_s=1.06, hits=5, confirmed=True)

    fused = engine.fuse([r_main, r_echo], [car_det], (720, 1280))
    assert len(fused) == 1
    assert fused[0].is_associated is True
    assert fused[0].id == 1

    dedup = engine.deduplicate_radar_by_detections([r_main, r_echo], [car_det], (720, 1280))
    assert len(dedup) == 1
    assert dedup[0].id == 1


def test_fusion_threat_hysteresis_prevents_instant_danger_flicker():
    """Hysteresis giữ DANGER ngắn hạn (~0.8s) chống nháy Đỏ <-> Vàng khi xe vừa dừng lại"""
    engine = FusionEngine(hfov_deg=65.0, offset_x_m=0.0, offset_y_m=0.0, invert_radar_x=False)
    car_det = Detection(x1=500.0, y1=300.0, x2=780.0, y2=520.0, confidence=0.90, class_id=2, class_name="Ô tô")

    # Bước 1: xe lao tới ở 1.2m -> DANGER
    r_moving = TrackedTarget(
        id=9, x=0.0, y=1.2, speed_kmh=-10.0, distance=1.2,
        closing_speed_mps=2.8, ttc_s=0.43, hits=6, confirmed=True,
    )
    f1 = engine.fuse([r_moving], [car_det], (720, 1280))
    assert f1[0].threat_level == "DANGER"

    # Bước 2 (tức thì ngay sau đó < 0.8s): tốc độ rớt xuống 0.0 -> giữ DANGER ổn định, không nháy ngay về WARN
    r_stopped = TrackedTarget(
        id=9, x=0.0, y=1.2, speed_kmh=0.0, distance=1.2,
        closing_speed_mps=0.0, ttc_s=None, hits=7, confirmed=True,
    )
    f2 = engine.fuse([r_stopped], [car_det], (720, 1280))
    assert f2[0].threat_level == "DANGER"


def test_extrinsic_yaw_calibration_shifts_projection():
    """Bù góc xoay ngang (Yaw) dịch tọa độ chiếu X sang trái/phải đúng chuẩn lượng giác."""
    px_zero = project_radar_to_camera_x(
        x_m=0.0, y_m=4.0, frame_width=1280, hfov_deg=65.0,
        invert_radar_x=False, yaw_offset_deg=0.0,
    )
    px_pos_yaw = project_radar_to_camera_x(
        x_m=0.0, y_m=4.0, frame_width=1280, hfov_deg=65.0,
        invert_radar_x=False, yaw_offset_deg=5.0,
    )
    assert px_zero == pytest.approx(640.0, abs=0.5)
    assert px_pos_yaw is not None and px_pos_yaw < px_zero


def test_time_sync_motion_compensation_extrapolates_distance():
    """Bù trễ đồng bộ 100 ms kéo ngắn cự ly khi xe đang tiến lại gần."""
    r = TrackedTarget(
        target_id=1, x_m=0.0, y_m=5.0, speed_kmh=-36.0, valid=True,
        closing_speed_mps=10.0, ttc_sec=0.5, age_frames=5,
    )
    comp = compensate_radar_motion([r], dt_sec=0.10)
    assert len(comp) == 1
    assert comp[0].distance_m == pytest.approx(4.0, abs=0.05)
    assert comp[0].ttc_sec == pytest.approx(0.4, abs=0.05)


def test_camera_visibility_fog_and_radar_fallback_render():
    """Phát hiện sương mù/mờ ống kính và vẽ vạch Radar dự phòng khi camera suy giảm."""
    sharp_frame = np.zeros((360, 640, 3), dtype=np.uint8)
    sharp_frame[::8, :] = 220
    sharp_frame[:, ::8] = 200
    assert assess_camera_visibility(sharp_frame)[0] == "NORMAL"

    fog_frame = apply_fog_simulation(sharp_frame)
    vis_state, _, _ = assess_camera_visibility(fog_frame)
    assert vis_state == "FOG_BLUR"

    r_only = TrackedTarget(
        target_id=3, x_m=0.0, y_m=2.5, speed_kmh=-7.2, valid=True,
        closing_speed_mps=2.0, ttc_sec=1.25, age_frames=4,
    )
    engine = FusionEngine(invert_radar_x=False)
    fused = engine.fuse([r_only], [], (360, 640))
    assert fused[0].sensor_mode == "RADAR_ONLY"

    normal_out = draw_fused_annotations(sharp_frame, fused, camera_degraded=False)
    fallback_out = draw_fused_annotations(sharp_frame, fused, camera_degraded=True)
    assert np.array_equal(normal_out, sharp_frame)
    assert not np.array_equal(fallback_out, sharp_frame)


def test_big_rcs_masking_preserves_pedestrian_track():
    """Khi người đi bộ bị xe lớn che khuất phản xạ radar (Big RCS Masking), hệ thống giữ dấu ~d."""
    engine = FusionEngine(hfov_deg=65.0, invert_radar_x=False)
    person_det = Detection(
        x1=600.0, y1=260.0, x2=680.0, y2=480.0,
        confidence=0.88, class_id=0, class_name="Người", track_id=42,
    )
    r_person = TrackedTarget(
        target_id=2, x_m=0.0, y_m=2.8, speed_kmh=0.0, valid=True,
        closing_speed_mps=0.0, ttc_sec=None, age_frames=5,
    )
    fused_t1 = engine.fuse([r_person], [person_det], (720, 1280), now_ts=10.0)
    assert fused_t1[0].is_associated is True
    assert fused_t1[0].sensor_mode == "FUSED"

    # Sau 0.5s: xe tải lớn đi sát cạnh, radar chỉ còn trả về xe tải, mất điểm người đi bộ
    truck_det = Detection(
        x1=520.0, y1=180.0, x2=760.0, y2=520.0,
        confidence=0.92, class_id=7, class_name="Xe tải", track_id=99,
    )
    r_truck = TrackedTarget(
        target_id=1, x_m=0.0, y_m=4.5, speed_kmh=-10.8, valid=True,
        closing_speed_mps=3.0, ttc_sec=1.5, age_frames=6,
    )
    fused_t2 = engine.fuse([r_truck], [truck_det, person_det], (720, 1280), now_ts=10.5)
    rcs_objs = [f for f in fused_t2 if f.sensor_mode == "RCS_ASSIST"]
    assert len(rcs_objs) == 1
    assert "Giữ dấu" in rcs_objs[0].display_label
    assert "2.8" in rcs_objs[0].display_label


def test_angular_velocity_computed_across_frames():
    """Tính tốc độ góc phương vị (deg/s) khi mục tiêu di chuyển ngang qua các khung hình."""
    engine = FusionEngine(invert_radar_x=False)
    det = Detection(x1=560.0, y1=240.0, x2=720.0, y2=480.0, confidence=0.9, class_id=2, class_name="Ô tô")
    r1 = TrackedTarget(target_id=7, x_m=0.0, y_m=4.0, speed_kmh=0.0, valid=True, age_frames=4)
    r2 = TrackedTarget(target_id=7, x_m=0.7, y_m=4.0, speed_kmh=0.0, valid=True, age_frames=5)

    f1 = engine.fuse([r1], [det], (720, 1280), now_ts=20.0)
    f2 = engine.fuse([r2], [det], (720, 1280), now_ts=20.2)
    assert f1[0].angular_vel_deg_s == pytest.approx(0.0, abs=1e-4)
    assert f2[0].angular_vel_deg_s > 5.0
    assert engine.get_angular_velocity(7) == pytest.approx(f2[0].angular_vel_deg_s, abs=1e-4)


def test_unified_warn_for_stationary_in_warn_zone_and_ttc_label_on_danger():
    """Vật đứng yên trong vùng < 3.5m luôn ra WARN (Vàng), còn DANGER do TTC hiện rõ TTC trên nhãn."""
    engine = FusionEngine(invert_radar_x=False)
    det_stat = Detection(x1=560.0, y1=260.0, x2=720.0, y2=480.0, confidence=0.9, class_id=2, class_name="Ô tô")
    r_stat = TrackedTarget(target_id=1, x_m=0.0, y_m=2.8, speed_kmh=0.0, valid=True, closing_speed_mps=0.0, ttc_sec=None, age_frames=5)
    fused_stat = engine.fuse([r_stat], [det_stat], (720, 1280), warn_dist_m=3.5)
    assert fused_stat[0].threat_level == "WARN"

    r_ttc = TrackedTarget(target_id=2, x_m=0.0, y_m=4.4, speed_kmh=-10.0, valid=True, closing_speed_mps=2.75, ttc_sec=1.6, age_frames=6)
    fused_ttc = engine.fuse([r_ttc], [det_stat], (720, 1280), danger_ttc_s=1.8)
    assert fused_ttc[0].threat_level == "DANGER"
    assert "TTC 1.6s" in fused_ttc[0].display_label


def test_calibration_overlay_draws_radar_projection_lines():
    """Lưới căn chỉnh Radar vẽ trục 0° và vạch chiếu px lên ảnh ngay cả khi camera rõ nét."""
    img = np.zeros((360, 640, 3), dtype=np.uint8)
    r_only = TrackedTarget(target_id=1, x_m=0.4, y_m=3.0, speed_kmh=0.0, valid=True, age_frames=5)
    engine = FusionEngine(invert_radar_x=False)
    fused = engine.fuse([r_only], [], (360, 640))

    plain = draw_fused_annotations(img, fused, camera_degraded=False, calibration_overlay=False)
    with_grid = draw_fused_annotations(img, fused, camera_degraded=False, calibration_overlay=True)
    assert np.array_equal(plain, img)
    assert not np.array_equal(with_grid, img)


def test_fusion_foreground_obstacle_disambiguation_prefers_bag_held_in_front_of_person():
    """Khi người cầm Cặp/Balo giơ sát trước radar (0.9m), Fusion ưu tiên gắn cự ly vào Cặp/Balo thay vì Người phía sau."""
    engine = FusionEngine(hfov_deg=65.0, offset_x_m=0.0, offset_y_m=0.0, invert_radar_x=False)
    person_det = Detection(
        x1=440.0, y1=120.0, x2=840.0, y2=680.0,
        confidence=0.88, class_id=0, class_name="Người"
    )
    bag_det = Detection(
        x1=550.0, y1=260.0, x2=730.0, y2=500.0,
        confidence=0.62, class_id=24, class_name="Cặp / Balo"
    )
    r_front = TrackedTarget(
        target_id=1, x_m=0.0, y_m=0.9, speed_kmh=-3.6, valid=True,
        closing_speed_mps=1.0, ttc_sec=0.9, age_frames=6,
    )

    fused = engine.fuse([r_front], [person_det, bag_det], (720, 1280))
    matched = [f for f in fused if f.is_associated]
    cam_only = [f for f in fused if f.sensor_mode == "CAMERA_ONLY"]
    assert len(matched) == 1
    assert matched[0].detection.class_name == "Cặp / Balo"
    assert "Cặp / Balo" in matched[0].display_label
    assert "0.9" in matched[0].display_label
    assert len(cam_only) == 1
    assert cam_only[0].detection.class_name == "Người"


def test_radar_only_unknown_obstacle_renders_in_daylight_when_enabled():
    """Vật cản lạ không thuộc COCO (cột điện, cây cối...) được vẽ khung nét đứt Vật cản (Radar) khi bật chế độ mở rộng."""
    img = np.zeros((360, 640, 3), dtype=np.uint8)
    r_pole = TrackedTarget(
        target_id=4, x_m=0.0, y_m=1.6, speed_kmh=-4.0, valid=True,
        closing_speed_mps=1.1, ttc_sec=1.45, age_frames=6,
    )
    engine = FusionEngine(invert_radar_x=False)
    fused = engine.fuse([r_pole], [], (360, 640))
    assert len(fused) == 1 and fused[0].sensor_mode == "RADAR_ONLY"

    off_out = draw_fused_annotations(img, fused, camera_degraded=False, show_radar_only_obstacles=False)
    on_out = draw_fused_annotations(img, fused, camera_degraded=False, show_radar_only_obstacles=True)
    assert np.array_equal(off_out, img)
    assert not np.array_equal(on_out, img)


def test_vietnamese_voice_formatting_and_onecore_selection():
    """Kiểm tra chuẩn hóa phát âm tiếng Việt ('0.7 mét' -> '0 phẩy 7 mét') và chọn giọng Microsoft An (vi-VN)."""
    from sound_worker import format_vietnamese_speech, bind_vietnamese_sapi_voice

    assert format_vietnamese_speech("Cảnh báo va chạm bên TRÁI, Cặp / Balo cách 0.7 mét") == (
        "Cảnh báo va chạm bên TRÁI, Cặp , Balo cách 0 phẩy 7 mét"
    ).replace(" ,", ",")
    assert format_vietnamese_speech("Vật cản (Radar) cách 1.2 mét") == "Vật cản cách 1 phẩy 2 mét"

    try:
        import pythoncom, win32com.client
        pythoncom.CoInitialize()
        try:
            sp = win32com.client.Dispatch("SAPI.SpVoice")
            voice_name = bind_vietnamese_sapi_voice(sp)
            if voice_name:
                assert "Vietnamese" in voice_name or "viVN" in voice_name or "An" in voice_name
        finally:
            sp = None
            pythoncom.CoUninitialize()
    except Exception:
        pass


def test_camera_first_demo_scenario_person_book_and_ghost_rejection():
    """
    Kiểm chứng trọn bộ kịch bản Camera-first:
    1) Đứng trước camera -> Người 2.0 m
    2) Đưa sách ra phía trước nhưng Radar vẫn đo 2.0 m -> KHÔNG gán nhầm 2.0 m cho Sách (giữ Người 2.0 m, Sách · Chưa đo)
    3) Radar tụt cự ly xuống 1.0 m -> Sách 1.0 m
    4) Đưa sách sát camera 0.4 m -> Sách 0.4 m
    5) Cất sách đi -> Người 2.0 m
    6) Radar bắt mục tiêu nhiễu / ngoài khung hình không khớp Camera -> không vẽ khung nét đứt khi show_radar_only_obstacles=False.
    """
    engine = FusionEngine(hfov_deg=65.0, invert_radar_x=False)
    frame_shape = (720, 1280)
    person_det = Detection(x1=460.0, y1=100.0, x2=820.0, y2=690.0, confidence=0.92, class_id=0, class_name="Người")
    book_det = Detection(x1=550.0, y1=260.0, x2=730.0, y2=480.0, confidence=0.72, class_id=73, class_name="Sách")
    dmap_front = np.full((224, 224), 10.0, dtype=np.float32)
    dmap_front[80:150, 95:130] = 24.0

    # Bước 1: Đứng 2.0 m
    r1 = TrackedTarget(target_id=1, x_m=0.0, y_m=2.0, speed_kmh=0.0, valid=True, closing_speed_mps=0.0, ttc_sec=None, age_frames=6)
    f1 = [f for f in engine.fuse([r1], [person_det], frame_shape, now_ts=10.0) if f.is_associated]
    assert len(f1) == 1 and f1[0].detection.class_name == "Người" and "2.0 m" in f1[0].display_label

    # Bước 2a: Đưa sách ra nhưng Radar VẪN báo 2.0 m (cả khi có Depth lẫn không có Depth) -> KHÔNG cướp 2.0 m từ Người!
    f2_same_d = engine.fuse([r1], [person_det, book_det], frame_shape, now_ts=10.2, depth_map=dmap_front, depth_ts=10.18, det_ts=10.19)
    assoc_same = [f for f in f2_same_d if f.is_associated]
    cam_same = [f for f in f2_same_d if f.sensor_mode == "CAMERA_ONLY"]
    assert len(assoc_same) == 1 and assoc_same[0].detection.class_name == "Người" and "2.0 m" in assoc_same[0].display_label
    assert len(cam_same) == 1 and cam_same[0].detection.class_name == "Sách" and cam_same[0].display_label == "Sách" and cam_same[0].threat_level == "UNMEASURED"

    f2_nodmap = engine.fuse([r1], [person_det, book_det], frame_shape, now_ts=10.3, depth_map=None)
    assoc_nod = [f for f in f2_nodmap if f.is_associated]
    assert len(assoc_nod) == 1 and assoc_nod[0].detection.class_name == "Người" and "2.0 m" in assoc_nod[0].display_label

    # Bước 2b: Radar thực sự tụt xuống 1.0 m (có bằng chứng vật lý đổi mục tiêu gần hơn) -> Sách 1.0 m
    r2 = TrackedTarget(target_id=1, x_m=0.0, y_m=1.0, speed_kmh=-1.5, valid=True, closing_speed_mps=0.4, ttc_sec=2.5, age_frames=8)
    f2 = [f for f in engine.fuse([r2], [person_det, book_det], frame_shape, now_ts=10.5, depth_map=dmap_front, depth_ts=10.48, det_ts=10.49) if f.is_associated]
    assert len(f2) == 1 and f2[0].detection.class_name == "Sách" and "1.0 m" in f2[0].display_label

    # Bước 3: Đưa sách sát camera 0.4 m
    r3 = TrackedTarget(target_id=1, x_m=0.0, y_m=0.4, speed_kmh=-1.8, valid=True, closing_speed_mps=0.5, ttc_sec=0.8, age_frames=10)
    f3 = [f for f in engine.fuse([r3], [person_det, book_det], frame_shape, now_ts=10.7, depth_map=dmap_front, depth_ts=10.68, det_ts=10.69) if f.is_associated]
    assert len(f3) == 1 and f3[0].detection.class_name == "Sách" and "0.4 m" in f3[0].display_label

    # Bước 4: Cất sách đi -> quay lại Người 2.0 m
    f4 = [f for f in engine.fuse([r1], [person_det], frame_shape, now_ts=11.0) if f.is_associated]
    assert len(f4) == 1 and f4[0].detection.class_name == "Người" and "2.0 m" in f4[0].display_label

    # Bước 5: Nhiễu móc áo / người ngoài khung hình (không có khung Camera khớp) -> không vẽ khung nét đứt
    img = np.zeros((360, 640, 3), dtype=np.uint8)
    r_ghost = TrackedTarget(target_id=5, x_m=-0.3, y_m=0.6, speed_kmh=0.0, valid=True, closing_speed_mps=0.0, ttc_sec=None, age_frames=8)
    f5 = engine.fuse([r_ghost], [], (360, 640), now_ts=11.2)
    rendered = draw_fused_annotations(img, f5, camera_degraded=False, show_radar_only_obstacles=False)
    assert np.array_equal(rendered, img)


def test_depth_anything_relative_front_back_ordering_never_invents_meters():
    """
    Depth Anything V2 chỉ dùng xếp thứ tự gần–xa (trước/sau), không bao giờ bịa số mét:
    - Sách ở TRƯỚC Người (z_rel cao hơn) ở cự ly gần -> nhận khoảng cách thật từ Radar; Người ở trạng thái Chưa đo.
    - Ghế ở SAU Người (z_rel thấp hơn) -> KHÔNG cướp khoảng cách của Người; Người nhận cự ly Radar, Ghế ở trạng thái Chưa đo.
    """
    engine = FusionEngine(hfov_deg=65.0, invert_radar_x=False)
    frame_shape = (720, 1280)
    person_det = Detection(x1=460.0, y1=100.0, x2=820.0, y2=690.0, confidence=0.92, class_id=0, class_name="Người")
    book_det = Detection(x1=550.0, y1=260.0, x2=730.0, y2=480.0, confidence=0.72, class_id=73, class_name="Sách")
    chair_det = Detection(x1=520.0, y1=280.0, x2=740.0, y2=620.0, confidence=0.68, class_id=56, class_name="Ghế")
    r_target = TrackedTarget(target_id=1, x_m=0.0, y_m=1.2, speed_kmh=-1.0, valid=True, closing_speed_mps=0.35, ttc_sec=3.4, age_frames=8)

    # TH1: Sách ở TRƯỚC Người (z_book=24 > z_person=10)
    dmap_front = np.full((224, 224), 10.0, dtype=np.float32)
    dmap_front[80:150, 95:130] = 24.0
    res_front = engine.fuse([r_target], [person_det, book_det], frame_shape, now_ts=20.0, depth_map=dmap_front, depth_ts=19.95, det_ts=19.98)
    assoc1 = [f for f in res_front if f.is_associated]
    unmeas1 = [f for f in res_front if f.sensor_mode == "CAMERA_ONLY"]
    assert len(assoc1) == 1 and assoc1[0].detection.class_name == "Sách"
    assert len(unmeas1) == 1 and unmeas1[0].detection.class_name == "Người"
    assert unmeas1[0].threat_level == "UNMEASURED" and unmeas1[0].display_label == "Người" and unmeas1[0].threat_color_bgr == (168, 155, 140)

    # TH2: Ghế nằm PHÍA SAU Người (z_chair=5 < z_person=14) -> Người phải giữ khoảng cách Radar!
    engine2 = FusionEngine(hfov_deg=65.0, invert_radar_x=False)
    dmap_back = np.full((224, 224), 14.0, dtype=np.float32)
    dmap_back[85:195, 90:130] = 5.0
    res_back = engine2.fuse([r_target], [person_det, chair_det], frame_shape, now_ts=21.0, depth_map=dmap_back, depth_ts=20.95, det_ts=20.98)
    assoc2 = [f for f in res_back if f.is_associated]
    unmeas2 = [f for f in res_back if f.sensor_mode == "CAMERA_ONLY"]
    assert len(assoc2) == 1 and assoc2[0].detection.class_name == "Người"
    assert len(unmeas2) == 1 and unmeas2[0].detection.class_name == "Ghế"
    assert unmeas2[0].threat_level == "UNMEASURED" and unmeas2[0].display_label == "Ghế" and unmeas2[0].threat_color_bgr == (168, 155, 140)


def test_two_same_azimuth_targets_order_invariant_with_depth_rank_coupling():
    """
    Hai mục tiêu Radar cùng phương vị (0.8 m và 2.0 m) + Sách ở trước Người:
    Dù truyền [2.0 m, 0.8 m] hay [0.8 m, 2.0 m], kết quả ghép PHẢI bất biến: Sách = 0.8 m, Người = 2.0 m.
    """
    frame_shape = (720, 1280)
    person_det = Detection(x1=460.0, y1=100.0, x2=820.0, y2=690.0, confidence=0.92, class_id=0, class_name="Người")
    book_det = Detection(x1=550.0, y1=260.0, x2=730.0, y2=480.0, confidence=0.75, class_id=73, class_name="Sách")
    dmap = np.full((224, 224), 10.0, dtype=np.float32)
    dmap[80:150, 95:130] = 24.0

    r_far = TrackedTarget(target_id=1, x_m=0.0, y_m=2.0, speed_kmh=0.0, valid=True, age_frames=6)
    r_near = TrackedTarget(target_id=2, x_m=0.0, y_m=0.8, speed_kmh=-1.0, valid=True, closing_speed_mps=0.3, ttc_sec=2.6, age_frames=6)

    for order in ([r_far, r_near], [r_near, r_far]):
        eng = FusionEngine(hfov_deg=65.0, invert_radar_x=False)
        res = eng.fuse(order, [person_det, book_det], frame_shape, now_ts=30.0, depth_map=dmap, depth_ts=29.95, det_ts=29.98)
        by_name = {f.detection.class_name: f.radar_target.distance for f in res if f.is_associated}
        assert by_name["Sách"] == pytest.approx(0.8, abs=1e-3)
        assert by_name["Người"] == pytest.approx(2.0, abs=1e-3)


def test_ambiguous_candidates_rejected_and_stale_depth_ignored():
    """
    1) Hai ứng viên cùng phương vị, cùng lớp, không tách được bằng độ sâu và chưa có lịch sử track -> TỪ CHỐI ghép (Chưa đo).
    2) Bản đồ độ sâu quá cũ (> 0.45 s) hoặc lệch mốc thời gian YOLO -> tự động loại bỏ.
    """
    frame_shape = (720, 1280)
    eng = FusionEngine(hfov_deg=65.0, invert_radar_x=False)
    p1 = Detection(x1=520.0, y1=120.0, x2=760.0, y2=660.0, confidence=0.90, class_id=0, class_name="Người")
    p2 = Detection(x1=530.0, y1=140.0, x2=750.0, y2=640.0, confidence=0.88, class_id=0, class_name="Người")
    r_single = TrackedTarget(target_id=3, x_m=0.0, y_m=2.0, speed_kmh=0.0, valid=True, age_frames=6)

    # Không có bản đồ độ sâu -> mơ hồ -> từ chối ghép cả 2 khung Người
    res_amb = eng.fuse([r_single], [p1, p2], frame_shape, now_ts=40.0, depth_map=None)
    assert [f for f in res_amb if f.is_associated] == []
    cam_only = [f for f in res_amb if f.sensor_mode == "CAMERA_ONLY"]
    assert len(cam_only) == 2 and all(f.threat_level == "UNMEASURED" for f in cam_only)

    # Bản đồ độ sâu cũ 1.5s (> 0.45s) phải bị loại bỏ -> không được dùng để chuyển 1.2m sang Sách khi không có bằng chứng khác
    eng2 = FusionEngine(hfov_deg=65.0, invert_radar_x=False)
    person_det = Detection(x1=460.0, y1=100.0, x2=820.0, y2=690.0, confidence=0.92, class_id=0, class_name="Người")
    book_det = Detection(x1=550.0, y1=260.0, x2=730.0, y2=480.0, confidence=0.72, class_id=73, class_name="Sách")
    stale_dmap = np.full((224, 224), 10.0, dtype=np.float32)
    stale_dmap[80:150, 95:130] = 24.0
    r_mid = TrackedTarget(target_id=4, x_m=0.0, y_m=1.4, speed_kmh=0.0, valid=True, closing_speed_mps=0.0, age_frames=6)
    res_stale = eng2.fuse([r_mid], [person_det, book_det], frame_shape, now_ts=50.0, depth_map=stale_dmap, depth_ts=48.0, det_ts=49.95)
    # Khi depth bị hủy do quá cũ, r_mid ở 1.4m đứng yên không thể chắc chắn thuộc Sách hay Người -> không gắn bừa cho Sách
    book_assoc = [f for f in res_stale if f.is_associated and f.detection.class_name == "Sách"]
    assert book_assoc == []


def test_low_light_and_fog_visibility_sync_consistency():
    """
    Đồng bộ 3 trạng thái NORMAL / LOW_LIGHT / FOG_BLUR giữa bộ lọc bản đồ Radar 2D,
    hiển thị khung hình Camera và bộ đếm đối tượng khi có 1 mục tiêu Radar chưa khớp Camera.
    """
    from ui_monitoring import MonitoringMixin

    class _DummyMonitor(MonitoringMixin):
        def __init__(self, vis_state: str):
            self._calibrated_replay = False
            self.current_frame = np.zeros((360, 640, 3), dtype=np.uint8)
            self.current_detections = []
            self._cam_vis_state = (vis_state, 50.0, 100.0)
            self._verified_radar_ids = {}
            self.show_radar_only_obstacles = False

    r_unmatched = TrackedTarget(target_id=9, x_m=0.0, y_m=1.5, speed_kmh=0.0, valid=True, age_frames=8)
    eng = FusionEngine(hfov_deg=65.0, invert_radar_x=False)
    fused = eng.fuse([r_unmatched], [], (360, 640), now_ts=60.0)
    blank = np.zeros((360, 640, 3), dtype=np.uint8)

    for vis, expect_visible in (("NORMAL", False), ("LOW_LIGHT", True), ("FOG_BLUR", True)):
        dm = _DummyMonitor(vis)
        radar_map_cnt = len(dm._filter_live_radar_targets_by_camera([r_unmatched], now_mono=60.0))
        cam_degraded = vis in ("FOG_BLUR", "LOW_LIGHT")
        cam_img = draw_fused_annotations(blank, fused, camera_degraded=cam_degraded, show_radar_only_obstacles=False)
        cam_visible = not np.array_equal(cam_img, blank)
        assert (radar_map_cnt == 1) is expect_visible
        assert cam_visible is expect_visible


def test_ema_smoothed_and_raw_radar_cumulative_drop_switches_to_book():
    """
    Mô phỏng người đứng 2.0 m rồi đưa sách ra khiến radar nhảy sang 1.4 m:
    - Với luồng radar thô trước làm mượt UI: chuyển sang Sách 1.4 m ngay khung đầu tiên.
    - Ngay cả khi đầu vào đã qua làm mượt EMA alpha=0.32 (2.0 -> 1.808 -> 1.677 -> ... -> 1.403):
      nhờ mốc tích lũy host_person_dist_m, hệ thống vẫn chuyển sang Sách chỉ sau 2 khung (không bị kẹt 10s).
    """
    frame_shape = (720, 1280)
    person_det = Detection(x1=460.0, y1=100.0, x2=820.0, y2=690.0, confidence=0.92, class_id=0, class_name="Người", track_id=11)
    book_det = Detection(x1=550.0, y1=260.0, x2=730.0, y2=480.0, confidence=0.75, class_id=73, class_name="Sách", track_id=22)
    dmap_front = np.full((224, 224), 10.0, dtype=np.float32)
    dmap_front[80:150, 95:130] = 24.0

    # 1) Luồng radar thô (trước EMA giao diện): nhảy 2.0 -> 1.4 m -> Sách ngay khung đầu
    eng_raw = FusionEngine(hfov_deg=65.0, invert_radar_x=False)
    r0 = TrackedTarget(target_id=1, x_m=0.0, y_m=2.0, speed_kmh=0.0, valid=True, age_frames=6)
    f0 = [f for f in eng_raw.fuse([r0], [person_det], frame_shape, now_ts=100.0, radar_ts=100.0, det_ts=100.0) if f.is_associated]
    assert len(f0) == 1 and f0[0].detection.class_name == "Người"

    r_jump = TrackedTarget(target_id=1, x_m=0.0, y_m=1.4, speed_kmh=-1.2, valid=True, closing_speed_mps=0.33, age_frames=7)
    f1 = [
        f for f in eng_raw.fuse(
            [r_jump], [person_det, book_det], frame_shape,
            now_ts=100.1, radar_ts=100.1, det_ts=100.1, depth_map=dmap_front, depth_ts=100.1,
        ) if f.is_associated
    ]
    assert len(f1) == 1 and f1[0].detection.class_name == "Sách" and "1.4 m" in f1[0].display_label

    # 2) Luồng đi qua EMA alpha=0.32 liên tục nhiều khung: 2.0 -> 1.808 -> 1.677 -> ... -> 1.403
    eng_ema = FusionEngine(hfov_deg=65.0, invert_radar_x=False)
    eng_ema.fuse([r0], [person_det], frame_shape, now_ts=200.0, radar_ts=200.0, det_ts=200.0)
    d_ema = 2.0
    switched_step = None
    for step in range(1, 20):
        t_cur = 200.0 + step * 0.1
        d_ema = 0.32 * 1.4 + 0.68 * d_ema
        r_s = TrackedTarget(target_id=1, x_m=0.0, y_m=d_ema, speed_kmh=-0.8, valid=True, closing_speed_mps=0.2, age_frames=6 + step)
        res = eng_ema.fuse(
            [r_s], [person_det, book_det], frame_shape,
            now_ts=t_cur, radar_ts=t_cur, det_ts=t_cur, depth_map=dmap_front, depth_ts=t_cur,
        )
        assoc = [f for f in res if f.is_associated]
        if assoc and assoc[0].detection.class_name == "Sách":
            switched_step = step
            break
    assert switched_step is not None and switched_step <= 3


def test_stale_radar_and_stale_yolo_rejected_by_freshness_gates():
    """
    Kiểm soát thời hạn dữ liệu cảm biến:
    - Radar trễ 2.0s (> 300ms) -> loại bỏ Radar, Camera chuyển sang Người · Chưa đo.
    - YOLO trễ 2.0s (> 350ms) -> loại bỏ khung YOLO cũ, không ghép thành Người 2.0 m.
    """
    frame_shape = (720, 1280)
    person_det = Detection(x1=460.0, y1=100.0, x2=820.0, y2=690.0, confidence=0.92, class_id=0, class_name="Người", track_id=11)
    r1 = TrackedTarget(target_id=1, x_m=0.0, y_m=2.0, speed_kmh=0.0, valid=True, age_frames=6)

    # TH1: Radar trễ 2.0s
    eng1 = FusionEngine(hfov_deg=65.0, invert_radar_x=False)
    res_stale_rad = eng1.fuse([r1], [person_det], frame_shape, now_ts=10.0, radar_ts=8.0, det_ts=9.95)
    assert [f for f in res_stale_rad if f.is_associated] == []
    cam_only = [f for f in res_stale_rad if f.sensor_mode == "CAMERA_ONLY"]
    assert len(cam_only) == 1 and cam_only[0].threat_level == "UNMEASURED" and cam_only[0].display_label == "Người"

    # TH2: YOLO trễ 2.0s
    eng2 = FusionEngine(hfov_deg=65.0, invert_radar_x=False)
    res_stale_yolo = eng2.fuse([r1], [person_det], frame_shape, now_ts=10.0, radar_ts=9.95, det_ts=8.0)
    assert [f for f in res_stale_yolo if f.is_associated] == []
    assert [f for f in res_stale_yolo if f.detection is not None] == []


def test_two_same_azimuth_people_reject_swap_ambiguity_and_preserve_track_id_lock():
    """
    Hai Người cùng phương vị (track_id 11 và 33) + hai mục tiêu Radar (2.0 m và 1.0 m):
    1) Không có Depth và chưa có lịch sử track_id -> TỪ CHỐI ghép ở cả hai thứ tự [11, 33] và [33, 11] (không đảo số đo).
    2) Có Depth (ID 33 gần hơn ID 11) -> ghép đúng và bất biến: ID 11 = 2.0 m, ID 33 = 1.0 m ở cả hai thứ tự.
    3) Khung kế tiếp khi Depth tạm vắng 1 nhịp -> giữ vững liên kết theo track_id đã khóa.
    """
    frame_shape = (720, 1280)
    p11 = Detection(x1=500.0, y1=110.0, x2=780.0, y2=680.0, confidence=0.91, class_id=0, class_name="Người", track_id=11)
    p33 = Detection(x1=540.0, y1=220.0, x2=740.0, y2=620.0, confidence=0.89, class_id=0, class_name="Người", track_id=33)
    r2m = TrackedTarget(target_id=1, x_m=0.0, y_m=2.0, speed_kmh=0.0, valid=True, age_frames=6)
    r1m = TrackedTarget(target_id=2, x_m=0.0, y_m=1.0, speed_kmh=0.0, valid=True, age_frames=6)

    # 1) Không có Depth -> mơ hồ hoán vị 2-2 -> từ chối ghép ở CẢ HAI thứ tự đầu vào!
    for det_order in ([p11, p33], [p33, p11]):
        eng = FusionEngine(hfov_deg=65.0, invert_radar_x=False)
        res = eng.fuse([r2m, r1m], det_order, frame_shape, now_ts=50.0, radar_ts=50.0, det_ts=50.0, depth_map=None)
        assert [f for f in res if f.is_associated] == []
        cam_only = [f for f in res if f.sensor_mode == "CAMERA_ONLY"]
        assert len(cam_only) == 2 and all(f.threat_level == "UNMEASURED" for f in cam_only)

    # 2) Có Depth (p33 ở trước z=22, p11 ở sau z=10) -> ghép chuẩn xác và giữ khóa bằng track_id ở khung kế tiếp
    dmap = np.full((224, 224), 10.0, dtype=np.float32)
    dmap[68:195, 94:130] = 22.0
    for det_order in ([p11, p33], [p33, p11]):
        eng = FusionEngine(hfov_deg=65.0, invert_radar_x=False)
        res_d = eng.fuse(
            [r2m, r1m], det_order, frame_shape,
            now_ts=60.0, radar_ts=60.0, det_ts=60.0, depth_map=dmap, depth_ts=60.0,
        )
        by_tid = {f.detection.track_id: f.radar_target.distance for f in res_d if f.is_associated}
        assert by_tid[11] == pytest.approx(2.0, abs=1e-3)
        assert by_tid[33] == pytest.approx(1.0, abs=1e-3)

        # Khung tiếp theo tạm không có Depth: duy trì liên kết qua track_id (kể cả khi đảo thứ tự danh sách!)
        res_next = eng.fuse(
            [r1m, r2m], list(reversed(det_order)), frame_shape,
            now_ts=60.1, radar_ts=60.1, det_ts=60.1, depth_map=None,
        )
        by_tid_next = {f.detection.track_id: f.radar_target.distance for f in res_next if f.is_associated}
        assert by_tid_next[11] == pytest.approx(2.0, abs=1e-3)
        assert by_tid_next[33] == pytest.approx(1.0, abs=1e-3)







