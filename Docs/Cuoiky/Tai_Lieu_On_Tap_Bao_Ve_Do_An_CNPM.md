# TÀI LIỆU ÔN TẬP KIẾN THỨC BẢO VỆ ĐỒ ÁN CÔNG NGHỆ PHẦN MỀM
**Đề tài:** Hệ thống Giám sát Giao thông & Cảnh báo Va chạm Đa cảm biến (Radar 24 GHz + Camera AI)

> Tài liệu tổng hợp toàn bộ nền tảng lý thuyết, công thức toán học, kiến trúc phần mềm và bộ câu hỏi vấn đáp bám sát đúng mã nguồn hiện tại của dự án (`C:\DAIHOC\CNPM_Project`).

---

## PHẦN 1. TỔNG QUAN ĐỀ TÀI & KIẾN TRÚC HỆ THỐNG

### 1.1. Bài toán & Lý do kết hợp Radar + Camera
- **Hạn chế của Camera đơn lẻ:** Không đo trực tiếp được khoảng cách mét và vận tốc tiếp cận thực; dễ suy giảm chất lượng khi ngược sáng, ban đêm, mưa/sương mù hoặc che khuất.
- **Hạn chế của Radar đơn lẻ:** Không phân loại được đối tượng (không biết là `Người`, `Xe máy`, `Ô tô` hay `Xe tải`); dễ xuất hiện phản xạ đa đường (nhiều điểm trên cùng một thân xe) hoặc phản xạ tĩnh (tường, cột, biển báo).
- **Giải pháp Sensor Fusion (Hợp nhất đa cảm biến):**
  - **Radar HLK-LD2450 (24 GHz FMCW):** Đo chính xác tọa độ 2D $(x_m, y_m)$, khoảng cách $d$, vận tốc Doppler và tốc độ tiếp cận thực theo thời gian thực ngay cả trong điều kiện thiếu sáng/sương mù.
  - **Camera + YOLOv8-nano (ONNX):** Phát hiện và phân loại 6 nhóm đối tượng giao thông (`Người`, `Xe đạp`, `Ô tô`, `Xe máy`, `Xe buýt`, `Xe tải`).
  - **Hợp nhất:** Kết hợp điểm mạnh của cả hai cảm biến để cảnh báo sớm nguy cơ va chạm theo **khoảng cách** và **TTC (Time-To-Collision)**, giảm báo động giả và lưu nhật ký sự cố có bằng chứng hình ảnh.

### 1.2. Kiến trúc phần mềm & Đa luồng (Multi-threading)
- **Giao diện Desktop (PyQt6):** Tách mô-đun theo mẫu **Mixin** trên `MainWindow`:
  - `MonitoringMixin` ([ui_monitoring.py](file:///C:/DAIHOC/CNPM_Project/ui_monitoring.py)): điều phối luồng Radar, Camera, AI, Fusion, Bản đồ Radar 2D và cảnh báo thời gian thực.
  - `AuditSettingsMixin` ([ui_audit_settings.py](file:///C:/DAIHOC/CNPM_Project/ui_audit_settings.py)): nhật ký sự cố, xem ảnh hiện trường, xuất báo cáo Excel/CSV, cấu hình tham số.
  - `AuthMixin` ([ui_auth.py](file:///C:/DAIHOC/CNPM_Project/ui_auth.py)): đăng nhập, đăng ký, phân quyền RBAC và kiểm tra sức khỏe kết nối CSDL định kỳ.
  - `RadarCanvas` ([radar_canvas.py](file:///C:/DAIHOC/CNPM_Project/radar_canvas.py)): vẽ bản đồ quét Radar 2D (Bird's-Eye View) với các vùng màu An toàn / Cảnh báo / Báo động.
- **Tách luồng xử lý (`QThread` / `threading.Thread`) để giao diện không bị đơ:**
  - `CameraWorker` (`camera_worker.py`): đọc khung hình $1280 \times 720$ @ 30 FPS qua DirectShow / RTSP / video.
  - `DetectorWorker` (`detector_worker.py`): chạy suy luận YOLOv8n + `DetectionTracker` độc lập; tự động ghi đè khung cũ (`_latest_frame`) để luôn xử lý khung mới nhất, không dồn ứ hàng đợi.
  - `RadarWorker` (`radar_parser.py`): đọc cổng Serial (`COM5`, baudrate `256000`), giải mã nhị phân và chạy pipeline lọc/bám vết (~10 Hz).
  - `SimulationPlayer` (`simulation_player.py`): phát lại đồng bộ Video + Radar CSV trong chế độ Mô phỏng.
  - `SoundWorker` (`sound_worker.py`): phát âm thanh cảnh báo trên luồng riêng.
  - `AsyncLogWorker` (`async_logger.py`): nén ảnh JPEG + vẽ OSD và ghi CSDL (MySQL/SQLite) bất đồng bộ qua `queue.Queue`, đồng thời xả sạch hàng đợi khi tắt ứng dụng.

```mermaid
flowchart LR
    R["Radar HLK-LD2450 (COM5, 10Hz)"] --> RP["RadarPipeline (Giải mã -> Lọc -> Nền -> Kalman Tracker)"]
    C["Camera (30 FPS)"] --> DW["DetectorWorker (YOLOv8n ONNX + DetectionTracker)"]
    C --> LK["Lucas-Kanade Optical Flow (Nội suy giữa các nhịp YOLO)"]
    RP --> FE["FusionEngine (Pin-hole + Motion Comp + Mahalanobis + Hungarian)"]
    DW --> FE
    LK --> FE
    RP --> ASM["AlertStateMachine (Hysteresis + Near-Hold + Corridor TTC)"]
    ASM --> UI["Giao diện HMI (Camera View + RadarCanvas + Banner + Âm thanh)"]
    ASM --> IA["IncidentAggregator & Live Stop Trigger"]
    IA --> AL["AsyncLogWorker (Chụp OSD + Ghi CSDL)"]
    AL --> DB["MySQL (Ưu tiên) / SQLite WAL (Fallback)"]
```

---

## PHẦN 2. LÝ THUYẾT CẢM BIẾN & XỬ LÝ TÍN HIỆU RADAR (`radar_parser.py`)

### 2.1. Nguyên lý Radar FMCW 24 GHz (HLK-LD2450)
- **FMCW (Frequency-Modulated Continuous Wave):** Cảm biến phát sóng liên tục có tần số quét tuyến tính theo thời gian (chirp) ở dải băng tần **24 GHz**.
  - Độ lệch tần số giữa sóng phát và sóng phản xạ ($\Delta f$) tỉ lệ thuận với thời gian truyền $\rightarrow$ tính ra **khoảng cách**.
  - Độ dịch tần số **Doppler** giữa các chirp liên tiếp $\rightarrow$ tính ra **vận tốc hướng tâm**.
  - Chuỗi ăng-ten thu (MIMO / nhiều kênh thu) lệch pha $\rightarrow$ ước lượng **góc phương vị** ($\theta$), từ đó đổi ra tọa độ $X, Y$.
- **Lưu ý vật lý quan trọng:** Vì đo theo hiệu ứng Doppler và lọc clutter tĩnh, HLK-LD2450 nhạy với **vật thể chuyển động**; các đồ vật đứng yên hoàn toàn (tường, bàn, giá quần áo) thường không phát ra mục tiêu động.

### 2.2. Giao thức truyền thông nối tiếp & Giải mã khung nhị phân 30 byte
- **Cấu hình Serial:** `baudrate = 256000`.
- **Cấu trúc 1 khung đo (`FRAME_SIZE = 30` byte):**
  - **Header (4 byte):** `AA FF 03 00`
  - **3 khe mục tiêu (mỗi khe 8 byte = 24 byte):** nếu cả 8 byte đều là `0x00` thì khe đó trống.
    - `x_mm` (2 byte): tọa độ ngang (mm), trái âm / phải dương.
    - `y_mm` (2 byte): tọa độ dọc hướng ra phía trước cảm biến (mm). Hệ thống **bác bỏ ngay nếu `y_mm <= 0`** (không dùng `abs(y)` vì vật không thể nằm sau lưng radar).
    - `v_cms` (2 byte): vận tốc (cm/s), quy đổi `speed_kmh = v_cms * 0.036`.
    - `res_mm` (2 byte): độ phân giải khoảng cách (mm).
  - **Tail (2 byte):** `55 CC`
- **Mã hóa số nguyên có dấu 16-bit kiểu Hi-Link (Sign-Magnitude, KHÔNG phải bù 2!):**
  - **Bit 15 (`0x8000`)** là bit dấu: `1` là dương (`+`), `0` là âm (`-`).
  - **15 bit thấp (`0x7FFF`)** là độ lớn.
- **Đồng bộ luồng byte (`RadarStreamDecoder`):** Chịu được byte rác xen giữa và khung bị cắt làm nhiều mảnh khi đọc Serial bằng bộ đệm `bytearray` tìm `HEADER_BYTES` và kiểm tra `TAIL_BYTES` đúng ở byte `28..30`.
- **Bắt tay bật chế độ Đa mục tiêu (`configure_ld2450_multitarget`):**
  - Gửi tuần tự: `Enable Config (0x00FF)` $\rightarrow$ `Multi-Target (0x0090)` $\rightarrow$ `Query Mode (0x0091)` kiểm tra ACK (`0x0002` là Multi-Target, `0x0001` là Single-Target) $\rightarrow$ `End Config (0x00FE)`.

### 2.3. Chuỗi xử lý `TargetPipeline`
1. **Chuyển tọa độ cực & vận tốc:**
   - Khoảng cách Euclid: $d = \sqrt{x_m^2 + y_m^2}$
   - Góc phương vị: $\theta = \operatorname{atan2}(x_m, y_m)$ (đổi sang độ)
2. **Lọc phạm vi & góc quét (`filter_targets_by_range`):**
   - Trong chế độ thực tế (`config.json`): chỉ giữ mục tiêu có $y_m > 0$, $0.5\,\text{m} \le d \le 6.0\,\text{m}$ (`min_range_m = 0.5`, `max_range_m = 6.0`) và $|\theta| \le 60^\circ$ (`max_angle_deg = 60.0`).
   - Lý do: giảm nhiễu phản xạ ở vùng quá gần cảm biến và rìa góc khuất ngoài búp sóng thiết kế.
3. **Mô hình loại bỏ nền tĩnh (`BackgroundModel`):**
   - Chia không gian thành lưới ô vuông kích thước `grid_size_m = 0.10 m`.
   - **Hiệu chuẩn chủ động (5 giây):** thu thập các điểm phản xạ tĩnh, ô nào xuất hiện $\ge 70\%$ tổng số khung (`occupancy_ratio = 0.70`) được ghi vào `background.json`; khi vận hành, mục tiêu nằm trong bán kính `tolerance_m = 0.15 m` quanh điểm nền bị loại bỏ.
   - **Tự học nền thích nghi (`update_auto_background`):** vật đứng yên (`|speed_kmh| <= 0.35`) liên tục $\ge 8.0\,\text{s}$ ($\ge 40$ khung) tự động đưa vào nền tĩnh; tự xóa khi hết hạn `4.0 s` hoặc khi phát hiện xe đang chạy ($\ge 2$ mục tiêu có tốc độ $\ge 3.5\,\text{km/h}$).
4. **Bộ bám vết đa mục tiêu (`RadarTracker`):**
   - **Kalman Filter 2D vận tốc hằng (Constant-Velocity):** vector trạng thái $\mathbf{x} = [x, y, v_x, v_y]^T$.
     - Bước **Predict:** $\hat{\mathbf{x}}_{k|k-1} = F\mathbf{x}_{k-1}$, $\hat{P}_{k|k-1} = F P_{k-1} F^T + Q$ giúp dự đoán vị trí ở khung tiếp theo và trượt mượt khi mất tín hiệu tạm thời.
     - Bước **Update:** cập nhật trạng thái theo phép đo $(x_m, y_m)$ với hiệp phương sai nhiễu đo $R$ điều chỉnh thích nghi theo `smoothing_alpha` (mặc định `0.6`).
   - **Ghép cặp 1-1 toàn cục bằng thuật toán Hungarian (`_hungarian_assign_radar`):**
     - Chi phí kết hợp khoảng cách Euclid, khoảng cách **Mahalanobis** trong cổng `association_gate_m = 0.5 m`, và phạt đổi dấu vận tốc ngược chiều (`+0.8`) để tránh hoán đổi ID khi hai mục tiêu cắt ngang nhau.
   - **Chống nhiễu xác nhận & giữ dấu:**
     - Chỉ xuất mục tiêu khi xuất hiện liên tiếp $\ge$ `confirm_frames = 3` khung.
     - Xóa track khi mất dấu quá `max_missed_frames = 5` khung.
   - **Tính `closing_speed_mps` & `TTC` (Time-To-Collision):**
     - Kết hợp **Hồi quy tuyến tính OLS** trên cửa sổ trượt $N = 6$ khung gần nhất (lấy độ dốc âm $-dD/dt$) với vận tốc hướng tâm Kalman $v_{\text{kf}} = -\frac{x v_x + y v_y}{\max(0.15, d)}$ theo tỉ lệ $0.62 \cdot v_{\text{OLS}} + 0.38 \cdot v_{\text{kf}}$, làm mượt EMA.
     - Công thức TTC:
       $$\text{TTC} = \frac{d}{v_{\text{closing}}} \quad (\text{chỉ tính khi } v_{\text{closing}} > 0.3\,\text{m/s})$$

---

## PHẦN 3. THỊ GIÁC MÁY TÍNH & NHẬN DIỆN ĐỐI TƯỢNG (`detector_worker.py`, `ui_monitoring.py`)

### 3.1. Mô hình YOLOv8-nano & Tiền xử lý / Hậu xử lý
- **Runtime:** `ONNX Runtime` chạy tệp `models/yolov8n.onnx` (có cơ chế fallback sang OpenCV DNN nếu cần).
- **Tiền xử lý Letterbox (`640 × 640`):** thu phóng ảnh theo tỉ lệ $\min(640/h, 640/w)$ và đệm viền xám RGB `(114, 114, 114)` để **giữ nguyên tỉ lệ hình học**, không làm méo vật thể.
- **Giải mã Tensor đầu ra `(1, 84, 8400)`:**
  - `8400` ứng viên neo (anchor) trên các tầng feature map; mỗi ứng viên gồm 4 tọa độ $(c_x, c_y, w, h)$ và 80 xác suất lớp COCO.
  - Chỉ giữ 6 lớp giao thông mục tiêu (`TARGET_CLASSES`): `0: Người`, `1: Xe đạp`, `2: Ô tô`, `3: Xe máy`, `5: Xe buýt`, `7: Xe tải`.
  - Lọc ngưỡng tin cậy `conf_thresh = 0.50` và khử hộp trùng bằng **NMS (Non-Maximum Suppression)** với `iou_thresh = 0.45`, sau đó khôi phục tọa độ về khung hình gốc.

### 3.2. Tăng cường ảnh thiếu sáng & Nội suy bám vết
- **Tăng cường ảnh đêm / mưa tối (`enhance_low_light_frame`):**
  - Khi độ sáng trung bình nằm trong khoảng $[2.0, 88.0)$, áp dụng **hiệu chỉnh Gamma** ($\gamma \in [0.42, 0.85]$) kết hợp cân bằng histogram thích nghi cục bộ **CLAHE** (`clipLimit = 1.9`, lưới $8 \times 8$) trên kênh độ sáng **L** của không gian màu **CIE LAB** (không làm sai lệch màu sắc RGB).
- **Bám vết thị giác (`DetectionTracker`):** Kalman Filter + Hungarian Assignment theo IoU & vị trí tâm giữa các khung YOLO, làm mượt kích thước/vị trí bounding box và giữ ổn định nhãn qua các khung chớp tắt (`max_missed = 10`).
- **Nội suy giữa các nhịp suy luận (`_propagate_detections_lk`):** Do YOLO chạy trên luồng nền có độ trễ lớn hơn 30 FPS hiển thị, luồng hiển thị dùng **Sparse Lucas-Kanade Optical Flow** (`cv2.calcOpticalFlowPyrLK`) trên ảnh thu nhỏ $320 \times 180$ để dịch chuyển mượt các bounding box ở các khung xen kẽ (~0.4 ms).

---

## PHẦN 4. HỢP NHẤT ĐA CẢM BIẾN (SENSOR FUSION — `fusion_engine.py`)

### 4.1. Chiếu tọa độ Radar 2D lên mặt phẳng ảnh Camera (Pin-hole Camera Model)
Từ tọa độ Radar $(x_m, y_m)$, hệ thống thực hiện chuỗi biến đổi không gian:
1. **Đảo chiều trục ngang (nếu cần):** $\text{adj}_x = -x_m$ khi `invert_radar_x = True`.
2. **Bù góc xoay lệch trục ngoại (Extrinsic Yaw `yaw_offset_deg`):**
   $$x_{\text{rot}} = \text{adj}_x \cos\alpha - y_m \sin\alpha, \quad y_{\text{rot}} = \text{adj}_x \sin\alpha + y_m \cos\alpha$$
3. **Bù tịnh tiến vị trí lắp đặt (`offset_x_m`, `offset_y_m`):**
   $$x_{\text{cam}} = x_{\text{rot}} - \Delta x, \quad y_{\text{cam}} = y_{\text{rot}} - \Delta y$$
4. **Chiếu phối cảnh Pin-hole theo góc mở ngang $HFOV$ (tâm `hfov_deg` trong `config.json` hiện là `70.0°`):**
   $$f_x = \frac{W / 2}{\tan(\text{HFOV} / 2)}, \quad p_x = \frac{W}{2} + \frac{x_{\text{cam}}}{y_{\text{cam}}} \cdot f_x \quad (\text{khi } y_{\text{cam}} > 0.10\,\text{m})$$

### 4.2. Đồng bộ thời gian (Motion Compensation)
- Radar phát ở ~10 Hz (chu kỳ 100 ms), Camera hiển thị ở 30 FPS (33 ms). Độ lệch thời gian $\Delta t = t_{\text{camera}} - t_{\text{radar\_rx}}$ (chặn tối đa `0.15 s`).
- Hàm `compensate_radar_motion` ngoại suy cự ly mục tiêu theo vận tốc hướng tâm:
  $$d_{\text{new}} = \max\left(0.15,\; d + v_{\text{mps}} \cdot \Delta t\right)$$
  giúp khung Radar chiếu khớp chính xác hơn lên xe đang chạy nhanh.

### 4.3. Ghép cặp 1-1 tối ưu toàn cục (Mahalanobis + Hungarian Assignment)
- Áp dụng **Strategy Pattern** qua giao diện `IAssociator` và lớp mặc định `MahalanobisAssociator`:
  - Độ bất định vị trí chiếu từ Radar (sai số góc HLK-LD2450 $\sigma_\theta \approx 3.5^\circ$):
    $$\sigma_{\text{rad}} = \max\left(22.0,\; f_x \left(1 + \left(\frac{x_{\text{cam}}}{y_{\text{cam}}}\right)^2\right) \tan 3.5^\circ\right)$$
  - Độ bất định hộp nhận diện Camera: $\sigma_{\text{cam}} = \max(32.0,\; 0.38 \cdot w_{\text{box}})$.
  - Bình phương khoảng cách **Mahalanobis 1D** theo trục hoành:
    $$D_M^2 = \frac{|p_x - c_x|^2}{\sigma_{\text{rad}}^2 + \sigma_{\text{cam}}^2}$$
  - Chỉ cho phép ghép khi $p_x \in [x_1 - 45,\; x_2 + 45]$ và ($D_M^2 \le 4.5$ hoặc $|p_x - c_x| \le \max(0.6 \cdot w_{\text{box}}, 80)$).
  - Ma trận chi phí đưa vào **Hungarian Algorithm** (`_hungarian_assign_fusion`) để tìm phép ghép 1-1 tổng chi phí nhỏ nhất toàn cục (tốt hơn Greedy ở chỗ không bị tranh cặp sai khi 2 vật cản gần nhau).

### 4.4. Xử lý các tình huống biên thực tế
1. **Khử phản xạ đa đường (Multipath Deduplication):** Một chiếc ô tô/xe tải lớn thường phản xạ 2 chấm radar trên cùng thân xe. Hệ thống giữ điểm đại diện chính và loại bỏ chấm dư nếu nằm trong cùng bbox xe và có $|\Delta x| \le 0.65\,\text{m}$, $|\Delta y| \le 0.90\,\text{m}$, $|\Delta v| \le 4.5\,\text{km/h}$.
2. **Che khuất RCS lớn (Big RCS Masking):** Khi người đi bộ đứng cạnh xe tải/ô tô lớn, phản xạ radar của xe lớn có thể át tín hiệu người đi bộ. `FusionEngine` lưu tạm cự ly người đi bộ tối đa `2.0 s` (`_person_rcs_memory`) để giữ dấu cảnh báo `RCS_ASSIST` nếu người vừa bị mất tín hiệu radar cạnh xe lớn.
3. **Đánh giá tầm nhìn Camera & Dự phòng Radar (`assess_camera_visibility`):**
   - Tính độ nét bằng phương sai toán tử **Laplacian** ($\text{var}(\nabla^2 I)$) và độ sáng trung bình trên ảnh thu nhỏ $320 \times 180$.
   - Nếu độ sáng `< 32.0` $\rightarrow$ `LOW_LIGHT`; nếu độ nét `< 45.0` $\rightarrow$ `FOG_BLUR` (kích hoạt hiển thị dự phòng ưu tiên Radar trên khung hình Camera).

---

## PHẦN 5. ĐỘNG CƠ CẢNH BÁO, GOM SỰ CỐ & GHI NHẬT KÝ (`alert_engine.py`, `async_logger.py`)

### 5.1. Máy trạng thái 3 mức (`AlertStateMachine`)
Các ngưỡng cấu hình mặc định trong `config.json`:
- `warn_distance_m = 3.5 m`, `warn_ttc_sec = 3.0 s`
- `danger_distance_m = 1.8 m`, `danger_ttc_sec = 1.8 s`
- `min_closing_speed_mps = 0.3 m/s`

Quy tắc phân mức cho từng mục tiêu hợp lệ (`valid=True` và `in_ego_path=True`):
1. **Quy tắc an toàn bắt buộc cho vật đứng yên:** Nếu $v_{\text{closing}} \le 0.3\,\text{m/s}$, mục tiêu **tuyệt đối không được kích hoạt mức ĐỎ (`Nguy cơ va chạm`)**, dù đứng rất gần (tối đa chỉ lên mức VÀNG `Có vật trong vùng cảnh báo`).
2. **Ở cự ly gần ($d < 3.5\,\text{m}$):**
   - **ĐỎ (`Nguy cơ va chạm`):** đang tiến lại gần ($v_{\text{closing}} > 0.3\,\text{m/s}$) VÀ ($d < 1.8\,\text{m}$ HOẶC ($\text{TTC} < 1.8\,\text{s}$ trong hành lang làn xe $|x_m| \le 1.8\,\text{m}$)).
   - **VÀNG (`Có vật trong vùng cảnh báo`):** các trường hợp còn lại có $d < 3.5\,\text{m}$.
3. **Ở cự ly xa ($d \ge 3.5\,\text{m}$):** Chỉ cảnh báo khi vật nằm trong hành lang làn xe $|x_m| \le 1.8\,\text{m}$ và đang tiến lại gần theo ngưỡng TTC ($\text{TTC} < 1.8\,\text{s} \rightarrow$ ĐỎ; $\text{TTC} < 3.0\,\text{s} \rightarrow$ VÀNG).

### 5.2. Hysteresis & Giữ cảnh báo vùng mù (Near-Zone Blind Hold)
- **Hysteresis chống nhấp nháy:**
  - **Nâng mức:** tức thời **0 ms** (SAFE $\rightarrow$ WARN $\rightarrow$ DANGER) để không lỡ thời điểm phanh.
  - **Hạ mức:** chỉ hạ khi điều kiện an toàn hơn duy trì liên tục $\ge$ `hysteresis_sec` (`1.0 s` mặc định; rút gọn xuống `0.5 s` ở chế độ quét thực tế / phát lại cắt sẵn).
- **Giữ cảnh báo vùng mù:** Nếu mục tiêu đã xác nhận ($\ge 3$ khung) đang tiến lại gần và biến mất khi $d < 1.2\,\text{m}$ (`near_hold_range_m`), máy trạng thái giữ mức ĐỎ thêm `near_hold_sec` (`2.0 s` mặc định; `0.8 s` khi quét thực tế) kèm ghi chú `"mục tiêu vào vùng mù"`.

### 5.3. Gom sự cố & Quy tắc lưu Nhật ký hiện trường
- **`IncidentAggregator`:** Gom chuỗi khung cảnh báo liên tục thành 1 sự cố; chỉ chốt kết thúc khi trạng thái trở về *An toàn* liên tục $\ge$ `cooldown_sec` (`2.0 s` mô phỏng, `0.5 s` quét thực tế), cập nhật cực trị `min_distance_m`, `max_speed_kmh`, `min_ttc_sec` và nâng cấp nhãn nếu khung sau Camera mới nhận diện ra.
- **Quy tắc lưu nhật ký & chụp ảnh (`_maybe_save_live_incident_now` & `_finalize_and_queue_incident`):**
  - **Chỉ lưu mức `Nguy cơ va chạm` (`DANGER`)**, không lưu rác các sự kiện mức Vàng (`Có vật trong vùng cảnh báo`).
  - **Ở chế độ Quét thực tế:** với **1 vật thể duy nhất**, sau khi kích hoạt `Nguy cơ va chạm`, hệ thống chờ đúng lúc vật thể đó **dừng lại sau va chạm** ($|v_{\text{closing}}| \le 0.3\,\text{m/s}$ và $|v| < 1.0\,\text{km/h}$ duy trì $\ge 0.4\,\text{s}$) để chụp và ghi đúng **1 ảnh + 1 bản ghi**; nếu vật thể đi thẳng qua khỏi vùng quét thì chốt khi kết thúc sự cố.
  - **Ở chế độ Mô phỏng:** chụp và lưu 1 ảnh tại thời điểm cực trị gần nhất khi sự cố `Nguy cơ va chạm` kết thúc.

---

## PHẦN 6. CÔNG NGHỆ PHẦN MỀM, CƠ SỞ DỮ LIỆU, BẢO MẬT & KIỂM THỬ

### 6.1. Cơ sở dữ liệu kép (MySQL ưu tiên + SQLite Fallback)
- Cấu hình trong `config.json`: `"db_backend": "mysql"` (XAMPP/MariaDB port `3306`, DB `traffic_radar_db`).
- **Mẫu Proxy (`DBProxyConnection` & `DBProxyCursor` trong `database.py`):**
  - Dùng chung một API truy vấn cho cả SQLite và MySQL: tự chuyển placeholder `?` $\rightarrow$ `%s`, chuyển `ON CONFLICT DO UPDATE` $\rightarrow$ `ON DUPLICATE KEY UPDATE`, chuẩn hóa `fetchall()` luôn trả về `list`.
  - **Health Check bất đồng bộ:** `db_health_timer` kiểm tra cổng MySQL mỗi `3 s` trên luồng nền (không block UI); nếu MySQL tắt, tự động chuyển sang **SQLite chế độ WAL (`PRAGMA journal_mode=WAL`, `synchronous=NORMAL`)** để ghi/đọc đồng thời mượt mà.
  - **Tự đồng bộ dữ liệu khởi tạo (`sync_sqlite_to_mysql`):** nếu MySQL mới tạo bảng trống, tự động nạp người dùng, cấu hình và sự cố từ SQLite sang.
- **5 bảng dữ liệu chính:** `users`, `login_log`, `alert_logs`, `incidents`, `system_settings`.

### 6.2. Bảo mật xác thực & Phân quyền (RBAC)
- **Băm mật khẩu an toàn (`PBKDF2-HMAC-SHA256`):**
  - Sử dụng **600.000 vòng lặp** (`auth_pbkdf2_iterations = 600000`) kèm **Salt ngẫu nhiên riêng cho từng tài khoản** (chống tấn công từ điển & Rainbow Table), so sánh băm bằng `hmac.compare_digest` (chống Timing Attack).
- **Chống vét cạn mật khẩu (Brute-force Protection):**
  - Sai quá **5 lần liên tiếp** (`max_failed_logins = 5`) $\rightarrow$ khóa tài khoản **5 phút** (`lockout_duration_sec = 300`), mọi lượt đăng nhập đều ghi vết vào bảng `login_log`.
- **Phân quyền 2 vai trò (RBAC):**
  - **Admin (`admin`):** xem/lọc nhật ký của mọi tài khoản, quản lý người dùng, chỉnh ngưỡng cảnh báo, thông số hiệu chuẩn Radar–Camera, bảng gỡ lỗi Radar, chế độ Mô phỏng nâng cao.
  - **Operator (`operator`):** giao diện giám sát tinh gọn; chỉ được xem và xuất nhật ký sự cố do chính tài khoản mình ghi nhận (*Multi-user Isolation* qua `user_id`/`username`).

### 6.3. Kiểm thử & Đóng gói triển khai
- **Kiểm thử tự động (`pytest`):** toàn bộ tầng xử lý lõi (`radar_parser`, `detector_worker`, `fusion_engine`, `alert_engine`, `database`) được viết thuần Python tách khỏi PyQt6, giúp kiểm thử đơn vị (Unit Test) và tích hợp (Integration Test) đạt **78/78 ca kiểm thử PASSED** (chạy gần nhất sau lần sửa cuối: `78 passed in 4.83s`).
- **Đóng gói phát hành:** đóng gói thành tệp thực thi Windows độc lập [GiamSatGiaoThong.exe](file:///C:/DAIHOC/CNPM_Project/GiamSatGiaoThong.exe) qua **PyInstaller** kèm định danh `AppUserModelID` trên Windows Taskbar.

---

## PHẦN 7. BỘ CÂU HỎI VẤN ĐÁP HỘI ĐỒNG THƯỜNG GẶP (Q&A)

### Câu 1. Tại sao dùng Radar FMCW 24 GHz (HLK-LD2450) kết hợp Camera thay vì chỉ dùng Camera hoặc Cảm biến siêu âm?
- **Trả lời:** Cảm biến siêu âm tầm đo hẹp (~2–4 m), góc mở hẹp, không đo trực tiếp vận tốc Doppler và hay bị nhiễu gió ngoài trời. Camera đo sâu đơn mắt sai số lớn khi kích thước xe khác nhau và yếu trong sương mù/đêm tối. Radar FMCW 24 GHz đo trực tiếp cự ly, góc phương vị và vận tốc Doppler mọi thời tiết; kết hợp Camera YOLO giúp biết cả **"vật là gì"** và **"cách bao xa, lao tới nhanh cỡ nào"**.

### Câu 2. Radar chạy ~10 Hz còn Camera chạy 30 FPS thì đồng bộ dữ liệu hai cảm biến bằng cách nào?
- **Trả lời:** Hệ thống dùng hai kỹ thuật bổ trợ:
  1. Ở nhánh Radar $\rightarrow$ Camera: lưu mốc thời gian gói radar gần nhất (`_last_radar_rx_t`), tính $\Delta t$ (giới hạn tối đa `0.15 s`) và gọi `compensate_radar_motion` ngoại suy vị trí radar theo vận tốc hướng tâm đến đúng thời điểm khung hình Camera.
  2. Ở nhánh YOLO $\rightarrow$ UI: dùng `Lucas-Kanade Optical Flow` (`_propagate_detections_lk`) để dịch chuyển mượt khung bounding box giữa các nhịp suy luận YOLO.

### Câu 3. Làm sao chiếu điểm Radar $(x_m, y_m)$ lên đúng vị trí vật thể trên ảnh Camera?
- **Trả lời:** Dùng mô hình **Camera Pin-hole** trong `project_radar_to_camera_x`: đảo dấu $X$ (nếu ngược chiều lắp đặt), xoay bù góc lệch yaw (`yaw_offset_deg`), trừ độ lệch lắp đặt (`offset_x_m`, `offset_y_m`), sau đó chiếu theo tiêu cự ngang $f_x = \frac{W/2}{\tan(\text{HFOV}/2)}$ để ra tọa độ hoành độ pixel $p_x$.

### Câu 4. Vì sao nhóm chọn khoảng cách Mahalanobis + Hungarian để ghép cặp Radar–Camera thay vì ghép gần nhất (Greedy)?
- **Trả lời:** Sai số góc của radar LD2450 (~$3.5^\circ$) tạo ra sai số pixel **phi tuyến theo khoảng cách ngang và cự ly** ($f_x (1 + (x/y)^2) \tan 3.5^\circ$), còn hộp Camera có độ rộng khác nhau giữa xe tải và người đi bộ. Khoảng cách **Mahalanobis** chuẩn hóa sai lệch pixel theo phương sai tổng hợp của cả hai cảm biến. Thuật toán **Hungarian** tìm nghiệm ghép 1-1 tối ưu toàn cục trên toàn bộ ma trận chi phí, tránh hiện tượng mục tiêu đến trước "cướp nhầm" hộp của mục tiêu đứng sát bên cạnh như Greedy.

### Câu 5. Vì sao một xe lớn đi ngang qua lại có thể xuất hiện 2 chấm Radar, hệ thống xử lý thế nào?
- **Trả lời:** Do phản xạ đa đường (multipath) trên thân xe dài/kim loại. Trong `FusionEngine`, sau khi ghép cặp 1-1 chấm chính, hàm kiểm tra các chấm radar dư: nếu tọa độ chiếu $p_x$ nằm trong hộp xe và sát chấm đã ghép ($|\Delta x| \le 0.65\,\text{m}$, $|\Delta y| \le 0.90\,\text{m}$, $|\Delta v| \le 4.5\,\text{km/h}$) thì loại bỏ để không đếm trùng vật cản.

### Câu 6. Nếu vật đứng yên ở ngay sát cảm biến (ví dụ 0.8 m) thì hệ thống có báo ĐỎ và lưu nhật ký không? Tại sao?
- **Trả lời:** **Không báo ĐỎ và không lưu nhật ký va chạm.** Trong `AlertStateMachine`, điều kiện bắt buộc để lên mức ĐỎ (`Nguy cơ va chạm`) là mục tiêu phải có `closing_speed_mps > 0.3 m/s` (đang tiến lại gần). Vật đứng yên sát đầu xe chỉ dừng ở mức VÀNG (`Có vật trong vùng cảnh báo`) để tránh báo động giả khi xe đang đỗ hoặc dừng đèn đỏ cạnh vật cản cố định.

### Câu 7. Hysteresis trong máy trạng thái cảnh báo là gì? Vì sao nâng mức 0 ms còn hạ mức lại trễ?
- **Trả lời:** Hysteresis là cơ chế trễ chuyển trạng thái chống nhấp nháy ở vùng biên ngưỡng. Nâng mức từ An toàn/Cảnh báo lên **Nguy cơ va chạm** diễn ra tức thì (`0 ms`) để đảm bảo an toàn; ngược lại khi hạ mức cần điều kiện hạ mức duy trì liên tục $\ge$ `hysteresis_sec` (`1.0 s` / `0.5 s` thực tế) để cảnh báo và còi không bị chớp tắt liên tục nếu tín hiệu radar rớt 1–2 khung.

### Câu 8. Khi mục tiêu lao sát vào vùng mù trước đầu xe (`< 0.5 m`) rồi mất tín hiệu, hệ thống có bị chuyển ngay về An toàn không?
- **Trả lời:** Không. Nếu mục tiêu đã xác nhận ($\ge 3$ khung) đang tiến lại gần và biến mất khi cự ly cuối `< 1.2 m` (`near_hold_range_m`), `AlertStateMachine` kích hoạt giữ mức **Nguy cơ va chạm** trong `near_hold_sec` và gắn ghi chú `"mục tiêu vào vùng mù"`.

### Câu 9. Tại sao không chụp ảnh/lưu CSDL ngay trên luồng giao diện chính, và xử lý khi có 60 khung hình cảnh báo liên tục thế nào?
- **Trả lời:** Nếu gọi `cv2.imwrite` và `INSERT` SQL trên luồng GUI PyQt6 sẽ gây giật/rớt FPS video. Hệ thống đẩy việc nén ảnh và ghi DB sang luồng nền `AsyncLogWorker` qua hàng đợi `queue.Queue`. Chuỗi cảnh báo liên tục được `IncidentAggregator` gom thành **1 sự cố duy nhất** thay vì tạo 60 dòng trùng lặp; riêng chế độ quét thực tế với 1 vật thể duy nhất sẽ chụp đúng 1 ảnh khi vật dừng lại sau va chạm (hoặc khi đi qua hoàn toàn).

### Câu 10. Chế độ Mô phỏng và Quét thực tế giống và khác nhau thế nào?
- **Trả lời:** Phần **lõi đánh giá cảnh báo, gom sự cố, lưu ảnh và CSDL** dùng chung (`AlertStateMachine`, `IncidentAggregator`, `AsyncLogWorker`, `database`). Khác nhau ở **nguồn cảm biến đầu vào**: Thực tế đọc trực tiếp `COM5` + `CameraWorker` + `YOLOv8n` + `FusionEngine` (kèm ẩn khung xám `(Chờ radar)` và rút ngắn trễ hạ mức/cooldown xuống `0.5 s`); còn Mô phỏng dùng `SimulationPlayer` phát lại Video + CSV đồng bộ (nếu CSV hiệu chuẩn sẵn bbox + `radar_u` thì bỏ qua YOLO để giữ chuẩn đối chiếu).

### Câu 11. Nếu máy giảng viên chấm thi chưa bật XAMPP MySQL thì phần mềm có chạy được không?
- **Trả lời:** Chạy bình thường. Lớp `DBProxyConnection` ưu tiên kết nối MySQL qua cổng `3306`; nếu MySQL không mở, ứng dụng tự động chuyển ngay sang **SQLite cục bộ chế độ WAL** (`traffic_radar_system.db`) và hiển thị trạng thái trên thanh tiêu đề, không làm treo giao diện.

### Câu 12. Nhược điểm / giới hạn hiện tại của hệ thống là gì và hướng phát triển tiếp theo?
- **Trả lời thẳng thắn, khoa học:**
  1. Radar HLK-LD2450 là module dân dụng 24 GHz, tầm quét tối ưu `0.5 – 6.0 m`, góc $\pm 60^\circ$, tối đa 3 slot mục tiêu phần cứng và chỉ nhạy khi có chuyển động Doppler.
  2. Mô hình nhẹ `YOLOv8n` đôi khi nhận nhầm phông nền tĩnh (ví dụ quần áo treo dọc thành `Người`), đã được khắc phục phần hiển thị bằng cách ẩn khung `(Chờ radar)` khi Radar chưa xác nhận.
  3. **Hướng phát triển:** Chuyển lên radar ô tô **77 GHz** (tầm xa `50–150 m`), kết hợp hiệu chuẩn ma trận đồng nhất **Homography / PnP 3D** giữa Radar và Camera góc rộng, và tích hợp can thiệp phanh khẩn cấp qua chuẩn **CAN Bus** trên ô tô thực.
