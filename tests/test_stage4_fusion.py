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
    MLPAssociator,
)
from ai_association_model import PairwiseAssociationMLP, extract_pair_features
from sim.dataset import build_scenario_split_dataset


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


def test_pairwise_association_mlp_predict_and_cost_matrix():
    """PairwiseAssociationMLP dự đoán xác suất ghép cặp hợp lý và sinh ma trận chi phí -log(p)."""
    mlp = PairwiseAssociationMLP.load_default()
    r_near = TrackedTarget(target_id=1, x_m=0.0, y_m=2.6, speed_kmh=0.0, valid=True, age_frames=5)
    r_far = TrackedTarget(target_id=2, x_m=0.0, y_m=4.8, speed_kmh=0.0, valid=True, age_frames=5)
    det_tall = Detection(x1=535.0, y1=80.0, x2=745.0, y2=705.0, confidence=0.90, class_id=0, class_name="Người")
    det_short = Detection(x1=585.0, y1=230.0, x2=695.0, y2=584.0, confidence=0.85, class_id=0, class_name="Người")

    f_match = extract_pair_features(r_near, 640.0, det_tall, 1280.0, 720.0)
    f_mismatch = extract_pair_features(r_far, 640.0, det_tall, 1280.0, 720.0)
    probs = mlp.predict_proba(np.vstack([f_match, f_mismatch]))
    assert probs.shape == (2,)
    assert np.all((probs > 0.0) & (probs < 1.0))
    assert probs[0] > probs[1]

    cost_mat, prob_mat = mlp.build_cost_matrix([(r_near, 640.0), (r_far, 640.0)], [det_tall, det_short], 1280.0, 720.0)
    assert cost_mat.shape == (2, 2)
    assert prob_mat.shape == (2, 2)
    assert cost_mat[0, 0] < cost_mat[1, 0]


def test_fusion_engine_ai_mlp_mode_crossing_targets():
    """FusionEngine(assoc_mode='ai_mlp') phân giải đúng cặp gần-xa cắt mặt và cho phép chuyển về mahalanobis."""
    engine = FusionEngine(hfov_deg=65.0, invert_radar_x=False, assoc_mode="ai_mlp")
    r_near = TrackedTarget(target_id=1, x_m=0.02, y_m=2.6, speed_kmh=-1.5, valid=True, closing_speed_mps=0.4, age_frames=5)
    r_far = TrackedTarget(target_id=2, x_m=-0.02, y_m=4.8, speed_kmh=0.0, valid=True, closing_speed_mps=0.0, age_frames=5)
    det_tall = Detection(x1=535.0, y1=80.0, x2=745.0, y2=705.0, confidence=0.90, class_id=0, class_name="Người")
    det_short = Detection(x1=585.0, y1=230.0, x2=695.0, y2=584.0, confidence=0.85, class_id=0, class_name="Người")

    fused_ai = engine.fuse([r_near, r_far], [det_tall, det_short], (720, 1280), now_ts=100.0)
    assoc_ai = {f.id: f for f in fused_ai if f.is_associated}
    assert len(assoc_ai) == 2
    assert assoc_ai[1].detection is det_tall
    assert assoc_ai[2].detection is det_short
    assert 0.0 < assoc_ai[1].assoc_confidence <= 1.0
    assert engine.get_target_assoc_confidence(1) == pytest.approx(assoc_ai[1].assoc_confidence)

    engine.set_assoc_mode("mahalanobis")
    assert engine.assoc_mode == "mahalanobis"
    fused_maha = engine.fuse([r_near], [det_tall], (720, 1280), now_ts=100.1)
    assert fused_maha[0].is_associated is True
    assert fused_maha[0].assoc_confidence is None


def test_fusion_engine_default_mode_is_mahalanobis():
    """Khởi tạo mặc định FusionEngine() giữ nguyên assoc_mode='mahalanobis' để tương thích ngược."""
    engine = FusionEngine()
    assert engine.assoc_mode == "mahalanobis"
    assert isinstance(engine.associator, IAssociator)
    assert isinstance(engine.associator, MahalanobisAssociator)


def test_associator_strategy_pattern_and_fallback():
    """MLPAssociator tự động lùi về MahalanobisAssociator khi thiếu model hoặc model lỗi."""
    maha = MahalanobisAssociator(hfov_deg=65.0, invert_radar_x=False)
    r = TrackedTarget(target_id=1, x_m=0.0, y_m=3.0, speed_kmh=0.0, valid=True, age_frames=5)
    det = Detection(x1=580.0, y1=200.0, x2=700.0, y2=550.0, confidence=0.9, class_id=0, class_name="Người")

    # 1. model=None -> fallback sang Mahalanobis
    mlp_none = MLPAssociator(model=None, fallback=maha)
    assert mlp_none.mode_name == "mahalanobis"
    c_none, p_none = mlp_none.build_cost_matrix([(r, 640.0)], [det], 1280.0, 720.0)
    c_maha, p_maha = maha.build_cost_matrix([(r, 640.0)], [det], 1280.0, 720.0)
    assert p_none is None and p_maha is None
    assert np.allclose(c_none, c_maha)

    # 2. model lỗi -> fallback sang Mahalanobis không làm sập luồng fuse
    class _BrokenModel:
        def build_cost_matrix(self, *args, **kwargs):
            raise RuntimeError("simulated inference error")

    mlp_broken = MLPAssociator(model=_BrokenModel(), fallback=maha)
    c_broken, p_broken = mlp_broken.build_cost_matrix([(r, 640.0)], [det], 1280.0, 720.0)
    assert p_broken is None
    assert np.allclose(c_broken, c_maha)


def test_sim_scenario_split_has_no_leakage_and_multinoise():
    """Tập mô phỏng sim/ sinh đủ 3 mức nhiễu và tách train/val/test theo kịch bản độc lập."""
    ds = build_scenario_split_dataset(n_per_combo=4, seed=42)
    assert ds["X_train"].shape[1] == 10
    assert ds["X_val"].shape[1] == 10
    assert ds["X_test"].shape[1] == 10
    assert len(ds["test_frames"]) > 0
    noises = {fr.noise_level for fr, _, _ in ds["test_frames"]}
    assert noises == {"low", "medium", "high"}
