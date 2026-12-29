# -*- coding: utf-8 -*-
"""
Kiểm thử Giai đoạn 3: Nhận diện đối tượng Camera với YOLOv8n ONNX
- Kiểm tra tiền xử lý Letterbox (kích thước, padding, tỉ lệ)
- Kiểm tra giải mã tensor và lọc Non-Maximum Suppression (NMS)
- Kiểm tra tích hợp mô hình ONNX với dữ liệu ảnh thực
"""

import os
import pytest
import numpy as np
import cv2

from detector_worker import (
    letterbox_image,
    postprocess_yolov8,
    YOLOv8Detector,
    Detection,
    TARGET_CLASSES
)


def test_letterbox_preserves_aspect_ratio_and_pads():
    """Kiểm tra letterbox đưa ảnh 1280x720 về 640x640 với padding xám 114 đối xứng"""
    orig = np.zeros((720, 1280, 3), dtype=np.uint8)
    canvas, scale, (pad_x, pad_y) = letterbox_image(orig, target_size=640)

    assert canvas.shape == (640, 640, 3)
    # Tỉ lệ scale = 640 / 1280 = 0.5
    assert pytest.approx(scale, 0.001) == 0.5
    # new_w = 640, new_h = 360 -> pad_x = 0, pad_y = (640 - 360)//2 = 140
    assert pad_x == 0
    assert pad_y == 140
    # Phần đệm trên và dưới phải có giá trị pixel 114
    assert np.all(canvas[0:10, :, :] == 114)
    assert np.all(canvas[630:640, :, :] == 114)


def test_postprocess_yolov8_filters_classes_and_threshold():
    """Kiểm tra giải mã tensor giả lập: lọc đúng lớp giao thông, loại bỏ lớp khác và dưới ngưỡng"""
    # Tensor output shape (1, 84, 8400)
    tensor = np.zeros((1, 84, 8400), dtype=np.float32)

    # Mục tiêu 1: Ô tô (class 2) tại box cx=320, cy=320, w=100, h=80, conf=0.88
    tensor[0, 0, 10] = 320.0
    tensor[0, 1, 10] = 320.0
    tensor[0, 2, 10] = 100.0
    tensor[0, 3, 10] = 80.0
    tensor[0, 4 + 2, 10] = 0.88  # class 2 = Ô tô

    # Mục tiêu 2: Chó mèo (class 16) tại conf=0.95 -> phải bị bỏ qua vì không phải lớp giao thông
    tensor[0, 0, 20] = 100.0
    tensor[0, 1, 20] = 100.0
    tensor[0, 2, 20] = 50.0
    tensor[0, 3, 20] = 50.0
    tensor[0, 4 + 16, 20] = 0.95

    # Mục tiêu 3: Người (class 0) nhưng conf=0.30 (< ngưỡng 0.50) -> phải bị loại
    tensor[0, 0, 30] = 200.0
    tensor[0, 1, 30] = 200.0
    tensor[0, 2, 30] = 60.0
    tensor[0, 3, 30] = 120.0
    tensor[0, 4 + 0, 30] = 0.30

    scale = 0.5
    pad = (0, 140)
    orig_shape = (720, 1280)

    detections = postprocess_yolov8(
        tensor,
        orig_shape=orig_shape,
        scale=scale,
        pad=pad,
        conf_thresh=0.50,
        iou_thresh=0.45
    )

    assert len(detections) == 1
    det = detections[0]
    assert det.class_id == 2
    assert det.class_name == "Ô tô"
    assert pytest.approx(det.confidence, 0.01) == 0.88

    # Kiểm tra tọa độ đã được khôi phục về ảnh 1280x720:
    # box 640x640: cx=320, cy=320, w=100, h=80 -> x1=270, y1=280, x2=370, y2=360
    # Map back: x1 = (270 - 0)/0.5 = 540, x2 = (370 - 0)/0.5 = 740
    # y1 = (280 - 140)/0.5 = 280, y2 = (360 - 140)/0.5 = 440
    assert pytest.approx(det.x1, 1.0) == 540.0
    assert pytest.approx(det.x2, 1.0) == 740.0
    assert pytest.approx(det.y1, 1.0) == 280.0
    assert pytest.approx(det.y2, 1.0) == 440.0


def test_yolov8_onnx_inference():
    """Kiểm tra khởi tạo và chạy suy luận mô hình ONNX thực tế trên ảnh kiểm thử"""
    model_path = os.path.join(os.path.dirname(__file__), "..", "models", "yolov8n.onnx")
    if not os.path.exists(model_path):
        pytest.skip("Chưa tìm thấy models/yolov8n.onnx để chạy kiểm thử tích hợp")

    detector = YOLOv8Detector(model_path, conf_thresh=0.40)
    assert detector.is_ready is True

    # Tạo ảnh thử nghiệm 1280x720
    test_img = np.zeros((720, 1280, 3), dtype=np.uint8)
    # Vẽ một hình chữ nhật giả lập xe
    cv2.rectangle(test_img, (400, 300), (800, 600), (120, 120, 120), -1)

    dets, latency = detector.detect(test_img)
    assert isinstance(dets, list)
    assert latency > 0.0


def test_detection_tracker_holds_missed_frames_and_smooths_jitter():
    """Kiểm tra DetectionTracker giữ ổn định Bounding Box khi YOLO rớt 2-3 khung và giảm rung tọa độ"""
    from detector_worker import DetectionTracker

    tracker = DetectionTracker(iou_thresh=0.20, pos_alpha=0.42, size_alpha=0.35, max_missed=5)
    deviations = []
    for i in range(10):
        jitter = 12.0 if i % 2 == 0 else -12.0
        # Khung 4 & 5 mất detection tạm thời ([])
        raw = [] if i in (4, 5) else [
            Detection(500.0 + jitter, 300.0, 700.0 + jitter, 500.0, 0.78, 2, "Ô tô")
        ]
        out = tracker.update(raw, (720, 1280))
        assert len(out) == 1, f"Mất khung hình tại bước {i}"
        if i >= 2:
            deviations.append(abs(out[0].cx - 600.0))

    assert max(deviations) < 9.5, f"Dao động tọa độ còn cao: {max(deviations):.2f}px"


def test_detection_tracker_hungarian_crossing_and_bytetrack_rescue():
    """Kiểm tra Hungarian Assignment chống tráo ID khi 2 xe cắt ngang + ByteTrack giữ track bằng conf thấp"""
    from detector_worker import DetectionTracker

    tracker = DetectionTracker(iou_thresh=0.20, pos_alpha=0.42, size_alpha=0.35, max_missed=7)
    # 2 xe khởi tạo ở 2 phía trái/phải đi về phía nhau ở vùng trung tâm
    id_a = None
    id_b = None
    for step in range(18):
        ax1 = 100.0 + step * 35.0
        bx1 = 750.0 - step * 35.0
        # Tại step 10 cho xe A giảm conf tạm thời xuống 0.38 (ByteTrack Stage 2 rescue)
        conf_a = 0.38 if step == 10 else 0.85
        dets = [
            Detection(ax1, 300.0, ax1 + 140.0, 420.0, conf_a, 2, "Ô tô"),
            Detection(bx1, 330.0, bx1 + 140.0, 450.0, 0.85, 2, "Ô tô"),
        ]
        out = tracker.update(dets, (720, 1280))
        assert len(out) == 2
        if step == 2:
            left = min(out, key=lambda d: d.cx)
            right = max(out, key=lambda d: d.cx)
            id_a = left.track_id
            id_b = right.track_id
            assert id_a != id_b

    # Sau khi 2 xe đi xuyên qua nhau (A ở bên phải, B ở bên trái) -> không được tráo ID
    final_right = max(out, key=lambda d: d.cx)
    final_left = min(out, key=lambda d: d.cx)
    assert final_right.track_id == id_a
    assert final_left.track_id == id_b


def test_enhance_low_light_frame_lifts_dark_and_preserves_daylight():
    """Kiểm tra bộ tăng cường ảnh thiếu sáng chỉ kích hoạt khi ảnh tối [2..88) và giữ nguyên ảnh ban ngày"""
    from detector_worker import enhance_low_light_frame

    day_img = np.full((240, 320, 3), 130, dtype=np.uint8)
    out_day, luma_day = enhance_low_light_frame(day_img)
    assert luma_day >= 88.0
    assert out_day is day_img

    dark_img = np.full((240, 320, 3), 20, dtype=np.uint8)
    dark_img[80:160, 100:220] = 35
    out_dark, luma_dark = enhance_low_light_frame(dark_img)
    assert 2.0 <= luma_dark < 88.0
    assert float(np.mean(out_dark)) > float(np.mean(dark_img)) + 20.0


def test_detection_tracker_class_label_hysteresis_blocks_low_conf_flip():
    """Nhãn 'Ô tô' đã xác nhận không bị 1 frame nhiễu 'Xe buýt (22%)' cướp nhãn khi dừng xe"""
    from detector_worker import DetectionTracker

    tracker = DetectionTracker(iou_thresh=0.20, pos_alpha=0.42, size_alpha=0.35, max_missed=10)
    # 5 frame đầu xác nhận ổn định Ô tô (conf=0.82)
    for _ in range(5):
        out = tracker.update(
            [Detection(450.0, 250.0, 780.0, 520.0, 0.82, 2, "Ô tô")],
            (720, 1280),
        )
    assert len(out) == 1
    assert out[0].class_name == "Ô tô"
    tid = out[0].track_id

    # Frame chói đèn phanh: model nhầm sang Xe buýt 22%
    out_glare = tracker.update(
        [Detection(452.0, 252.0, 778.0, 518.0, 0.22, 5, "Xe buýt")],
        (720, 1280),
    )
    assert len(out_glare) == 1
    assert out_glare[0].track_id == tid
    assert out_glare[0].class_name == "Ô tô"


def test_filter_road_glitches_drops_tiny_stripe_and_keeps_real_cars():
    """Loại nhiễu vạch kẻ đường nhỏ sát mũi xe nhưng giữ nguyên xe thật ở xa gần đường chân trời hoặc xe gần to"""
    from detector_worker import YOLOv8Detector

    # 1. Nhiễu vạch kẻ đường độ tin cậy thấp ở dưới (cy=500/720, bottom=528/720, 66x56px, conf=0.47)
    stripe_noise = Detection(526.0, 472.0, 592.0, 528.0, 0.47, 2, "Ô tô")
    # 2. Xe thật ở xa trên dashcam gắn cao/góc chúc (cy=530/720, bottom=550/720, 62x40px, conf=0.74)
    horizon_car = Detection(814.0, 510.0, 876.0, 550.0, 0.74, 2, "Ô tô")
    # 3. Xe tải thật ở gần bên trái (258x356px)
    near_truck = Detection(0.0, 220.0, 258.0, 576.0, 0.68, 7, "Xe tải")

    # 4. Nhiễu vệt đèn pha mặt đường ban đêm (rộng > 68%, dẹt ngang ratio > 3.0, chạm sát mép dưới 96%)
    headlight_slab = Detection(228.0, 402.0, 1156.0, 688.0, 0.55, 2, "Ô tô")

    kept = YOLOv8Detector.filter_road_glitches(
        [stripe_noise, horizon_car, near_truck, headlight_slab], 720, 1280
    )
    assert len(kept) == 2
    assert horizon_car in kept
    assert near_truck in kept
    assert stripe_noise not in kept
    assert headlight_slab not in kept


def test_all_coco_80_classes_and_class_aware_nms_preserves_handheld_bag_over_person():
    """Mở rộng đủ 80 lớp COCO và Class-aware NMS giữ đồng thời cả khung Người lẫn Cặp/Balo giơ phía trước."""
    from detector_worker import ALL_COCO_CLASSES

    assert len(ALL_COCO_CLASSES) == 80
    assert ALL_COCO_CLASSES[24] == "Cặp / Balo"
    assert ALL_COCO_CLASSES[10] == "Trụ cứu hỏa"
    assert ALL_COCO_CLASSES[11] == "Biển báo dừng"
    assert ALL_COCO_CLASSES[58] == "Cây cảnh"

    tensor = np.zeros((1, 84, 8400), dtype=np.float32)
    # Khung Người (class 0) tại tâm ảnh
    tensor[0, 0, 10] = 320.0
    tensor[0, 1, 10] = 320.0
    tensor[0, 2, 10] = 180.0
    tensor[0, 3, 10] = 260.0
    tensor[0, 4 + 0, 10] = 0.86

    # Khung Cặp / Balo (class 24) nằm đè ngay giữa khung Người (IoU lớn) với conf=0.40
    tensor[0, 0, 20] = 320.0
    tensor[0, 1, 20] = 330.0
    tensor[0, 2, 20] = 150.0
    tensor[0, 3, 20] = 190.0
    tensor[0, 4 + 24, 20] = 0.40

    # Trụ cứu hỏa (class 10) ở lề trái
    tensor[0, 0, 30] = 120.0
    tensor[0, 1, 30] = 350.0
    tensor[0, 2, 30] = 50.0
    tensor[0, 3, 30] = 110.0
    tensor[0, 4 + 10, 30] = 0.42

    dets = postprocess_yolov8(
        tensor,
        orig_shape=(720, 1280),
        scale=0.5,
        pad=(0, 140),
        conf_thresh=0.50,
        iou_thresh=0.45,
        target_classes=ALL_COCO_CLASSES,
        extra_class_conf_thresh=0.36,
    )
    cls_ids = {d.class_id for d in dets}
    assert cls_ids == {0, 24, 10}


def test_yolov8_gpu_provider_and_cpu_switch():
    """Kiểm tra YOLOv8Detector bật tăng tốc GPU (DirectML/CUDA) và chuyển đổi mượt sang CPU khi tắt use_gpu."""
    model_path = os.path.join(os.path.dirname(__file__), "..", "models", "yolov8n.onnx")
    if not os.path.exists(model_path):
        pytest.skip("Chưa tìm thấy models/yolov8n.onnx")

    det_gpu = YOLOv8Detector(model_path, conf_thresh=0.50, detect_all_obstacles=True, use_gpu=True)
    assert det_gpu.is_ready is True
    import onnxruntime as ort
    avail = set(ort.get_available_providers())
    if "CUDAExecutionProvider" in avail or "DmlExecutionProvider" in avail:
        assert det_gpu.is_gpu_active is True
        assert det_gpu.active_provider in ("CUDAExecutionProvider", "DmlExecutionProvider")
        assert ("GPU" in det_gpu.device_label) or ("CUDA" in det_gpu.device_label)

    # Chuyển động sang CPU khi tắt GPU
    det_gpu.set_use_gpu(False)
    assert det_gpu.is_ready is True
    assert det_gpu.is_gpu_active is False
    assert det_gpu.active_provider == "CPUExecutionProvider"
    assert det_gpu.device_label == "CPU"


def test_yolo_world_open_vocabulary_onnx_loads_custom_classes_and_infers():
    """Kiểm tra mô hình YOLO-World v2 ONNX nạp đủ 30 lớp mở rộng (Cột điện, Cây cối, Cái bút, Cặp/Balo...) và chạy suy luận."""
    model_path = os.path.join(os.path.dirname(__file__), "..", "models", "yolov8m-worldv2.onnx")
    if not os.path.exists(model_path):
        pytest.skip("Chưa tìm thấy models/yolov8m-worldv2.onnx")

    det = YOLOv8Detector(model_path, conf_thresh=0.45, detect_all_obstacles=True, use_gpu=True)
    assert det.is_ready is True
    assert det.model_short_name in ("YOLO-World", "YOLO-World M")
    assert det.custom_classes is not None
    assert len(det.custom_classes) == 30
    assert det.custom_classes[4] == "Cột điện"
    assert det.custom_classes[6] == "Cây cối"
    assert det.custom_classes[8] == "Cái bút"
    assert det.custom_classes[17] == "Cặp / Balo"

    img = np.full((360, 640, 3), 120, dtype=np.uint8)
    dets, lat_ms = det.detect(img)
    assert isinstance(dets, list)
    assert lat_ms > 0.0


def test_concurrent_directml_detector_and_depth_thread_safety():
    """
    Kiểm thử chống văng tiến trình (Access Violation 0xC0000005 trên DirectML / D3D12)
    khi YOLO-World v2 Medium và Depth Anything V2 chạy song song trên 2 luồng GPU qua ORT_GPU_LOCK.
    """
    import threading
    from depth_worker import DepthEstimator

    base_dir = os.path.join(os.path.dirname(__file__), "..", "models")
    world_path = os.path.join(base_dir, "yolov8m-worldv2.onnx")
    depth_path = os.path.join(base_dir, "depth_anything_v2_small_fp16.onnx")
    if not (os.path.exists(world_path) and os.path.exists(depth_path)):
        pytest.skip("Thiếu mô hình YOLO-World M hoặc Depth Anything V2 ONNX")

    det_world = YOLOv8Detector(world_path, conf_thresh=0.45, detect_all_obstacles=True, use_gpu=True)
    dep = DepthEstimator(depth_path, input_size=224, use_gpu=True)
    assert det_world.is_ready and dep.is_ready

    frame = np.full((480, 640, 3), 128, dtype=np.uint8)
    errors = []

    def _run_yolo():
        try:
            for _ in range(15):
                dets, lat = det_world.detect(frame)
                assert isinstance(dets, list) and lat > 0.0
        except Exception as exc:
            errors.append(exc)

    def _run_depth():
        try:
            for _ in range(12):
                dm, lat = dep.estimate(frame)
                assert dm is not None and dm.shape == (224, 224) and lat > 0.0
        except Exception as exc:
            errors.append(exc)

    t1 = threading.Thread(target=_run_yolo)
    t2 = threading.Thread(target=_run_depth)
    t1.start()
    t2.start()
    t1.join(timeout=25.0)
    t2.join(timeout=25.0)
    assert not t1.is_alive() and not t2.is_alive()
    assert errors == []


def test_suppress_nested_same_class_and_exclusive_cross_class_duplicates():
    """
    Kiểm tra bộ lọc hậu NMS khử sạch:
    - Hộp con cùng lớp lồng bên trong hộp lớn (vd tựa đầu 'Ghế' nằm trong thân 'Ghế').
    - Hộp trùng lặp khác lớp cùng nhóm vật lý ('Cột điện' đè 'Cột / Trụ'),
      nhưng vẫn giữ nguyên vật cầm tay ('Cặp / Balo') nằm phía trước 'Người'.
    """
    from detector_worker import suppress_duplicate_and_nested_detections, DetectionTracker

    raw = [
        Detection(350.0, 180.0, 820.0, 700.0, 0.89, 0, "Người"),
        # Hai khung Ghế lồng nhau (giống hệt ảnh thực tế: tựa đầu nằm trong lưng ghế, IoU ~0.27 nhưng IoMin > 0.85)
        Detection(240.0, 310.0, 440.0, 700.0, 0.61, 23, "Ghế"),
        Detection(285.0, 315.0, 430.0, 430.0, 0.64, 23, "Ghế"),
        # Hai nhãn cột đè lên cùng 1 vật thể -> chỉ giữ 'Cột điện' (0.66 > 0.55)
        Detection(90.0, 120.0, 165.0, 620.0, 0.66, 4, "Cột điện"),
        Detection(94.0, 125.0, 162.0, 615.0, 0.55, 29, "Cột / Trụ"),
        # Cặp / Balo giơ trước Người -> phải được giữ lại cùng với Người
        Detection(430.0, 360.0, 640.0, 610.0, 0.58, 17, "Cặp / Balo"),
    ]
    cleaned = suppress_duplicate_and_nested_detections(raw, (720, 1280), is_custom_vocab=True)
    names = [d.class_name for d in cleaned]
    assert names.count("Ghế") == 1, f"Còn khung Ghế lồng nhau: {names}"
    assert "Cột điện" in names and "Cột / Trụ" not in names
    assert "Người" in names and "Cặp / Balo" in names

    # Kiểm tra thêm: nhiễu 1-frame của lớp phụ (Ghế 0.55 xuất hiện đúng 1 frame rồi biến mất) không được nháy lên màn hình
    tracker = DetectionTracker(max_missed=5)
    out_f1 = tracker.update([Detection(240.0, 310.0, 440.0, 700.0, 0.55, 23, "Ghế")], (720, 1280))
    assert out_f1 == []
    # Nhưng nếu là vật thật xuất hiện ổn định từ frame thứ 2 trở đi thì hiển thị bình thường và khóa cứng không rung
    out_f2 = tracker.update([Detection(241.0, 311.0, 441.0, 701.0, 0.58, 23, "Ghế")], (720, 1280))
    assert len(out_f2) == 1
    out_f3 = tracker.update([Detection(240.5, 310.5, 440.5, 700.5, 0.58, 23, "Ghế")], (720, 1280))
    assert out_f3[0].x1 == out_f2[0].x1 and out_f3[0].y1 == out_f2[0].y1




