# HỆ THỐNG GIÁM SÁT GIAO THÔNG VÀ CẢNH BÁO VA CHẠM THỜI GIAN THỰC (RADAR & CAMERA FUSION)
> **Dự án Môn học:** Công nghệ Phần mềm (CNPM) — Nhóm 5 (Lớp 23KTMT1)  
> **Chuyên ngành:** Kỹ thuật Máy tính – Khoa Điện tử & AI – Trường Đại học Bách Khoa, Đại học Đà Nẵng  
> **Tuân thủ chuẩn đặc tả:** IEEE 830-1998 SRS (Software Requirements Specification) & UML 2.5

---

## 1. GIỚI THIỆU TỔNG QUAN HỆ THỐNG
Hệ thống là phần mềm desktop đa luồng tích hợp cảm biến radar sóng milimet 24 GHz (**Hi-Link HLK-LD2450**) và **Camera HD (YOLOv8n ONNX)** nhằm phát hiện, bám vết, ước lượng cự ly – vận tốc – thời gian tới va chạm (**TTC**) và cảnh báo nguy cơ va chạm theo thời gian thực.

### Kiến trúc 5 tầng:
```
+-------------------------------------------------------------------------------------+
|                       TẦNG 5: GIAO DIỆN HMI CÔNG NGHIỆP (PyQt6)                     |
|  Giám sát trực tiếp (Camera + Radar 2D) | Nhật ký sự cố | Thiết bị | Mô phỏng | Cấu hình |
+-------------------------------------------------------------------------------------+
                                           ^
+-------------------------------------------------------------------------------------+
|                      TẦNG 4: LƯU TRỮ & ĐỒNG BỘ (DBProxy + AsyncLogWorker)           |
|      MySQL/MariaDB chính + SQLite cục bộ dự phòng (đồng bộ 2 chiều) + Xuất Excel/CSV |
+-------------------------------------------------------------------------------------+
                                           ^
+-------------------------------------------------------------------------------------+
|                    TẦNG 3: XỬ LÝ, HỢP NHẤT & CẢNH BÁO                               |
|  YOLOv8n ONNX | RadarPipeline (Kalman 2D + Deadband 14 cm) | Mahalanobis + Hungarian |
|  AlertStateMachine (3 mức: SAFE / WARN / DANGER + Hysteresis) | SoundWorker (WAV)   |
+-------------------------------------------------------------------------------------+
                                           ^
+-------------------------------------------------------------------------------------+
|                    TẦNG 2: THU NHẬN ĐA LUỒNG (QThread)                              |
|        RadarWorker (UART 256.000 bps, 10 Hz) | CameraWorker | SimulationPlayer      |
+-------------------------------------------------------------------------------------+
                                           ^
+-------------------------------------------------------------------------------------+
|                         TẦNG 1: PHẦN CỨNG CẢM BIẾN                                  |
|              Radar HLK-LD2450 + USB–TTL (COM5) | Camera USB / Iriun Webcam          |
+-------------------------------------------------------------------------------------+
```

---

## 2. YÊU CẦU MÔI TRƯỜNG & CÀI ĐẶT

### 2.1. Yêu cầu hệ thống:
- Hệ điều hành: **Windows 10 / Windows 11 (64-bit)**.
- Python: **Python 3.11.15 (64-bit)** (hỗ trợ Python 3.11+).
- Cơ sở dữ liệu: **MySQL / MariaDB** (`127.0.0.1:3306`, tùy chọn — tự động dự phòng sang **SQLite cục bộ** và đồng bộ 2 chiều khi MySQL hoạt động trở lại).
- Cảm biến phần cứng (khi chạy chế độ giám sát trực tiếp):
  * Radar **Hi-Link HLK-LD2450** (USB-UART `256.000 bps`, xuất dữ liệu `10 Hz`).
  * Camera HD `1280 × 720` (webcam USB, webcam laptop hoặc Iriun Webcam).

### 2.2. Cài đặt thư viện phụ thuộc:
```cmd
cd CNPM_Radar_Camera_Sensor_Fusion
python -m pip install -r requirements.txt
```

---

## 3. HƯỚNG DẪN KHỞI CHẠY VÀ SỬ DỤNG

### 3.1. Thiết lập lần đầu (First-run Setup):
- Khi chạy lần đầu (CSDL chưa có tài khoản), hộp thoại **"Thiết lập hệ thống lần đầu"** tự động hiển thị để tạo tài khoản **Quản trị viên (`admin`)**.
- Mật khẩu được băm bằng **PBKDF2-HMAC-SHA256 (600.000 vòng lặp, chuẩn OWASP)** kèm muối ngẫu nhiên riêng cho từng tài khoản; tự động khóa 5 phút sau 5 lần đăng nhập sai liên tiếp.

### 3.2. Chạy ứng dụng:
```cmd
python main.py
```
Hoặc chạy tệp đóng gói độc lập `GiamSatGiaoThong.exe` (tạo từ `pyinstaller GiamSatGiaoThong.spec --noconfirm`).

### 3.3. Các chức năng chính theo vai trò (RBAC):
- **Người vận hành (`Operator`)** — 2 tab:
  1. **Giám sát trực tiếp:** Bắt đầu/Dừng giám sát, quan sát Camera + khung bao YOLOv8n + Bản đồ Radar 2D, chỉ báo 3 mức (`An toàn` / `Cảnh báo` / `Nguy cơ va chạm`), chọn mục tiêu 2 chiều, âm thanh cảnh báo WAV độc lập.
  2. **Nhật ký sự cố:** Tra cứu sự cố cá nhân, lọc theo mức độ/ngày/từ khóa, xem ảnh hiện trường phóng to, xuất báo cáo **Excel (`.xlsx`)** và **CSV (`.csv`)**.
- **Quản trị viên (`Admin`)** — đủ 5 tab (kế thừa toàn bộ quyền Operator + 3 tab quản trị):
  3. **Thiết bị:** Quét cổng COM, chọn Camera, đồng bộ hướng trái/phải, hiệu chuẩn quang học (`HFOV`, `Offset X/Y`, `Yaw`).
  4. **Mô phỏng:** Phát lại đồng bộ kịch bản video MP4 + dữ liệu Radar CSV (`SimulationPlayer`), chế độ sương mù kiểm chứng Radar dự phòng độc lập.
  5. **Cấu hình:** Chỉnh ngưỡng khoảng cách/TTC, ngưỡng tin cậy YOLOv8n, quản lý tài khoản người dùng (thêm/sửa/khóa/phân quyền, bảo vệ tài khoản Admin cuối cùng).

---

## 4. KIỂM THỬ TỰ ĐỘNG & CÔNG CỤ ĐO KIỂM

### 4.1. Chạy toàn bộ 82 ca kiểm thử tự động (`pytest`):
```cmd
python -m pytest tests/ -v
```
- **Kết quả kiểm chứng:** **82/82 ca đạt (100%)** trong `4,83 giây` trên 10 tệp kiểm thử (khi MySQL/MariaDB hoạt động trên `127.0.0.1:3306`; khi tắt MySQL đạt `81 passed, 1 skipped` và tự fallback an toàn sang SQLite).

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
| **FR-01** | Đăng nhập, băm PBKDF2 (600.000 vòng) & khóa sau 5 lần sai | `login_dialog.py`, `database.py` | `tests/test_stage7_security.py` |
| **FR-02** | Quản lý người dùng & phân quyền RBAC | `settings_dialog.py`, `ui_audit_settings.py`, `database.py` | `tests/test_stage7_security.py` |
| **FR-03** | Thu thập & giải mã khung nhị phân Radar HLK-LD2450 | `radar_parser.py` | `tests/test_stage1_radar.py` |
| **FR-04** | Thu nhận Camera & nhận diện YOLOv8n ONNX | `camera_worker.py`, `detector_worker.py` | `tests/test_stage3_detector.py` |
| **FR-05** | Tự học, lọc nền tĩnh thích nghi & bám vết Kalman 2D | `radar_parser.py` | `tests/test_stage1_radar.py`, `tests/test_stage2a_diagnostics.py` |
| **FR-06** | Chiếu lỗ kim, bù trễ & ghép cặp Mahalanobis + Hungarian | `fusion_engine.py` | `tests/test_stage4_fusion.py` |
| **FR-07** | Tính TTC, máy trạng thái 3 mức & âm thanh cảnh báo WAV | `alert_engine.py`, `sound_worker.py` | `tests/test_stage2_alert.py`, `tests/test_radar_canvas_range.py` |
| **FR-08** | Gom sự cố & ghi CSDL kép MySQL/SQLite bất đồng bộ | `alert_engine.py`, `async_logger.py`, `database.py` | `tests/test_stage8_acceptance.py`, `tests/test_mysql_live_verification.py` |
| **FR-09** | Mô phỏng phát lại đồng bộ video MP4 & Radar CSV | `simulation_player.py`, `ui_monitoring.py` | `tests/test_stage6_simulation.py` |
| **FR-10** | Tra cứu nhật ký sự cố, xem ảnh & xuất báo cáo Excel/CSV | `ui_audit_settings.py`, `snapshot_dialog.py` | `tests/test_stage8_acceptance.py` |
