# VITALX v2.2 — Bộ Tài liệu Báo cáo & Bảo vệ Đồ án (12/12/2026)

**Đề tài:** *VitalX v2.2 — Thiết bị đeo tay IoT & TinyML tối ưu thời gian nghỉ giữa các hiệp tập thể hình Hypertrophy (Pull-up & Push-up)*  
**Nền tảng phần cứng cố định:** ESP32-S3 SuperMini · MAX30102 (I2C) · TFT ST7789 240×240 (SPI) · Pin LiPo 500 mAh  
**Phần mềm đi kèm:** Firmware `VITALX_Firmware v2.2` · Companion Web App (`index.html`, iPhone Bluefy + Windows Chrome) · Pipeline TinyML (`ml/run_pipeline.py`)

---

## Phần 1 — Kiến trúc Hệ thống & Thuật toán (Pre/Post-Set + DSP + TinyML + BLE + UI)

### 1.1 Tổng quan Luồng dữ liệu & Phân luồng 2 nhân (ESP32-S3 Dual-Core FreeRTOS)

```
┌────────────────────────────────────────────────────────────────────────────┐
│                        CORE 1 (Arduino loop @ 50 Hz)                       │
│  MAX30102 FIFO (200Hz, avg=4 -> 50Hz)                                      │
│    ├─► EXER: particleSensor.shutDown() -> Đếm TUT mỗi 80ms (tiết kiệm pin) │
│    └─► REST / RECO: Dual-Wavelength DSP (vitalx_dsp.h)                     │
│          ├─► Bandpass (HPF 0.5Hz DC-scaled + 2nd-order LPF 4.0Hz)          │
│          ├─► 4-Gate Dual-Wavelength SQI (DC, AC Surge, Pearson r, R)       │
│          ├─► YIN CMNDF (2.8s @ 50Hz) + Parabolic Sub-sample Interpolation  │
│          └─► Malik-20% Consecutive-Pair RMSSD + Maxim SpO2 (PI/SQI-gated)  │
│    └─► State Machine + TinyML Checkpoints (vitalx_state.h)                 │
│          ├─► t=0s  Baseline (ExType, TUT, SetIdx, CVDrift)                 │
│          ├─► t=30s vitalx_model_t30.h (9 features, C99 float32)            │
│          └─► t=60s vitalx_model_t60.h (11 features, C99 float32)           │
│    └─► NimBLE v2.x Notify (2 Hz, 14 trường CSV < 160B) + Non-blocking USB  │
└──────────────────────────────────┬─────────────────────────────────────────┘
                                   │ FreeRTOS stateMutex + sharedBeatLatch
                                   ▼
┌────────────────────────────────────────────────────────────────────────────┐
│                     CORE 0 (taskTftCore0 @ ~12.5 FPS / 80ms)               │
│  • Cấp phát 1 GFXcanvas16 (240x240 = 115,200B) TRƯỚC setupBle()            │
│  • Fallback tự động: renderFallbackDirect() nếu board thiếu SRAM liên tục  │
│  • Mặt đồng hồ Dark OLED RGB565, FreeFonts, drawThickArc(), PWM GPIO 8     │
│  • NimBLE Dual-Client (iPhone Bluefy + Windows Chrome) -> 16-slot RingBuf  │
└────────────────────────────────────────────────────────────────────────────┘
```

### 1.2 Sơ đồ nối dây phần cứng & Quản lý nguồn Pin LiPo 500 mAh (Giữ nguyên 100%)
- **Vi điều khiển:** ESP32-S3 SuperMini (`BOOT` button: **GPIO 0**).
- **Cảm biến PPG MAX30102 (I2C):** `SDA` = **GPIO 6**, `SCL` = **GPIO 7** (`ledBrightness = 95`, `sampleAverage = 4`, `ledMode = 2` Red+IR, `sampleRate = 200 Hz` → `50 Hz`, `pulseWidth = 411 µs` 18-bit, `adcRange = 8192 nA` + tự động giảm dòng LED nếu `rawIr` hoặc `rawRed > 220,000`).
- **Màn hình TFT ST7789 240×240 (SPI 20 MHz, `rotation = 2`):** `SCL` = **13**, `MOSI/SDA` = **12**, `RST` = **11**, `DC` = **10**, `CS` = **9**, `BL` = **8** (LEDC PWM 5 kHz 8-bit).
- **Tối ưu cho Pin LiPo 500 mAh:**
  1. Khởi động mềm đèn nền (`rampBacklightSmooth()` từ `0 → 190` duty) trước khi kích radio BLE để tránh sụt áp (brownout).
  2. Giảm độ sáng theo pha: `REST/RECO = 190` (~75%), `EXER = 115` (~45%), tháo tay `NONE = 38` (~15%).
  3. **Sensor Standby thật ở pha `EXER`:** Gọi `particleSensor.shutDown()` để tắt hoàn toàn 2 LED MAX30102 trong suốt thời gian thực hiện hiệp tập; dùng `STANDBY_TICK_MS = 80 ms` tiếp tục đếm `TUT` và cập nhật UI/BLE.
  4. Công suất phát BLE đặt `+3 dBm` (`NimBLEDevice::setPower(3)`).
  5. Serial USB non-blocking (`if (!Serial)` / `Serial.availableForWrite()`): **tuyệt đối không có `while (!Serial)`**, chạy pin rời không bị treo Core 1.

### 1.3 Chiến lược Pre/Post-Set & Chuỗi DSP Chống nhiễu ([vitalx_dsp.h](file:///C:/Users/vncth/.gemini/antigravity/scratch/vitalx/firmware/vitalx_v2_2/vitalx_dsp.h))
1. **Khắc phục lỗi đung đưa tay làm nhịp tim vọt > 100 BPM (Dual-Wavelength SQI 1.28s / 64 mẫu):**
   - *Nguyên lý vật lý:* Khi vung tay, ánh sáng Red và IR bị điều biến **đồng pha** nên độ tương quan Pearson $\rho$ vẫn cao, nhưng tỷ số biên độ chuẩn hóa $R = \frac{AC_{\text{Red}}/DC_{\text{Red}}}{AC_{\text{IR}}/DC_{\text{IR}}}$ dạt về **$R \approx 1.0$** (gây kẹt SpO2 ~85%).
   - **4 cổng chặn đồng thời:**
     1. *Ổn định DC:* `dcRangePct` vượt $\max(2.5\%, 1.25 \cdot \min(\text{PI}, 5\%))$.
     2. *Chặn xung AC đột biến (`acSurge`):* `irAcRms` vượt $\max(3 \cdot \text{acRmsBaseline}, 1.5\% \cdot \text{irDc})$ (chuẩn hóa theo `irDc_`, không dùng ngưỡng cứng).
     3. *Tương quan Red–IR:* Yêu cầu $\rho \ge 0.75$ khi có năng lượng AC.
     4. *Cổng tỷ số động mạch $R$:* Chỉ chấp nhận $R \in [0.35, 0.85]$ (loại thẳng vùng common-mode $R \approx 1.0$).
   - Khi bất kỳ cổng nào vi phạm → bật `motionHoldUntilMs_` giữ **`MOTION_HOLD_MS = 1100 ms`**, đóng băng cập nhật BPM/IBI và reset `lastBeatExactMs_ = -1.0f` để không sinh IBI giả bắc cầu qua đoạn nhiễu.
2. **Khắc phục lỗi khóa nửa nhịp (140→70 BPM) & Quá độ `EXER → RECO`:**
   - Bộ lọc Bandpass gồm HPF bậc 1 ($\alpha = 0.94$, kẹp biên động $\pm \max(4000, 0.12 \cdot DC)$) + LPF Butterworth bậc 2 ($f_c = 4.0\text{ Hz}$ tại $f_s = 50\text{ Hz}$).
   - **YIN CMNDF** trên cửa sổ `YIN_BUF_LEN = 140` mẫu (2.8s @ 50 Hz) quét dải $\tau \in [15, 75]$ (40–200 BPM), tìm cực tiểu đầu tiên dưới $\sigma = 0.22$ và **nội suy parabol** để đạt độ phân giải dưới 1 mẫu (sub-sample).
   - Nếu IBI miền thời gian $< 0.62 \times \text{YIN\_BPM}$, hệ thống phát hiện ngay khóa nửa nhịp và ép bám theo YIN.
   - Khi chuyển `EXER → RECO`: gọi `wakeUp()` + `clearFIFO()` + xả ring buffer SparkFun → bỏ **1.0s (50 mẫu)** quá độ → nạp sẵn nền DC vào trạng thái bộ lọc IIR (pre-seeding) → xóa sạch `fusedBpmFloat_`/`rmssdFloat_` cũ → mở khóa slew-rate trong **6.5s** để bắt kịp đỉnh 130–170 BPM ngay lập tức.
3. **Khắc phục lỗi SpO2 kẹt 85% & RMSSD vọt 170–199 ms:**
   - **SpO2:** Chỉ cập nhật bằng công thức bậc 2 Maxim ($-45.06 R^2 + 30.354 R + 94.845$) khi `SQI >= 65`, `PI >= 0.25%`, $\rho \ge 0.78$, $R \in [0.35, 1.15]$; không hợp lệ thì giữ `--`.
   - **RMSSD:** Lọc **Malik-20%** ($|\text{IBI}_i - \text{IBI}_{i-1}| \le 0.20 \cdot \text{IBI}_{i-1}$) kết hợp kiểm tra `seqId == prevSeqId + 1` (chỉ tính cặp nhịp liên tiếp) và `SQI >= 60` trên cả 2 nhịp.
4. **Khắc phục lỗi kẹt 120s & nhảy ngược `RestSec` ([vitalx_state.h](file:///C:/Users/vncth/.gemini/antigravity/scratch/vitalx/firmware/vitalx_v2_2/vitalx_state.h)):**
   - Nới cửa sổ bắt đỉnh `CleanPeak` thành **2..18s**.
   - Thu mẫu nhịp tim ở tốc độ **4 Hz (250 ms/mẫu, tối đa 16 mẫu)** tại hai cửa sổ **27..30s (`HRR30`)** và **57..60s (`HRR60`)** để lấy trung vị sạch.
   - **Đếm ngược đơn điệu theo 3 mốc chốt (Checkpoint-Latched):**
     - `t = 0s`: Khởi tạo theo bài tập, `TUT`, `SetIndex`, `CVDrift`.
     - `t = 30s`: Chốt 1 lần qua `vitalx_predict_t30(x30)` (hoặc fallback sinh lý nếu `SQI < 50`).
     - `t = 60s`: Chốt 1 lần cuối qua `vitalx_predict_t60(x60)` (hoặc fallback sinh lý).
     - Giữa các mốc và sau `t = 60s`: chỉ đếm giảm `-1s/s`, **chuyển động tay không thể đẩy `RestSec` tăng ngược**.

### 1.4 Kiến trúc TinyML 2 giai đoạn & Gán nhãn không vòng lặp (Non-Circular)
- **Vì sao dùng 2 model tách biệt (`T30` & `T60`)?** Ở giây thứ 30, `hrr60` chưa tồn tại; nếu dùng chung 1 model và truyền `hrr60 = 0`, cây quyết định sẽ hiểu nhầm là hồi phục bằng 0 và đẩy `RestSec` lên trần.
- **Đặc trưng đầu vào:**
  - `vitalx_model_t30.h` (**9 đặc trưng**): `ex_type`, `tut_sec`, `set_idx`, `clean_peak_hr`, `hr_reserve_pct`, `hrr30`, `hr_above_rest_30`, `rmssd_at_30s`, `cv_drift`.
  - `vitalx_model_t60.h` (**11 đặc trưng**): 9 đặc trưng trên + `hrr60`, `hr_above_rest_60`. *(Cố ý loại bỏ `SpO2` cổ tay để tránh nhiễu.)*
- **Cài đặt nhúng thuần C99 (`export_c99.py`):** Xuất cây quyết định thành mảng phẳng `const` nằm hoàn toàn trong **Flash** (0 byte cấp phát động heap), tất cả ngưỡng tách được lượng tử hóa sang **IEEE-754 `float32`** ngay lúc train (`models_pure.py`) để khớp bit-exact với FPU ESP32-S3; tích hợp sẵn lớp bảo vệ `NaN/Inf -> -1.0f` (kích hoạt fallback vật lý) và kẹp biên `[45.0f, 180.0f]`.
- **Công thức gán nhãn thực nghiệm không vòng lặp (`ml/preprocess.py: compute_empirical_optimal_rest`):**
  Nhãn $y^*$ **không bao giờ đọc `ml_rest_pred` hay công thức dự đoán cũ**, mà tổng hợp từ 2 đại lượng thực nghiệm:
  1. $t_{\text{phys}}$: Thời điểm thực tế trong pha nghỉ đạt đồng thời `SQI >= 65`, `HR <= hrRest + 16 BPM`, và tỷ lệ hồi phục mạch $\ge 70\%$ sau giây 25.
  2. Hiệu suất hiệp kế tiếp (`rep_retention_pct = reps_next / reps_set1 * 100%`, `rpe_1_10`, `next_set_ready`) so với thời gian nghỉ thực tế đã lấy `rest_given_sec`:
     - Nếu `rep_retention < 88%` (hoặc `ready = 0` và `RPE >= 9`): thiếu nghỉ → cộng phần bù thiếu hụt $(90 - \text{retention}) \times 2.4\text{s}$ (+10s nếu `RPE >= 9`).
     - Nếu `rep_retention >= 95%`, `RPE <= 7`, `ready = 1`: hồi phục dư/đủ → kéo mục tiêu về $\min(t_{\text{phys}}, \text{rest\_given})$.
     - Vùng cận tối ưu: điều chỉnh nhẹ theo độ lệch quanh mốc 92% retention, kẹp `[45, 180]` giây.

### 1.5 Giao thức BLE GATT & Companion Web App
- **BLE GATT (`VITALX_Watch`, Service `4fafc201-1fb5-459e-8fcc-c5c9c331914b`):**
  - Quảng bá chính 21B (Flags `0x06` + 128-bit UUID) + Scan Response 14B (`"VITALX_Watch"`), MTU `185`, tham số kết nối chuẩn Apple `(12, 24, 0, 400)` (`15–30 ms`, timeout `4.0 s`), tự quảng bá lại khi số client `< 2` (kết nối song song **iPhone Bluefy + Windows Chrome**).
  - Telemetry Notify `beb5483e-36e1-4688-b7f5-ea07361b26a8` (2 Hz, 14 trường CSV, tối đa 66–70B < 160B): `BPM,HRV,SpO2,PI,State,RestSec,ExType,TUT,CleanPeak,HRR30,HRR60,CVDrift,SQI,MLRest`.
  - Control Write/WriteNR `1c95d5e3-d8f7-413a-bf3d-7a2e5d7be87e`: lệnh 1 ký tự `U, P, E, R, S, T` đi qua hàng đợi vòng 16 phần tử có `portMUX_TYPE` và debounce 350 ms.

---

## Phần 2 — Đánh giá Định lượng, Ablation & Kết quả Kiểm thử

> [!IMPORTANT]
> **Tính minh bạch dữ liệu (tính đến 05/12/2026):** Các bảng số liệu ML dưới đây được trích nguyên trạng từ [ml/artifacts/evaluation_report.json](file:///C:/Users/vncth/.gemini/antigravity/scratch/vitalx/ml/artifacts/evaluation_report.json) chạy trên bộ dữ liệu mô phỏng sinh lý **`bootstrap_synthetic_v1`** ($n = 192$ hiệp, $16$ ngày tập giả lập, đánh giá bằng **Leave-Days-Out GroupKFold CV**, backend `pure-python-cart`). Sau khi bạn thu thập đủ dữ liệu thật ngày 05–10/12 và chạy `python ml/run_pipeline.py --real-dir ml/data/real`, chỉ cần điền kết quả mới vào **Bảng 2.4**.

### 2.1 So sánh các dòng mô hình (Leave-Days-Out GroupKFold CV — `bootstrap_synthetic_v1`)

#### Checkpoint `T30` (Dự đoán sớm ở giây thứ 30 — 9 đặc trưng)
| Mô hình | MAE (giây) | RMSE (giây) | $R^2$ | Max Error (giây) | Ghi chú |
|---|---:|---:|---:|---:|---|
| `Baseline_ExpDecay` (Công thức vật lý) | 10.806 | 16.709 | 0.6778 | 60.504 | Dễ lệch lớn khi mệt tích lũy |
| `Ridge` (Hồi quy tuyến tính) | 12.600 | 15.660 | 0.7170 | 53.676 | Không bắt được tương tác phi tuyến |
| `RandomForest` (24 cây, depth=6) | 6.510 | 10.015 | 0.8842 | 37.458 | Giảm 39.8% MAE so với Baseline |
| **`ExtraTrees` (28 cây, depth=6) ★** | **6.426** | **9.758** | **0.8901** | **38.482** | **Được chọn (MAE thấp nhất, giảm 40.5%)** |
| `GradientBoosting` (40 cây, depth=3) | 6.676 | 9.581 | 0.8941 | 35.849 | RMSE tốt, MAE cao hơn ExtraTrees nhẹ |

#### Checkpoint `T60` (Chốt lần cuối ở giây thứ 60 — 11 đặc trưng)
| Mô hình | MAE (giây) | RMSE (giây) | $R^2$ | Max Error (giây) | Ghi chú |
|---|---:|---:|---:|---:|---|
| `Baseline_ExpDecay` (Công thức vật lý) | 6.230 | 9.864 | 0.8877 | 41.060 | Có thêm HR tại 60s nên khá hơn T30 |
| `Ridge` (Hồi quy tuyến tính) | 12.210 | 15.085 | 0.7374 | 48.085 | Sai số cao nhất |
| `RandomForest` (24 cây, depth=6) | 5.687 | 8.562 | 0.9154 | 33.041 | Tốt, sát ExtraTrees |
| **`ExtraTrees` (28 cây, depth=6) ★** | **5.611** | **8.589** | **0.9149** | **34.327** | **Được chọn (MAE thấp nhất, giảm 9.9%)** |
| `GradientBoosting` (40 cây, depth=3) | 5.965 | 8.670 | 0.9133 | 35.418 | Ổn định, max_err thấp |

### 2.2 Nghiên cứu Ablation (Đóng góp của từng nhóm đặc trưng trên `ExtraTrees`)

| Cấu hình đặc trưng | T30 MAE (s) | T30 $R^2$ | T60 MAE (s) | T60 $R^2$ | Nhận xét |
|---|---:|---:|---:|---:|---|
| **Full Features** | **6.426** | **0.8901** | **5.611** | **0.9149** | Chuẩn đầy đủ (9 feat T30 / 11 feat T60) |
| Bỏ HRV (`rmssd_at_30s`) | 6.432 | 0.8902 | 5.605 | 0.9174 | Đóng góp nhỏ ở bootstrap; hữu ích với stress thực tế |
| Bỏ Độ trôi tim (`cv_drift`, `set_idx`) | 6.758 | 0.8872 | 5.793 | 0.9135 | **Tăng MAE rõ nhất (+0.332s ở T30, +0.182s ở T60)** — chứng minh theo dõi mệt mỏi tích lũy đa hiệp có ý nghĩa |
| Bỏ Bài tập/TUT (`ex_type`, `tut_sec`) | 6.232 | 0.8953 | 5.562 | 0.9187 | Trên bootstrap, nhịp tim & HRR phản ánh phần lớn tải cơ học |
| Chỉ dùng Nhịp tim (`HR-Only`) | 6.639 | 0.8874 | 5.625 | 0.9198 | Kém hơn Full Features về MAE ở cả 2 mốc |

### 2.3 Tài nguyên Nhúng & Kiểm chứng Đối khớp C99 ↔ Python (`ml/verify_parity.py`)

| Mô hình Header | Số đặc trưng | Số cây | Tổng Node | Flash (Bytes) | Parity `max_abs_diff` | An toàn NaN / Inf / `[45, 180]` |
|---|---:|---:|---:|---:|---:|---|
| `vitalx_model_t30.h` | 9 | 28 | 1,700 | **15,356 B** (~15.0 KB) | **0.000037 s** (`3.7e-5s`) | **PASS** (192/192 mẫu + biên) |
| `vitalx_model_t60.h` | 11 | 28 | 1,724 | **15,572 B** (~15.2 KB) | **0.000054 s** (`5.4e-5s`) | **PASS** (192/192 mẫu + biên) |
| **Tổng cộng trên ESP32-S3** | — | **56** | **3,424** | **30,928 B (~30.2 KB)** | **`< 0.0001 s`** | **0 B heap động** |

### 2.4 Bảng trống điền số liệu thật (Cập nhật ngày 10–11/12 sau khi chạy `--real-dir ml/data/real`)
| Chỉ số | `Baseline_ExpDecay` | `ExtraTrees` / Winning ML | Độ cải thiện |
|---|---:|---:|---|
| Số hiệp thật (`n_records`) / Số ngày (`n_days`) | — | — | — |
| T30 MAE (s) / $R^2$ | — | — | — |
| T60 MAE (s) / $R^2$ | — | — | — |
| Flash (B) & Parity `max_abs_diff` (s) | — | — | — |

### 2.5 Tổng hợp Kết quả Kiểm thử Tự động (Chạy trực tiếp trên codebase)
| Bộ kiểm thử | Phạm vi kiểm chứng | Kết quả |
|---|---|---|
| `python tests/test_firmware_audit.py` | 20 kiểm tra tĩnh trên 6 file firmware + `webapp/index.html` (chân GPIO, UUID, NimBLE v2.x, macro `<binary.h>`, float literal C99, SPI 20 MHz, standby/stall, kích thước gói BLE `66B < 160B`) | **20/20 PASS** |
| `python tests/test_dsp_simulation.py` | 14 kịch bản đối kháng (REST sạch, vung tay không nhảy >100 BPM, chống khóa nửa nhịp 144 BPM, quá độ `EXER→RECO` khóa 155–157 BPM, chặn SpO2 ở PI=0.08%, Malik-20% RMSSD, đếm ngược đơn điệu TinyML, 18s CleanPeak, DC cao 220k) | **14/14 PASS** |
| `python tests/test_ml_pipeline.py` | Pipeline end-to-end, tách stream/set CSV, lọc `replay_demo`, bất biến non-circularity với `ml_rest_pred`, kiểm tra sửa giả mạo header C99 | **5/5 PASS** |
| `python tests/test_ml_float32_parity.py` | Kiểm thử hồi quy `RandomForest` & `GradientBoosting` trên ranh giới float32 (`52.0 / 52.1 / 52.2`) | **3/3 PASS** |
| `node tests/test_webapp_logic.mjs` & `test_webapp_regressions.mjs` | Parser 12/13/14 cột, schema CSV, Replay 546 khung hình, 52 DOM IDs, cách ly BLE/Replay & bảo vệ Set 1 baseline | **PASS** (100% + 9/9 hồi quy) |
| `python tests/e2e/run_e2e.py --skip-browser` | E2E Opaque-Box Tiers 1–4 (bỏ qua 1 test biên dịch C++ do thiếu `g++` trên máy & 9 test headless browser trong sandbox) | **110/120 PASS, 0 FAIL** (10 skipped) |

---

## Phần 3 — Kịch bản Demo Trực tiếp (5–7 Phút) & Phương án Dự phòng 3 Tầng

### 3.1 Checklist chuẩn bị trước giờ G (15 phút trước khi lên bảo vệ)
1. **Đồng hồ:** Sạc đầy pin LiPo 500 mAh; kiểm tra băng keo đen/mút EVA quanh ô MAX30102 kín sáng; đeo ở **mặt trong cẳng tay** (cách nếp cổ tay 2–3 cm); kiểm tra trên màn hình `WAIT` thấy `PI >= 0.30%` và `SQI >= 70`.
2. **Laptop Windows (Chrome):** Chạy sẵn `python webapp/serve_local.py`, mở `http://localhost:8080`, giữ sẵn cáp **USB-C truyền dữ liệu** bên cạnh (không cắm trừ khi dùng Tầng 2).
3. **iPhone (Bluefy):** Mở URL HTTPS đã deploy của `webapp/`, bấm **Unlock Audio Chimes** trước khi bắt đầu trình bày.
4. **Quy tắc kết nối:** Kết nối **Bluetooth** với `VITALX_Watch` từ Windows Chrome trước (hiện `B1/2`), sau đó bấm **Connect BLE** trên iPhone Bluefy (hiện **`B2/2`** trên góc trên mặt đồng hồ ST7789).

### 3.2 Kịch bản trình diễn từng bước (5 phút)
| Thời gian | Thao tác thực hiện | Điều cần chỉ cho Hội đồng thấy |
|---|---|---|
| **0:00 – 0:45** | **Khởi động & Hiệu chỉnh tiếp xúc:** Đặt/nhấc đồng hồ, cho thấy màn hình `WAIT` → `REST`. | Thanh `IR / PI / R`, biểu đồ nhịp tim tĩnh mượt (~70 BPM), `B2/2` chứng minh đồng hồ kết nối cùng lúc **cả iPhone lẫn Laptop**. |
| **0:45 – 1:30** | **Chứng minh Chống nhiễu Vung tay:** Đung đưa cánh tay mạnh 5 giây như khi đi lại. | Đèn **SQI** trên Dashboard & đồng hồ chuyển đỏ (**Motion Detected**), **BPM giữ nguyên/đóng băng** không vọt lên > 100 BPM như phiên bản cũ; giải thích ngắn về cổng tỷ số $R \approx 1.0$. |
| **1:30 – 3:00** | **Chu trình Pre/Post-Set thật (Push-up / Pull-up):** Trên iPhone bấm `PUSH-UP (P)` → `START SET (E)` → thực hiện 10–15 cái Push-up (~25–30s) → bấm `FINISH → REST (R)`. | Ở pha `EXER`: cảm biến tắt LED tiết kiệm pin, màn hình/App chỉ đếm **TUT**. Vừa bấm `R`: LED bật lại, sau 1s quá độ khóa đỉnh **`CleanPeak`** (120–145 BPM), vòng cung **`drawThickArc()`** bắt đầu đếm ngược đơn điệu. |
| **3:00 – 4:15** | **Chốt TinyML & Gắn nhãn:** Giữ yên tay qua mốc `t=30s` (có thể mô tả qua Demo Replay 5x nếu quỹ thời gian ngắn ở mốc 60s), bấm **Save Set 1 Baseline** / **Log Set Outcome**. | Nhãn chuyển từ `BASE` → **`ML-T30`** → **`ML-T60`**, số giây nghỉ không nhảy ngược khi tay cựa nhẹ, phát chuông báo trên iPhone, và xuất được file `vitalx_sets_*.csv` chuẩn 24 cột. |
| **4:15 – 5:00** | **Tổng kết kiến trúc & Bảng đánh giá:** Mở slide bảng CV + Ablation + kích thước 30.2 KB Flash. | Nhấn mạnh khả năng chạy 100% offline trên ESP32-S3, quy trình tái huấn luyện 1 lệnh sau mỗi tuần tập. |

### 3.3 Bảng xử lý sự cố tức thời (3 Tầng Dự phòng — Không bao giờ "chết demo")
1. **Tầng 1 — Dual BLE (Mặc định):** Nếu nhiễu sóng Bluetooth phòng hội đồng khiến 1 máy rớt, tắt bớt kết nối trên iPhone để ưu tiên máy chiếu Chrome (hoặc bấm Connect lại — `VITALX_Watch` tự quảng bá lại ngay trong `onDisconnect`).
2. **Tầng 2 — USB-C Web Serial (Mất BLE toàn phần):** Cắm cáp USB-C từ đồng hồ vào Laptop → bấm **USB Serial** trên Chrome (115200 baud, tự bật `DTR=1, RTS=0` không làm reset chip). Toàn bộ đồ thị, 14 trường dữ liệu và gửi lệnh `U/P/E/R/S/T` hoạt động y hệt BLE.
3. **Tầng 3 — Built-in Replay / Load CSV (Lỗi phần cứng/pin bất khả kháng):** Bấm **Demo Replay** (546 khung hình tích hợp) hoặc **Load CSV** nạp file buổi tập thật đã ghi sẵn trong những ngày 05–10/12 để trình diễn trọn vẹn thuật toán, TFT mirror và gắn nhãn TinyML ở tốc độ 1x–10x.

---

## Phần 4 — Bộ Câu hỏi & Trả lời Phản biện Hội đồng (Technical Q&A)

**Câu 1: MAX30102 chỉ có LED Đỏ & Hồng ngoại (không có LED Xanh lá như Apple Watch) và mạch không có cảm biến gia tốc IMU, làm sao khẳng định hệ thống lọc được nhiễu chuyển động mà không "đoán mò"?**
> **Trả lời:** Chúng tôi giải quyết ở cả 3 tầng:
> 1. *Cơ khí & Quang học:* Bịt kín viền nhựa trắng bằng vật liệu đen cản quang để triệt *optical shunting* và đặt cảm biến ở mặt trong cẳng tay (giàu mao mạch động mạch quay hơn mặt lưng cổ tay) nhằm tăng `PI%` gốc lên $\ge 0.30\%$.
> 2. *Kiến trúc Pre/Post-Set:* Không cố đo nhịp tim trong lúc đang gồng cơ tập (`EXER` tắt LED hoàn toàn) — chỉ đo ở trạng thái đứng/ngồi nghỉ có kiểm soát (`REST` và `RECO`).
> 3. *DSP 2 bước sóng:* Lợi dụng chính vật lý quang học của cả hai kênh Red và IR. Khi tay vung, cả hai kênh biến thiên đồng pha khiến tỷ số $R \to 1.0$. Bộ lọc 4 cổng SQI phát hiện đồng thời trượt DC, xung AC đột biến, độ tương quan $\rho$ và ép $R \in [0.35, 0.85]$, kết hợp giữ trạng thái đóng băng 1.1s (`MOTION_HOLD_MS`) và ước lượng tần số cơ bản bằng **YIN CMNDF + nội suy parabol** thay vì chỉ bắt đỉnh đơn thuần.

**Câu 2: Màn hình ST7789 240×240 dùng `GFXcanvas16` tốn 115.2 KB SRAM liên tục — nếu ESP32-S3 SuperMini không có PSRAM hoặc NimBLE chiếm nhiều RAM thì có bị treo / `nullptr` lúc khởi động không?**
> **Trả lời:** Rất đúng và chúng tôi đã xử lý triệt để bằng 2 lớp bảo vệ: (1) Cấp phát duy nhất 1 `GFXcanvas16(240, 240)` ở **bước sớm nhất trong `setup()` trước khi gọi `setupBle()`** để lấy vùng heap liên tục sạch trước khi NimBLE phân mảnh bộ nhớ; (2) Kiểm tra cả con trỏ đối tượng lẫn `watchCanvas->getBuffer() != nullptr`, nếu cấp phát thất bại sẽ tự động chuyển sang **`renderFallbackDirect()`** (vẽ trực tiếp theo cơ chế dirty-region không cần buffer 115 KB), đồng thời in rõ `#VITALX_BOOT_HEAP:<bytes> CANVAS:<OK|FALLBACK>` qua Serial để kiểm chứng khi boot.

**Câu 3: Dữ liệu chỉ thu trên 1 người tập (chính tác giả), liệu mô hình TinyML có bị overfit và thiếu tính khoa học không?**
> **Trả lời:** Với thiết bị đeo cá nhân hóa sinh lý nhịp tim (mỗi người có `HR_rest`, `HR_max` và động học hồi phục HRR khác nhau), mô hình cá nhân hóa cho **single-subject** thực tế lại phù hợp hơn mô hình đại trà nếu tránh được *data leakage* giữa các hiệp cùng ngày. Để đảm bảo tính nghiêm ngặt:
> - Chúng tôi dùng **Leave-Days-Out GroupKFold CV** nhóm theo `session_day` (các hiệp cùng một buổi tập không bao giờ xuất hiện đồng thời ở tập train và tập test).
> - Người tập chủ động thay đổi thời gian nghỉ (ngắn/vừa/dài) qua nhiều ngày (05–10/12) để tạo phương sai thực tế cho biến đầu ra.
> - Đồng thời chúng tôi minh bạch nêu rõ giới hạn *single-subject* trong kết luận và tách biệt hoàn toàn dữ liệu `bootstrap_synthetic_v1` với `real_user_session`.

**Câu 4: Làm sao chứng minh TinyML không phải đang "học vẹt" lại chính công thức Exponential Decay cũ (Circular Labeling)?**
> **Trả lời:** Nhãn mục tiêu $y^*$ trong [ml/preprocess.py](file:///C:/Users/vncth/.gemini/antigravity/scratch/vitalx/ml/preprocess.py) (`compute_empirical_optimal_rest`) hoàn toàn **độc lập** với cả `ml_rest_pred` lẫn công thức Exponential Decay của firmware. Nhãn được tính thuần túy từ: (a) thời điểm nhịp tim thực tế đo được đạt ngưỡng hồi phục $t_{\text{phys}}$, và (b) **kết quả thực thi ở hiệp kế tiếp** (% giữ nguyên số rep `rep_retention_pct`, `RPE`, mức độ sẵn sàng `next_set_ready`) đối chiếu với `rest_given_sec`. Điều này đã được kiểm chứng tự động bằng test đơn vị `test_d_non_circularity_invariant_to_ml_rest_pred` (thay đổi `ml_rest_pred` bằng `NaN`, `-1`, `999` thì nhãn $y^*$ vẫn bất biến tuyệt đối).

**Câu 5: Tại sao chọn cây quyết định xuất C99 (`ExtraTrees`/`RandomForest`/`GBR`) thay vì TensorFlow Lite Micro (TFLM)?**
> **Trả lời:** Với dữ liệu dạng bảng 9–11 đặc trưng sinh lý và cỡ mẫu thực tế vài chục đến vài trăm hiệp tập, thuật toán **Tree Ensembles** hội tụ tốt hơn mạng neural trên tập dữ liệu nhỏ, chống nhiễu tốt, dễ giải thích đóng góp đặc trưng (Ablation) và không cần chuẩn hóa đầu vào phức tạp. Khi xuất ra mảng phẳng C99 (`const int8_t` / `float` / `int16_t`), hai model `T30` + `T60` chỉ tốn **30.9 KB Flash, 0 byte heap động**, chạy mất vài chục micro-giây và không kéo theo hàng trăm KB runtime của TFLM. Quan trọng hơn, quá trình train đã lượng tử hóa ngưỡng tách về đúng **IEEE-754 `float32`** nên đầu ra trên ESP32-S3 khớp Python sai số `< 0.0001s`.

**Câu 6: Tại sao dùng Web App (Bluefy trên iOS + Chrome trên Windows) thay vì viết app native (Swift/Flutter)?**
> **Trả lời:** Trong điều kiện phát triển trên máy Windows kết hợp iPhone (iOS không cài app native lâu dài nếu không có Mac/chứng chỉ Apple Developer trả phí), kiến trúc **Dual-Mode Web App** mang lại 3 lợi thế thực dụng: (1) Một codebase duy nhất dùng được cả cho điện thoại lúc đi tập (nút bấm ngón cái, Web Audio chuông hết giờ) lẫn màn hình **Live Command Center** trên Laptop Windows chiếu trực tiếp trước hội đồng; (2) Có sẵn cổng dự phòng **Web Serial USB-C** (`DTR=1, RTS=0`) ngay trên cùng giao diện khi môi trường hội đồng nhiễu sóng BLE; (3) Xuất CSV chuẩn 24 cột tương thích 100% với pipeline Python mà không cần backend server.
