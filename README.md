# PHẦN MỀM CẢNH BÁO VA CHẠM TÍCH HỢP RADAR VÀ CAMERA
> **Dự án Môn học:** Công nghệ Phần mềm (CNPM) — Nhóm 5 (Lớp 23KTMT1)  
> **Chuyên ngành:** Kỹ thuật Máy tính – Khoa Điện tử & Trí tuệ Nhân tạo – Trường Đại học Bách khoa, Đại học Đà Nẵng  
> **Tuân thủ chuẩn đặc tả:** IEEE 830-1998 SRS (Software Requirements Specification) & UML 2.5  
> **Kho mã nguồn GitHub:** https://github.com/Thequydo/CNPM_Radar_Camera_Sensor_Fusion

---

## 1. GIỚI THIỆU TỔNG QUAN HỆ THỐNG
Hệ thống là phần mềm desktop đa luồng tích hợp cảm biến radar sóng milimet 24 GHz (**Hi-Link HLK-LD2450**) và **Camera HD (YOLO-World v2 / YOLOv8n ONNX trên GPU DirectML, tự động dự phòng CPU)** nhằm phát hiện đối tượng, bám vết, đo cự ly – vận tốc – thời gian tới va chạm (**TTC**) và phát cảnh báo âm thanh kèm giọng nói tiếng Việt theo thời gian thực.

---

## 2. YÊU CẦU MÔI TRƯỜNG & CÀI ĐẶT

### 2.1. Yêu cầu hệ thống:
- Hệ điều hành: **Windows 10 / Windows 11 (64-bit)**.
- Python: **Python 3.11.15 (64-bit)** (hỗ trợ Python 3.11+).
- Cơ sở dữ liệu: **MySQL / MariaDB** (`127.0.0.1:3306`, tùy chọn — tự động chuyển mạch dự phòng sang **SQLite cục bộ** và đồng bộ 2 chiều qua `DBProxy`).
- Cảm biến phần cứng (khi chạy chế độ giám sát trực tiếp):
  * Radar **Hi-Link HLK-LD2450** (USB-UART `256.000 bps`, chu kỳ `10 Hz`, dải cấu hình `0,2 – 6,0 m`).
  * Camera HD `1280 × 720` (webcam USB, webcam laptop hoặc Iriun Webcam).

### 2.2. Cài đặt thư viện phụ thuộc:
```cmd
python -m pip install -r requirements.txt
```

---

## 3. HƯỚNG DẪN KHỞI CHẠY VÀ SỬ DỤNG

### 3.1. Thiết lập lần đầu (First-run Setup):
- Khi chạy lần đầu (CSDL chưa có tài khoản), hộp thoại **"Thiết lập hệ thống lần đầu"** tự động hiển thị để tạo tài khoản **Quản trị viên (`admin`)**.
- Mật khẩu được băm bằng **PBKDF2-HMAC-SHA256 (600.000 vòng lặp, khuyến nghị OWASP)** kèm muối ngẫu nhiên riêng; tự động tạm khóa 5 phút sau 5 lần đăng nhập sai liên tiếp.

### 3.2. Chạy ứng dụng từ mã nguồn:
```cmd
python main.py
```
Hoặc đóng gói tệp thực thi độc lập `GiamSatGiaoThong.exe`:
```cmd
pyinstaller GiamSatGiaoThong.spec --noconfirm
```

### 3.3. Các chức năng chính theo vai trò (RBAC):
- **Người vận hành (`Operator`)** — 2 tab:
  1. **Giám sát trực tiếp:** Bắt đầu/Dừng giám sát, quan sát luồng Camera + khung nhận diện YOLO + Bản đồ Radar 2D (kèm vệt quỹ đạo), chỉ báo 3 mức (`An toàn` / `Cảnh báo` / `Nguy cơ va chạm`), chọn mục tiêu 2 chiều, âm báo WAV kèm giọng nói tiếng Việt.
  2. **Nhật ký sự cố:** Tra cứu sự cố thuộc phạm vi tài khoản, lọc theo mức độ/ngày/từ khóa không dấu, xem ảnh hiện trường phóng to, xuất báo cáo **Excel (`.xlsx`)** và **CSV UTF-8 BOM (`.csv`)**.
- **Quản trị viên (`Admin`)** — đủ 5 tab (kế thừa toàn bộ quyền Operator + 3 tab quản trị):
  3. **Thiết bị:** Quét cổng COM, chọn Camera, đồng bộ hướng trái/phải, hiệu chuẩn quang học (`HFOV`, `Offset X/Y`, `Yaw`).
  4. **Mô phỏng:** Phát lại đồng bộ 6 kịch bản video Nexar MP4 + dữ liệu Radar CSV (`SimulationPlayer`).
  5. **Cấu hình:** Thiết lập ngưỡng khoảng cách/TTC, chọn mô hình ONNX (`YOLO-World v2` / `YOLOv8n`), bật/tắt tăng tốc GPU DirectML và quản lý tài khoản người dùng.

---

## 4. KIỂM THỬ TỰ ĐỘNG & CÔNG CỤ ĐO KIỂM

### 4.1. Chạy bộ 119 ca kiểm thử tự động (`pytest` trên 11 tệp):
```cmd
python -m pytest tests/ -v
```
- **Kết quả kiểm chứng:** **119/119 ca đạt (100%)** trên 11 tệp kiểm thử khi chạy cùng đầy đủ hai mô hình ONNX và máy chủ MySQL/MariaDB tại `127.0.0.1:3306` (tự động `skip` an toàn ca kiểm chứng MySQL trực tiếp hoặc mô hình mở rộng 107 MB nếu chạy độc lập trên gói rút gọn).

### 4.2. Công cụ kiểm tra Radar độc lập qua cổng COM:
```cmd
python test_radar.py COM5 --calibrate
```

### 4.3. Đánh giá độ chính xác (NFR-05):
```cmd
python tools/eval_accuracy.py
```

---

## 5. TRUY XUẤT YÊU CẦU CHỨC NĂNG (FR-01 ĐẾN FR-10)

| Mã FR | Tên chức năng | Mô-đun chính | Kiểm thử tự động |
| :--- | :--- | :--- | :--- |
| **FR-01** | Đăng nhập, băm PBKDF2 (600.000 vòng) & khóa sau 5 lần sai | `login_dialog.py`, `ui_auth.py`, `database.py` | `tests/test_stage7_security.py` |
| **FR-02** | Quản lý người dùng & phân quyền RBAC | `settings_dialog.py`, `ui_audit_settings.py`, `database.py` | `tests/test_stage7_security.py`, `tests/test_mysql_live_verification.py` |
| **FR-03** | Thu thập & giải mã khung nhị phân Radar HLK-LD2450 | `radar_parser.py` | `tests/test_stage1_radar.py`, `tests/test_stage2a_diagnostics.py` |
| **FR-04** | Thu nhận Camera & nhận diện đối tượng ONNX trên GPU | `camera_worker.py`, `detector_worker.py` | `tests/test_stage3_detector.py` |
| **FR-05** | Tự học, lọc nền tĩnh thích nghi & bám vết Kalman 2D | `radar_parser.py` | `tests/test_stage1_radar.py`, `tests/test_stage2a_diagnostics.py` |
| **FR-06** | Chiếu lỗ kim & ghép cặp một–một Mahalanobis + Hungarian | `fusion_engine.py`, `ui_monitoring.py` | `tests/test_stage4_fusion.py`, `tests/test_live_fusion_sync.py` |
| **FR-07** | Tính TTC, cảnh báo 3 mức kèm âm thanh & giọng nói tiếng Việt | `alert_engine.py`, `sound_worker.py` | `tests/test_stage2_alert.py`, `tests/test_stage4_fusion.py` |
| **FR-08** | Gộp sự cố & ghi CSDL kép MySQL/SQLite bất đồng bộ | `alert_engine.py`, `async_logger.py`, `database.py` | `tests/test_stage2_alert.py`, `tests/test_radar_canvas_range.py` |
| **FR-09** | Chọn mục tiêu hai chiều & phát lại mô phỏng MP4 + CSV | `radar_canvas.py`, `simulation_player.py`, `ui_monitoring.py` | `tests/test_stage6_simulation.py`, `tests/test_radar_canvas_range.py` |
| **FR-10** | Tra cứu nhật ký sự cố, xem ảnh hiện trường & xuất Excel/CSV | `ui_audit_settings.py`, `snapshot_dialog.py` | `tests/test_stage8_acceptance.py` |
