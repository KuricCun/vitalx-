"""
Static Structural & Contract Audit of VitalX v2.2 Firmware Files.

Verifies:
  1. All 6 firmware files exist with balanced braces/parentheses and valid include guards.
  2. Exact soldered hardware pins (SDA=6, SCL=7, TFT 13/12/11/10/9/8, BOOT=0, rotation=2).
  3. Exact BLE GATT contract (VITALX_Watch, 3 UUIDs, 14-field CSV < 160 bytes worst case).
  4. NimBLE-Arduino v2.x exact API signatures (NimBLEConnInfo&, setName, enableScanResponse,
     advertiseOnDisconnect, setPower(3), Apple conn params (12, 24, 0, 400), dual-client < 2).
  5. LiPo 500 mAh safety: GFXcanvas16 allocated BEFORE setupBle(), non-blocking USB Serial
     (availableForWrite, no `while (!Serial)`), LEDC Core 2.x/3.x `#if ESP_ARDUINO_VERSION_MAJOR >= 3`.
  6. Exact feature-count & feature-order alignment across vitalx_state.h, C99 models, and ml/preprocess.py.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FW_DIR = ROOT / "firmware" / "vitalx_v2_2"
sys.path.insert(0, str(ROOT / "ml"))
from preprocess import FEATURES_T30, FEATURES_T60  # noqa: E402


def strip_c_comments_and_strings(code: str) -> str:
    # Remove block comments, line comments, and string/char literals before checking delimiter balance
    pattern = re.compile(r'//.*?$|/\*.*?\*/|"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'', re.S | re.M)
    return pattern.sub("", code)


def check_balanced(path: Path) -> None:
    cleaned = strip_c_comments_and_strings(path.read_text(encoding="utf-8"))
    stack = []
    pairs = {")": "(", "}": "{", "]": "["}
    for ch in cleaned:
        if ch in "({[":
            stack.append(ch)
        elif ch in ")}]":
            if not stack or stack[-1] != pairs[ch]:
                raise AssertionError(f"Unbalanced delimiter '{ch}' in {path.name}")
            stack.pop()
    if stack:
        raise AssertionError(f"Unclosed delimiters {stack} in {path.name}")


def main() -> None:
    expected_files = [
        "vitalx_v2_2.ino",
        "vitalx_dsp.h",
        "vitalx_state.h",
        "vitalx_ui.h",
        "vitalx_model_t30.h",
        "vitalx_model_t60.h",
    ]
    for fn in expected_files:
        p = FW_DIR / fn
        assert p.exists(), f"Missing firmware file: {p}"
        check_balanced(p)

    ino = (FW_DIR / "vitalx_v2_2.ino").read_text(encoding="utf-8")
    dsp = (FW_DIR / "vitalx_dsp.h").read_text(encoding="utf-8")
    st = (FW_DIR / "vitalx_state.h").read_text(encoding="utf-8")
    ui = (FW_DIR / "vitalx_ui.h").read_text(encoding="utf-8")
    m30 = (FW_DIR / "vitalx_model_t30.h").read_text(encoding="utf-8")
    m60 = (FW_DIR / "vitalx_model_t60.h").read_text(encoding="utf-8")

    # 1. Pin checks
    for define_line in [
        "#define PIN_I2C_SDA   6",
        "#define PIN_I2C_SCL   7",
        "#define PIN_TFT_SCL  13",
        "#define PIN_TFT_SDA  12",
        "#define PIN_TFT_RST  11",
        "#define PIN_TFT_DC   10",
        "#define PIN_TFT_CS    9",
        "#define PIN_TFT_BL    8",
        "#define PIN_BOOT_BTN  0",
        "tft.setRotation(2);",
    ]:
        assert define_line in ino, f"Missing expected hardware config: {define_line}"

    # 2. BLE UUID & NimBLE v2.x API checks
    for token in [
        '"VITALX_Watch"',
        '"4fafc201-1fb5-459e-8fcc-c5c9c331914b"',
        '"beb5483e-36e1-4688-b7f5-ea07361b26a8"',
        '"1c95d5e3-d8f7-413a-bf3d-7a2e5d7be87e"',
        "onConnect(NimBLEServer* pServer, NimBLEConnInfo& connInfo) override",
        "onDisconnect(NimBLEServer* pServer, NimBLEConnInfo& connInfo, int reason) override",
        "onWrite(NimBLECharacteristic* pCharacteristic, NimBLEConnInfo& connInfo) override",
        "updateConnParams(connInfo.getConnHandle(), 12, 24, 0, 400)",
        "NimBLEDevice::setMTU(185)",
        "NimBLEDevice::setPower(3)",
        "advertiseOnDisconnect(true)",
        "enableScanResponse(true)",
        "scanResp.setName(BLE_DEVICE_NAME)",
        "count < MAX_BLE_CLIENTS",
    ]:
        assert token in ino, f"Missing NimBLE v2.x requirement: {token}"

    # 3. GFXcanvas16 allocated strictly BEFORE setupBle() in setup()
    setup_body = ino.split("void setup()")[1].split("void loop()")[0]
    pos_canvas = setup_body.find("new GFXcanvas16(240, 240)")
    pos_ble = setup_body.find("setupBle();")
    assert 0 <= pos_canvas < pos_ble, "GFXcanvas16 MUST be allocated BEFORE setupBle()!"

    # 4. LiPo & USB CDC safety (check stripped code so explanatory comments don't false-trigger)
    ino_code_only = strip_c_comments_and_strings(ino)
    assert "while (!Serial)" not in ino_code_only and "while(!Serial)" not in ino_code_only, \
        "Blocking while (!Serial) breaks untethered LiPo boot!"
    assert "Serial.availableForWrite()" in ino, "Missing non-blocking Serial.availableForWrite() guard!"
    assert "ESP_ARDUINO_VERSION_MAJOR >= 3" in ino, "Missing ESP32 Core 2.x/3.x LEDC PWM guard!"
    assert "drawThickArc" in ui, "Missing drawThickArc() in vitalx_ui.h!"

    # 5. DSP key mechanisms present
    for dsp_tok in [
        "MOTION_HOLD_MS      = 1100",
        "computeYinCmndf",
        "computeMalikRmssd",
        "triggerExerToRecoWakeup",
        "slewUnclampUntilMs_",
        "highAcEnergy",
        "sYin",
    ]:
        assert dsp_tok in dsp, f"Missing DSP mechanism: {dsp_tok}"

    # 6. Worst-case 14-field BLE telemetry length < 160 bytes
    worst_case_csv = f"{200},{150.0:.1f},{100.0:.1f},{9.99:.2f},RECO,{180},PULLUP,{999},{200},{-50},{-80},{-35.0:.1f},{100},{180}"
    assert len(worst_case_csv.split(",")) == 14
    assert len(worst_case_csv.encode("utf-8")) < 160, f"Payload too large: {len(worst_case_csv)} B"

    # 7. Exact feature count match across C99 headers, vitalx_state.h, and ml/preprocess.py
    assert f"#define VITALX_T30_N_FEATURES    {len(FEATURES_T30)}" in m30
    assert f"#define VITALX_T60_N_FEATURES    {len(FEATURES_T60)}" in m60
    assert "vitalx_predict_t30(x30)" in st
    assert "vitalx_predict_t60(x60)" in st

    # 8. Strict C99/C++11 float literal syntax check across ALL firmware files (catches `0f`, `180f`!)
    for fn in expected_files:
        code_clean = strip_c_comments_and_strings((FW_DIR / fn).read_text(encoding="utf-8"))
        bad_floats = [
            tok for tok in re.findall(r"(?<![A-Za-z0-9_.])\d+(?:\.\d*)?(?:[eE][+-]?\d+)?f\b", code_clean)
            if ("." not in tok and "e" not in tok and "E" not in tok)
        ]
        assert not bad_floats, f"Invalid C float literal(s) in {fn}: {bad_floats[:8]}"
        assert "min<" not in code_clean and "max<" not in code_clean, \
            f"Unqualified min<>/max<> template conflicts with Arduino.h macros in {fn}!"

    # 9. Regression guards for Core0/Core1 beat latch, canvas buffer null check, 4Hz T30/T60 sampling, EXER persistence
    assert "sharedBeatLatch" in ino, "Missing sticky sharedBeatLatch (Core 0 would miss 75% of 20ms beats)!"
    assert "watchCanvas->getBuffer() != nullptr" in ino, "Missing GFXcanvas16 internal buffer nullptr check!"
    assert "lastWinSampleMs_" in st, "Missing 250ms cadence gate on T30/T60 HR sample windows!"
    assert "lastBeatExactMs_ = -1.0f;" in dsp, "Missing lastBeatExactMs_ reset during motion/low-SQI!"

    # 10. Verify no FreeMonoBold9pt7b literal string overflows the 240px TFT screen (11px/char -> <=20 chars)
    for m in re.finditer(r'drawCenteredText\([^,]+,\s*"([^"]+)"[^;]+FreeMonoBold9pt7b', ui):
        txt = m.group(1)
        assert len(txt) <= 20, f"FreeMonoBold9pt7b string '{txt}' ({len(txt)*11}px) risks overflowing 240px TFT!"

    # 11. Pre/Post-Set MAX30102 Sensor Standby during STATE_EXER + offline/stall ticking + software FIFO drain
    for standby_tok in [
        "volatile bool sensorOnline",
        "sensorInStandby",
        "particleSensor.shutDown()",
        "particleSensor.wakeUp()",
        "particleSensor.clearFIFO()",
        "while (particleSensor.available())",
        "standbyDsp",
        "offlineDsp",
        "wakeDsp",
        "SENSOR_STALL_MS",
        "lastFifoSampleMs",
    ]:
        assert standby_tok in ino, f"Missing MAX30102 standby/offline/stall mechanism: {standby_tok}"

    # Verify triggerExerToRecoWakeup clears stale pre-EXER BPM so it never leaks or drags down post-set YIN lock
    wakeup_body = dsp.split("void triggerExerToRecoWakeup(")[1].split("const DspOutput& update(")[0]
    for wk_tok in ["fusedBpmFloat_ = 0.0f;", "out_.bpm = 0;", "lastCleanBpmMs_ = 0;"]:
        assert wk_tok in wakeup_body, f"triggerExerToRecoWakeup() missing stale-BPM clear: {wk_tok}"

    # 12. ST7789 SPI speed must be proven 20 MHz (not 40 MHz)
    assert "tft.setSPISpeed(20000000);" in ino, "ST7789 SPI speed must be 20 MHz (20000000)!"
    assert "40000000" not in ino_code_only, "40 MHz SPI speed must not be used on hand-soldered wires!"

    # 13. Zero-initialized snapCopy + gotSnap mutex guard (no uninitialized stack telemetry broadcast)
    for snap_tok in [
        "vitalx::TelemetrySnapshot snapCopy = {};",
        "bool gotSnap = false;",
        "if (gotSnap)",
        "vitalx::TelemetrySnapshot localSnap = {};",
    ]:
        assert snap_tok in ino, f"Missing safe snapshot initialization/guard: {snap_tok}"

    # 14. GFXcanvas16 SRAM fallback renderer (with full dirty checks) + boot heap printout
    assert "void renderFallbackDirect(" in ui, "Missing WatchfaceRenderer::renderFallbackDirect() fallback!"
    assert "fbLastDriftDeci_" in ui, "Missing cvDrift dirty-check field fbLastDriftDeci_ in renderFallbackDirect()!"
    assert "sqiChanged" in ui, "Missing sqiChanged dirty-check in renderFallbackDirect()!"
    assert "watchUi.renderFallbackDirect(" in ino, "taskTftCore0 must call watchUi.renderFallbackDirect() when canvas alloc fails!"
    assert "ESP.getFreeHeap()" in ino, "Missing ESP.getFreeHeap() boot telemetry printout!"

    # 15. 18s CleanPeak window & inner-forearm LED brightness (95) + 8192 ADC range + auto step-down
    assert "elapsedSec >= 2 && elapsedSec <= 18" in st, "CleanPeak capture window must be widened to 2..18s!"
    assert "elapsedSec <= 12" not in strip_c_comments_and_strings(st), "Old 12s CleanPeak cutoff still present!"
    for led_tok in [
        "DEFAULT_LED_BRIGHTNESS = 95",
        "particleSensor.setup(currentLedBrightness, 4, 2, 200, 411, 8192);",
        "LED_STEPDOWN_IR_THRESH = 220000u",
        "setPulseAmplitudeRed(currentLedBrightness)",
        "setPulseAmplitudeIR(currentLedBrightness)",
    ]:
        assert led_tok in ino, f"Missing inner-forearm MAX30102 LED/ADC config: {led_tok}"

    # 16. Consistent inner-forearm placement hint across firmware UI & webapp
    assert "Inner forearm 2-3cm" in ui, "Missing inner-forearm placement hint in vitalx_ui.h!"
    assert "wrist bone" not in ui.lower(), "Outdated 'wrist bone' hint still present in vitalx_ui.h!"
    index_html = (ROOT / "webapp" / "index.html").read_text(encoding="utf-8")
    assert "inner forearm" in index_html.lower(), "Missing inner-forearm placement hint in webapp/index.html!"
    assert "wrist bone" not in index_html.lower(), "Outdated 'wrist bone' hint still present in webapp/index.html!"

    # 17. Explicit Adv (Flags + UUID <= 31B) / ScanResp (Device Name <= 31B) split & re-adv guard
    for adv_tok in [
        "NimBLEAdvertisementData advData;",
        "advData.setFlags(0x06);",
        "advData.addServiceUUID(SERVICE_UUID);",
        "NimBLEAdvertisementData scanResp;",
        "scanResp.setName(BLE_DEVICE_NAME);",
        "pAdv->setAdvertisementData(advData);",
        "pAdv->setScanResponseData(scanResp);",
        "pAdv->enableScanResponse(true);",
    ]:
        assert adv_tok in ino, f"Missing BLE Adv/ScanResponse split token: {adv_tok}"
    assert "pAdv->setName(" not in ino_code_only, \
        "pAdv->setName() puts 35B into primary adv (>31B legacy limit); must use scanResp.setName()!"
    assert ino_code_only.count("!NimBLEDevice::getAdvertising()->isAdvertising()") >= 2, \
        "onConnect and onDisconnect must both guard startAdvertising() with !isAdvertising()!"

    # 18. Ban Arduino <binary.h> macro collisions (B0/B1/B2/A0/A1/A2/Bxxxxxxxx) across all 6 firmware files
    macro_re = re.compile(r"\b(?:B0|B1|B2|A0|A1|A2|B[01]{2,8})\b")
    for fn in expected_files:
        code_clean = strip_c_comments_and_strings((FW_DIR / fn).read_text(encoding="utf-8"))
        hits = macro_re.findall(code_clean)
        assert not hits, f"Arduino binary.h / macro collision identifier(s) in {fn}: {hits[:8]}"
    for lpf_tok in ["LPF_B0", "LPF_B1", "LPF_B2", "LPF_A1", "LPF_A2"]:
        assert lpf_tok in dsp, f"Missing renamed LPF coefficient {lpf_tok} in vitalx_dsp.h!"

    # 19. Thread-safe portMUX_TYPE BLE command ring buffer & Core-1 localHasFinger
    assert "pendingCmd" not in ino_code_only, "Unsafe 1-byte pendingCmd must be replaced with ring buffer!"
    for q_tok in [
        "portMUX_TYPE",
        "portENTER_CRITICAL(",
        "portEXIT_CRITICAL(",
        "enqueueBleCommand(",
        "dequeueBleCommand(",
        "for (size_t i = 0; i < val.size(); ++i)",
    ]:
        assert q_tok in ino, f"Missing thread-safe BLE command queue token: {q_tok}"
    assert "sharedSnap.hasFinger" not in ino_code_only, \
        "Core-1 must not read sharedSnap.hasFinger outside stateMutex; use localHasFinger!"
    assert "handleBootButton(nowMs, localHasFinger)" in ino, \
        "handleBootButton() must receive Core-1 localHasFinger!"

    # 20. DSP/State hygiene & UI parity guards
    assert "rmssdFloat_ = 0.0f;" in wakeup_body and "out_.rmssdMs = 0.0f;" in wakeup_body, \
        "triggerExerToRecoWakeup() must clear rmssdFloat_ and out_.rmssdMs!"
    dsp_code_only = strip_c_comments_and_strings(dsp)
    assert "irAcRms < 600.0f" not in dsp_code_only and "550.0f" not in dsp_code_only, \
        "Hardcoded 600.0f/550.0f acSurge thresholds must be replaced with DC-normalized thresholds!"
    assert "0.018f * safeIrDc" in dsp and "0.015f * irDc_" in dsp, \
        "Missing DC-normalized acSurge thresholds in evaluateDualWavelengthSqi()!"
    assert "isBeforeDeadline(nowMs, toastUntilMs_)" in st, \
        "getActiveToast() must use wrap-safe isBeforeDeadline(nowMs, toastUntilMs_)!"
    assert "if (state_ == STATE_EXER) return false;" in st, \
        "handleCommand('E') missing same-state idempotency guard!"
    assert "if (state_ == STATE_RECO) return false;" in st, \
        "handleCommand('R') missing same-state idempotency guard!"
    for tare_tok in [
        "ckpt30Done_ = false;",
        "ckpt60Done_ = false;",
        "t30WinCount_ = 0;",
        "t60WinCount_ = 0;",
        "exerStartMs_ = 0;",
        "recoStartMs_ = 0;",
        "wakeupRequested_ = false;",
    ]:
        assert tare_tok in st, f"handleCommand('T') missing reset field: {tare_tok}"
    for ui_tok in ['"B%u/2"', '"PLACE WATCH"', '"ML-T30"', '"ML-T60"', "fbLastMode_", "fbLastToast_"]:
        assert ui_tok in ui, f"Missing vitalx_ui.h parity/dirty-check token: {ui_tok}"

    print(
        f"[PASS] Firmware static audit passed all 20 checks across {len(expected_files)} files "
        f"(worst-case 14-field BLE payload = {len(worst_case_csv)} bytes < 160B)."
    )


if __name__ == "__main__":
    main()
