# VitalX v2.2 — Dual-Wavelength PPG, TinyML Recovery Watch & Companion Command Center

End-to-end upgraded smartwatch firmware, single-page HTTPS Companion Web App (iPhone Bluefy + Windows Chrome), non-circular TinyML recovery-prediction pipeline, and Dec 12 defense package for **ESP32-S3 SuperMini + MAX30102 + ST7789 (240×240)** powered by a **500 mAh LiPo battery**.

---

## 1. Project Structure

```
vitalx/
├── firmware/vitalx_v2_2/
│   ├── vitalx_v2_2.ino            # ESP32-S3 sketch (NimBLE v2.x 2-client, Core0 TFT, Core1 50Hz DSP, MAX30102 standby)
│   ├── vitalx_dsp.h               # Dual-wavelength SQI, YIN CMNDF + parabolic interp, Malik-20% RMSSD, SpO2
│   ├── vitalx_state.h             # Workout State Machine, T0/T30/T60 monotonic checkpoints, 18s CleanPeak, TinyML
│   ├── vitalx_ui.h                # Flicker-free GFXcanvas16 + renderFallbackDirect() 240x240 watchface + drawThickArc()
│   ├── vitalx_model_t30.h         # Auto-generated float32-quantized C99 TinyML forest (t=30s checkpoint, 9 features)
│   └── vitalx_model_t60.h         # Auto-generated float32-quantized C99 TinyML forest (t=60s checkpoint, 11 features)
├── webapp/
│   ├── index.html                 # Responsive Mobile (Bluefy iOS) + Desktop Command Center (Chrome Windows)
│   ├── styles.css                 # Dark OLED sport telemetry UI
│   ├── app.js                     # Web Bluetooth, Web Serial (DTR/RTS), Web Audio, Replay, 240x240 TFT mirror
│   ├── telemetry_core.js          # Shared ES module parser, 2-step set tagger, CSV builder, demo replay generator
│   └── serve_local.py             # Local HTTP/HTTPS server (--host, --port 8080, --cert, --key)
├── ml/
│   ├── run_pipeline.py            # 1-command training, Leave-Days-Out GroupKFold CV, ablation, C99 export & parity check
│   ├── generate_bootstrap_data.py # Synthetic physiological bootstrap dataset generator
│   ├── preprocess.py              # Non-circular empirical ground-truth labeling & feature engineering
│   ├── models_pure.py             # IEEE-754 float32-quantized CART/RF/ExtraTrees/GBR (or sklearn if installed)
│   ├── train_and_eval.py          # Leave-Days-Out GroupKFold CV & feature ablation
│   ├── export_c99.py              # Dependency-free flash-only C99 flat-array forest exporter
│   ├── verify_parity.py           # CLI float32 C99-vs-Python parity & NaN/Inf/bounds safety verifier
│   ├── requirements.txt
│   ├── data/bootstrap_sets.csv    # 192 synthetic bootstrap sets across 16 simulated days
│   ├── data/real/                 # Drop your recorded real vitalx_sets_*.csv files here (Dec 5–10)
│   └── artifacts/evaluation_report.json
├── tests/
│   ├── test_firmware_audit.py     # 20 static contract, NimBLE v2.x, macro, LiPo & payload checks
│   ├── test_dsp_simulation.py     # 14 adversarial DSP & State Machine verification scenarios
│   ├── test_webapp_logic.mjs      # WebApp parser, CSV schema, replay (546 frames) & DOM binding tests
│   ├── test_webapp_regressions.mjs# 9 edge-case regression tests for replay/BLE/set-tagging isolation
│   ├── test_ml_pipeline.py        # 5 end-to-end ML pipeline, schema smuggling & non-circularity tests
│   ├── test_ml_float32_parity.py  # 3 RandomForest/GBR float32 boundary C99-vs-Python parity tests
│   └── e2e/run_e2e.py             # Unified Opaque-Box E2E runner (Tiers 1–4, 120 checks incl. CDP browser tests)
├── docs/
│   └── DEFENSE_PACKAGE.md         # Full 2026-12-12 defense package (Architecture, Metrics, Demo Script, Q&A)
└── README.md
```

---

## 2. Fixed Hardware, Optical Calibration & Arduino IDE Setup

### Soldered Hardware Pins (Preserved Exactly)
| Peripheral | Signal | ESP32-S3 SuperMini GPIO |
|---|---|---|
| **MAX30102** (I2C) | SDA / SCL | **GPIO 6** / **GPIO 7** |
| **ST7789 240×240** (SPI 20 MHz, `rotation=2`) | SCL / MOSI(SDA) / RST / DC / CS / BL(PWM) | **13 / 12 / 11 / 10 / 9 / 8** |
| **BOOT Button** | Manual state cycle (`REST→EXER→RECO→REST`) | **GPIO 0** (`INPUT_PULLUP`) |
| **Power** | 500 mAh LiPo battery | Soft-ramp BL PWM (`GPIO 8`) + `+3 dBm` BLE TX + `EXER` `shutDown()` |

### Zero-Soldering Optical Calibration Checklist (Critical for Inner-Forearm PI%)
1. **Block white-PLA optical shunting:** Line the inner cutout rim around MAX30102 with **matte-black electrical tape or 1.5–2 mm black EVA foam gasket** so LED light cannot bounce inside the white 3D-printed case directly to the photodiode.
2. **Stabilize skin contact:** Place 1–2 mm compressible foam behind the PCB and wear snug (not tourniquet-tight) on the **inner forearm, 2–3 cm proximal to the wrist crease**.
3. **Verify live on TFT standby bar (`WAIT` screen):** Adjust strap until **`PI >= 0.30%`**, **`R` in `[0.35, 0.85]`**, and **`SQI >= 70`** (`DEFAULT_LED_BRIGHTNESS = 95`, `adcRange = 8192`, with automatic anti-saturation step-down if `rawIr > 220000`).

### Arduino IDE Libraries & Board Settings
1. Install via Arduino Library Manager:
   - `NimBLE-Arduino` (**v2.x**, v2.1+ callback API)
   - `Adafruit GFX Library`
   - `Adafruit ST7735 and ST7789 Library`
   - `SparkFun MAX3010x Pulse and Proximity Sensor Library`
2. Open [vitalx_v2_2.ino](file:///C:/Users/vncth/.gemini/antigravity/scratch/vitalx/firmware/vitalx_v2_2/vitalx_v2_2.ino) in Arduino IDE.
3. Board Settings:
   - Board: **ESP32S3 Dev Module** (or **LOLIN S3 Mini**)
   - **USB CDC On Boot**: **Enabled** (needed for USB-C Web Serial failsafe; firmware uses non-blocking `Serial.availableForWrite()` so untethered 500 mAh LiPo boot never stalls)
   - Flash Mode: QIO 80 MHz
4. Click **Verify** then **Upload**. Open Serial Monitor (115200 baud) after boot to confirm `#VITALX_BOOT_HEAP:<bytes> CANVAS:<OK|FALLBACK>` (`OK` means 240×240 `GFXcanvas16` allocated cleanly before `setupBle()`; if SRAM is tight, `renderFallbackDirect()` automatically renders dirty-checked screens).

---

## 3. Forensic Fixes vs `code_on_dinh1.ino`

| Defect in `code_on_dinh1.ino` | Root Cause | Fix in Firmware v2.2 |
|---|---|---|
| **Arm-swing HR >100 BPM spikes** | Single-channel IR threshold detector with no motion gate | Dual-wavelength Red+IR SQI (DC stability, DC-normalized AC surge gate, Pearson $r \ge 0.75$, arterial Ratio-of-Ratios $R \in [0.35, 0.85]$, `MOTION_HOLD_MS = 1100 ms`) |
| **Half-rate locking (140→70 BPM)** | Time-domain peak detector skipped peaks when `adaptiveThresh` stayed elevated | **YIN CMNDF** on 2.8s (140 samples @ 50 Hz) + parabolic interpolation + `EXER→RECO` hardware `wakeUp()+clearFIFO()`, 1.0s discard, DC IIR pre-seeding, stale-BPM clear, and 6.5s slew unclamp |
| **SpO2 stuck at 85%** | Instantaneous `|raw-dc|` ratio + slow EMA starting from `0.0` even during motion | Windowed RMS $R$ gated on `SQI>=65`, `PI>=0.25%`, `r>=0.78`, Maxim quadratic calibration, direct first-lock init |
| **RMSSD 170–199 ms spikes** | `abs(diff) < 250` allowed missed-beat jumps & non-consecutive IBIs | Parabolic IBI + **Malik-20% filter** + strict consecutive `beatSeqId` pair guard + cleared across `EXER→RECO` |
| **RestSec 120s pinning / backward jumps** | Exponential decay recomputed continuously on every HR jitter; short 10s peak window | **`CleanPeak` 2..18s window** + **Checkpoint-latched monotonic countdown** (`t=0s`, `t=30s` ML-T30, `t=60s` ML-T60) |
| **Flickering TFT & LiPo drain** | Direct-to-TFT redraws, LEDs active during sets, full-on BL, no BLE | Single `GFXcanvas16` allocated **before** `setupBle()`, `SPI 20 MHz`, `EXER` hardware `shutDown()` (80 ms TUT ticker), adaptive BL PWM (`GPIO 8`), `+3 dBm` NimBLE v2.x dual-client |

---

## 4. BLE GATT Contract (Simultaneous iPhone Bluefy + Windows Chrome)

- **Device Name**: `VITALX_Watch` (in 14B Scan Response; 21B Primary Adv carries Flags + 128-bit UUID)
- **Service UUID**: `4fafc201-1fb5-459e-8fcc-c5c9c331914b`
- **Telemetry Notify** (`beb5483e-36e1-4688-b7f5-ea07361b26a8`, 2 Hz, strictly `< 160 bytes`, Apple conn params `(12, 24, 0, 400)`):
  ```
  BPM,HRV,SpO2,PI,State,RestSec,ExType,TUT,CleanPeak,HRR30,HRR60,CVDrift,SQI,MLRest
  ```
- **Control Write / WriteNR** (`1c95d5e3-d8f7-413a-bf3d-7a2e5d7be87e`, 1-char UTF-8, `portMUX_TYPE` 16-slot ring buffer, 350 ms debounce):
  - `U`: Select `PULLUP`
  - `P`: Select `PUSHUP`
  - `E`: Start Exercise Set (`EXER`, `MAX30102 shutDown()`, counts `TUT`)
  - `R`: Finish Set → Recovery (`RECO`, `wakeUp() + clearFIFO()`, `2..18s CleanPeak`, T0/T30/T60 monotonic countdown)
  - `S`: Stop / Ready (`REST`)
  - `T`: Tare / Reset Session (`setIndex = 0`, `CVDrift = 0`, re-anchor resting HR)

---

## 5. Companion Web App, Failsafes & Data Collection (Dec 5 – Dec 10)

### Running the Web App & 3-Layer Failsafe
1. **Layer 1 — Dual BLE (Primary):**
   - **Windows Chrome:** Start local server and open `http://localhost:8080`:
     ```bash
     python webapp/serve_local.py
     ```
     *(Options: `--host 0.0.0.0 --port 8080 --cert cert.pem --key key.pem` for local HTTPS LAN testing.)*
   - **iPhone Bluefy:** Host `webapp/` over HTTPS (e.g., GitHub Pages / Cloudflare Pages / Vercel), open inside **Bluefy**, tap **Unlock Audio Chimes**, then **Connect BLE**.
2. **Layer 2 — USB-C Web Serial (Desktop Failsafe):** Click **USB Serial** in Windows Chrome (`115200` baud; automatically sets `DTR=true, RTS=false` so TinyUSB CDC streams without resetting ESP32-S3).
3. **Layer 3 — Built-in Replay / Load CSV:** Click **Demo Replay** (546 built-in frames) or **Load CSV** (accepts exported 12-, 13-, or 14-field stream CSVs). Switching transports automatically disconnects the active live link and isolates real vs demo logs.

### Multi-Day Single-Subject Protocol (2-Step Non-Circular Tagging)
To replace the synthetic bootstrap weights (`bootstrap_synthetic_v1`) with **personal TinyML models** before **Dec 12**:
1. Train **4–6 days**, **6–10 sets/day** alternating Pull-ups (`U`) and Push-ups (`P`), deliberately varying rest times (e.g., 55–65s, 85–105s, 120–145s) while keeping your forearm still during `RECO` (`SQI >= 70%`).
2. **2-Step Pairing in the Web App (captures next-set performance outcome):**
   - After **Set 1** (`E -> R`), enter Set 1's reps and click **Save Set 1 Baseline**.
   - Rest, complete **Set 2** (`E -> R`), enter Set 2's **Reps Completed**, **RPE (5–10)**, and **Ready for Next Set?**, then click **Log Set Outcome** (pairs Set 1's recovery features + `t_phys_sec` + `rest_given_sec` with Set 2's `rep_retention_pct`).
3. Click **Export Sets CSV** at the end of each workout and place real `vitalx_sets_*.csv` files into `ml/data/real/`. *(Note: sets logged during Demo Replay export as `vitalx_demo_sets_*.csv` with `data_origin=replay_demo` and are automatically rejected by `ml/preprocess.py`.)*

---

## 6. TinyML Retraining & Verification Commands

```bash
# 1. Train & export bootstrap TinyML headers (synthetic baseline)
python ml/run_pipeline.py

# 2. Train on real collected sets (>= 12 clean sets in ml/data/real/)
python ml/run_pipeline.py --real-dir ml/data/real

# 3. Hybrid early-days retraining (combines real sets + bootstrap prior)
python ml/run_pipeline.py --real-dir ml/data/real --include-bootstrap

# 4. Standalone C99-vs-Python float32 parity & NaN/Inf safety check
python ml/verify_parity.py

# 5. Full verification suites
python tests/test_firmware_audit.py
python tests/test_dsp_simulation.py
python tests/test_ml_pipeline.py
python tests/test_ml_float32_parity.py
node --check webapp/app.js
node --check webapp/telemetry_core.js
node tests/test_webapp_logic.mjs
node tests/test_webapp_regressions.mjs
python tests/e2e/run_e2e.py
python tests/e2e/run_e2e.py --skip-browser
```

See [docs/DEFENSE_PACKAGE.md](file:///C:/Users/vncth/.gemini/antigravity/scratch/vitalx/docs/DEFENSE_PACKAGE.md) for the complete Dec 12 presentation architecture, reproducible benchmark/ablation tables, live demo runbook, and technical Q&A.
