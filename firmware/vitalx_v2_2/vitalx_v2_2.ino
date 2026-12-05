/*
 * ============================================================================
 * VitalX Watch Firmware v2.2 — ESP32-S3 SuperMini + MAX30102 + ST7789 + TinyML
 * ============================================================================
 * Fixed Hardware Pins (DO NOT CHANGE):
 *   - MAX30102 I2C : SDA = GPIO 6, SCL = GPIO 7
 *   - ST7789 240x240 SPI (rotation=2):
 *       SCL = 13, MOSI/SDA = 12, RST = 11, DC = 10, CS = 9, BL = 8 (PWM)
 *   - BOOT Button  : GPIO 0 (INPUT_PULLUP)
 *   - Power Supply : 500 mAh LiPo battery (soft-start BL PWM + +3 dBm BLE TX)
 *
 * Arduino IDE Libraries Required:
 *   - NimBLE-Arduino (v2.x)
 *   - Adafruit GFX Library
 *   - Adafruit ST7735 and ST7789 Library
 *   - SparkFun MAX3010x Pulse and Proximity Sensor Library
 *
 * BLE GATT Contract:
 *   - Device Name      : VITALX_Watch
 *   - Service UUID     : 4fafc201-1fb5-459e-8fcc-c5c9c331914b
 *   - Telemetry Notify : beb5483e-36e1-4688-b7f5-ea07361b26a8 (14 CSV fields, <160B)
 *   - Control Write/NR : 1c95d5e3-d8f7-413a-bf3d-7a2e5d7be87e ('U','P','E','R','S','T')
 *   - Simultaneous dual-client support: iPhone Bluefy + Windows Chrome
 * ============================================================================
 */

#include <Arduino.h>
#include <Wire.h>
#include <SPI.h>
#include <NimBLEDevice.h>
#include <Adafruit_GFX.h>
#include <Adafruit_ST7789.h>
#include "MAX30105.h"

#include "vitalx_dsp.h"
#include "vitalx_state.h"
#include "vitalx_ui.h"

// ============================================================================
// FIXED SOLDERED HARDWARE PIN DEFINITIONS
// ============================================================================
#define PIN_I2C_SDA   6
#define PIN_I2C_SCL   7

#define PIN_TFT_SCL  13
#define PIN_TFT_SDA  12
#define PIN_TFT_RST  11
#define PIN_TFT_DC   10
#define PIN_TFT_CS    9
#define PIN_TFT_BL    8

#define PIN_BOOT_BTN  0

// ============================================================================
// BLE GATT UUIDs & PARAMETERS
// ============================================================================
static const char* BLE_DEVICE_NAME = "VITALX_Watch";
static const char* SERVICE_UUID    = "4fafc201-1fb5-459e-8fcc-c5c9c331914b";
static const char* CHAR_TELEM_UUID = "beb5483e-36e1-4688-b7f5-ea07361b26a8";
static const char* CHAR_CTRL_UUID  = "1c95d5e3-d8f7-413a-bf3d-7a2e5d7be87e";

static constexpr uint8_t  MAX_BLE_CLIENTS        = 2;
static constexpr uint32_t TELEM_INTERVAL_MS      = 500;     // 2 Hz BLE/Serial telemetry
static constexpr uint32_t DSP_PERIOD_MS          = 20;      // Exact 50 Hz DSP cadence
static constexpr uint32_t STANDBY_TICK_MS        = 80;      // 12.5 Hz state tick during EXER standby / offline
static constexpr uint32_t SENSOR_STALL_MS        = 2500;    // Mark sensor offline if FIFO stalls >2.5s outside EXER
static constexpr uint8_t  DEFAULT_LED_BRIGHTNESS = 95;      // ~18.6 mA: strong inner-forearm PI%, LiPo-safe with EXER shutDown
static constexpr uint8_t  MIN_LED_BRIGHTNESS     = 50;      // Floor for automatic anti-saturation step-down
static constexpr uint32_t LED_STEPDOWN_IR_THRESH = 220000u; // Auto step-down threshold below 18-bit clip

// LiPo 500 mAh Backlight PWM Brightness Tiers (0..255)
static constexpr uint8_t BL_PWM_ACTIVE = 190;  // ~75% in REST / RECO
static constexpr uint8_t BL_PWM_EXER   = 115;  // ~45% during active set
static constexpr uint8_t BL_PWM_IDLE   = 38;   // ~15% when wrist removed

// ============================================================================
// GLOBAL HARDWARE & ENGINE INSTANCES
// ============================================================================
MAX30105      particleSensor;
volatile bool sensorOnline         = false;
bool          sensorInStandby      = false;
uint8_t       currentLedBrightness = DEFAULT_LED_BRIGHTNESS;
uint8_t       highIrStreak         = 0;
uint32_t      lastFifoSampleMs     = 0;

Adafruit_ST7789 tft = Adafruit_ST7789(&SPI, PIN_TFT_CS, PIN_TFT_DC, PIN_TFT_RST);
GFXcanvas16* watchCanvas = nullptr;  // Allocated ONCE BEFORE setupBle()!

vitalx::PpgDspEngine         dspEngine;
vitalx::WorkoutStateMachine  stateMachine;
vitalx::WatchfaceRenderer    watchUi;

// Shared cross-core state protected by FreeRTOS mutex
SemaphoreHandle_t stateMutex = nullptr;
vitalx::TelemetrySnapshot sharedSnap = {};
bool sharedBeatLatch = false;
char sharedToast[28] = {0};

// Thread-safe critical-section BLE command ring buffer (Core 0 NimBLE -> Core 1 loop)
static constexpr size_t CMD_QUEUE_CAP = 16;
static portMUX_TYPE cmdQueueMux = portMUX_INITIALIZER_UNLOCKED;
static char cmdQueue[CMD_QUEUE_CAP] = {0};
static volatile size_t cmdHead = 0;
static volatile size_t cmdTail = 0;

static void enqueueBleCommand(char c) {
    if (c == '\0' || c == '\r' || c == '\n' || c == ' ') return;
    portENTER_CRITICAL(&cmdQueueMux);
    size_t next = (cmdHead + 1u) % CMD_QUEUE_CAP;
    if (next != cmdTail) {
        cmdQueue[cmdHead] = c;
        cmdHead = next;
    }
    portEXIT_CRITICAL(&cmdQueueMux);
}

static bool dequeueBleCommand(char& outCmd) {
    bool has = false;
    portENTER_CRITICAL(&cmdQueueMux);
    if (cmdTail != cmdHead) {
        outCmd = cmdQueue[cmdTail];
        cmdTail = (cmdTail + 1u) % CMD_QUEUE_CAP;
        has = true;
    }
    portEXIT_CRITICAL(&cmdQueueMux);
    return has;
}

// BLE handles
NimBLEServer*         pBleServer = nullptr;
NimBLECharacteristic* pTelemChar = nullptr;
NimBLECharacteristic* pCtrlChar  = nullptr;
volatile uint8_t      bleClientCount = 0;

// Physical BOOT button state
bool     lastBtnState     = HIGH;
uint32_t lastBtnDebounce  = 0;

// Backlight PWM helper (compatible with Arduino-ESP32 Core 2.x & 3.x)
static uint8_t currentBlDuty = 0;

static void initBacklightPwm() {
#if defined(ESP_ARDUINO_VERSION_MAJOR) && ESP_ARDUINO_VERSION_MAJOR >= 3
    ledcAttach(PIN_TFT_BL, 5000, 8);
    ledcWrite(PIN_TFT_BL, 0);
#else
    ledcSetup(0, 5000, 8);
    ledcAttachPin(PIN_TFT_BL, 0);
    ledcWrite(0, 0);
#endif
    currentBlDuty = 0;
}

static void setBacklightDuty(uint8_t duty) {
    if (duty == currentBlDuty) return;
    currentBlDuty = duty;
#if defined(ESP_ARDUINO_VERSION_MAJOR) && ESP_ARDUINO_VERSION_MAJOR >= 3
    ledcWrite(PIN_TFT_BL, duty);
#else
    ledcWrite(0, duty);
#endif
}

static void rampBacklightSmooth(uint8_t targetDuty) {
    // Soft ramp prevents LiPo 500 mAh voltage sag at boot (macro-safe int math)
    for (int d = (int)currentBlDuty; d < (int)targetDuty; d += 8) {
        setBacklightDuty((uint8_t)d);
        delay(8);
    }
    setBacklightDuty(targetDuty);
}

// ============================================================================
// NIMBLE-ARDUINO v2.x SERVER & CONTROL CALLBACKS (DUAL-CLIENT iOS + CHROME)
// ============================================================================
class VitalXServerCallbacks : public NimBLEServerCallbacks {
    void onConnect(NimBLEServer* pServer, NimBLEConnInfo& connInfo) override {
        // Apple BLE accessory guideline compliant conn params:
        // minInterval=12 (15ms), maxInterval=24 (30ms), latency=0, timeout=400 (4000ms)
        pServer->updateConnParams(connInfo.getConnHandle(), 12, 24, 0, 400);
        uint8_t count = (uint8_t)pServer->getConnectedCount();
        bleClientCount = count;

        // Re-advertise while connected < 2 so iPhone Bluefy & Windows Chrome connect together
        if (count < MAX_BLE_CLIENTS && !NimBLEDevice::getAdvertising()->isAdvertising()) {
            NimBLEDevice::startAdvertising();
        }
    }

    void onDisconnect(NimBLEServer* pServer, NimBLEConnInfo& connInfo, int reason) override {
        (void)connInfo;
        (void)reason;
        uint8_t count = (uint8_t)pServer->getConnectedCount();
        bleClientCount = count;
        if (count < MAX_BLE_CLIENTS && !NimBLEDevice::getAdvertising()->isAdvertising()) {
            NimBLEDevice::startAdvertising();
        }
    }
};

class VitalXControlCallbacks : public NimBLECharacteristicCallbacks {
    void onWrite(NimBLECharacteristic* pCharacteristic, NimBLEConnInfo& connInfo) override {
        (void)connInfo;
        NimBLEAttValue val = pCharacteristic->getValue();
        for (size_t i = 0; i < val.size(); ++i) {
            enqueueBleCommand((char)val.data()[i]);
        }
    }
};

static VitalXServerCallbacks  bleServerCbs;
static VitalXControlCallbacks bleCtrlCbs;

static void setupBle() {
    NimBLEDevice::init(BLE_DEVICE_NAME);
    NimBLEDevice::setMTU(185);  // Single-packet 14-field CSV telemetry (<160B)
    NimBLEDevice::setPower(3);  // +3 dBm: reliable room range, LiPo-friendly peak TX current

    pBleServer = NimBLEDevice::createServer();
    pBleServer->setCallbacks(&bleServerCbs);
    pBleServer->advertiseOnDisconnect(true);

    NimBLEService* pService = pBleServer->createService(SERVICE_UUID);

    pTelemChar = pService->createCharacteristic(
        CHAR_TELEM_UUID,
        NIMBLE_PROPERTY::READ | NIMBLE_PROPERTY::NOTIFY
    );
    pTelemChar->setValue("0,0.0,0.0,0.00,NONE,0,PULLUP,0,0,0,0,0.0,0,0");

    pCtrlChar = pService->createCharacteristic(
        CHAR_CTRL_UUID,
        NIMBLE_PROPERTY::WRITE | NIMBLE_PROPERTY::WRITE_NR
    );
    pCtrlChar->setCallbacks(&bleCtrlCbs);

    pService->start();

    NimBLEAdvertising* pAdv = NimBLEDevice::getAdvertising();
    NimBLEAdvertisementData advData;
    advData.setFlags(0x06);               // General Discoverable + BR/EDR unsupported (3 B)
    advData.addServiceUUID(SERVICE_UUID); // 128-bit UUID (18 B -> 21 B total <= 31 B legacy limit)

    NimBLEAdvertisementData scanResp;
    scanResp.setName(BLE_DEVICE_NAME);    // "VITALX_Watch" (14 B <= 31 B)

    pAdv->setAdvertisementData(advData);
    pAdv->enableScanResponse(true);
    pAdv->setScanResponseData(scanResp);
    pAdv->start();
}

// ============================================================================
// NON-BLOCKING USB CDC SERIAL HELPER (SAFE WHEN RUNNING ON 500mAh LIPO UNPLUGGED)
// ============================================================================
static void serialPrintlnNonBlocking(const char* line) {
    if (!Serial) return;
    size_t len = strlen(line);
    if ((size_t)Serial.availableForWrite() >= len + 2) {
        Serial.println(line);
    }
}

// ============================================================================
// CORE 0 TASK: FLICKER-FREE ST7789 240x240 WATCHFACE + ADAPTIVE BACKLIGHT
// ============================================================================
void taskTftCore0(void* parameter) {
    (void)parameter;
    vitalx::TelemetrySnapshot localSnap = {};
    char localToast[28] = {0};

    for (;;) {
        if (stateMutex && xSemaphoreTake(stateMutex, pdMS_TO_TICKS(15)) == pdTRUE) {
            localSnap = sharedSnap;
            localSnap.beatFlash = sharedBeatLatch;
            sharedBeatLatch = false;
            memcpy(localToast, sharedToast, sizeof(localToast));
            xSemaphoreGive(stateMutex);
        }

        // LiPo-friendly adaptive backlight duty
        uint8_t targetBl = BL_PWM_ACTIVE;
        if (!localSnap.hasFinger && localSnap.state == vitalx::STATE_NONE) {
            targetBl = BL_PWM_IDLE;
        } else if (localSnap.state == vitalx::STATE_EXER) {
            targetBl = BL_PWM_EXER;
        }
        // Smooth step toward target brightness (avoid Arduino min/max macro conflicts)
        if (currentBlDuty < targetBl) {
            int nextBl = (int)currentBlDuty + 12;
            if (nextBl > (int)targetBl) nextBl = (int)targetBl;
            setBacklightDuty((uint8_t)nextBl);
        } else if (currentBlDuty > targetBl) {
            int nextBl = (int)currentBlDuty - 8;
            if (nextBl < (int)targetBl) nextBl = (int)targetBl;
            setBacklightDuty((uint8_t)nextBl);
        }

        if (watchCanvas != nullptr && watchCanvas->getBuffer() != nullptr) {
            watchUi.pushWaveSample(localSnap.filtWave);
            watchUi.render(
                *watchCanvas,
                tft,
                localSnap,
                bleClientCount,
                sensorOnline,
                localToast[0] ? localToast : nullptr
            );
        } else {
            watchUi.renderFallbackDirect(
                tft,
                localSnap,
                bleClientCount,
                sensorOnline,
                localToast[0] ? localToast : nullptr
            );
        }

        vTaskDelay(pdMS_TO_TICKS(80));  // ~12.5 FPS smooth, low-power refresh
    }
}

// ============================================================================
// SENSOR INITIALIZATION (FIXED SDA=6, SCL=7 FIRST; 50 Hz TRUE FIFO OUTPUT)
// ============================================================================
static bool initMax30102() {
    static bool wireStarted = false;
    sensorOnline = false;
    if (wireStarted) {
        Wire.end();
        wireStarted = false;
    }

    Wire.begin(PIN_I2C_SDA, PIN_I2C_SCL);
    wireStarted = true;
    if (particleSensor.begin(Wire, I2C_SPEED_FAST)) {
        sensorOnline = true;
    } else if (particleSensor.begin(Wire, I2C_SPEED_STANDARD)) {
        sensorOnline = true;
    } else {
        // Fallback probe only if hardware wiring differs
        Wire.end();
        Wire.begin(PIN_I2C_SCL, PIN_I2C_SDA);
        if (particleSensor.begin(Wire, I2C_SPEED_STANDARD)) {
            sensorOnline = true;
        } else {
            // Release bus so next retry cleanly re-binds soldered SDA=6, SCL=7 on ESP32 Core 3.x
            Wire.end();
            wireStarted = false;
        }
    }

    if (sensorOnline) {
        currentLedBrightness = DEFAULT_LED_BRIGHTNESS;
        highIrStreak = 0;
        lastFifoSampleMs = millis();
        // ledBrightness=95 (~18.6mA for strong inner-forearm PI%), sampleAverage=4, ledMode=2 (Red+IR),
        // sampleRate=200 Hz -> exact 50.0 Hz FIFO output, pulseWidth=411us (18-bit), adcRange=8192
        particleSensor.setup(currentLedBrightness, 4, 2, 200, 411, 8192);
        particleSensor.clearFIFO();
        while (particleSensor.available()) {
            particleSensor.nextSample();
        }
        if (sensorInStandby) {
            particleSensor.shutDown();
        }
    }
    return sensorOnline;
}

// ============================================================================
// SETUP (STAGGERED LIPO-SAFE BOOT ORDER: CANVAS ALLOC BEFORE BLE!)
// ============================================================================
void setup() {
    Serial.begin(115200);
    // Do NOT block on `while (!Serial)` so device boots immediately on LiPo battery!

    pinMode(PIN_BOOT_BTN, INPUT_PULLUP);
    memset(&sharedSnap, 0, sizeof(sharedSnap));
    stateMutex = xSemaphoreCreateMutex();

    // 1. Initialize PWM backlight gently at 0% (no inrush brownout)
    initBacklightPwm();

    // 2. Allocate single reusable 240x240 GFXcanvas16 (115,200 B) BEFORE setupBle()!
    watchCanvas = new GFXcanvas16(240, 240);
    if (watchCanvas != nullptr && watchCanvas->getBuffer() == nullptr) {
        delete watchCanvas;
        watchCanvas = nullptr;
    }
    const bool hasCanvas = (watchCanvas != nullptr && watchCanvas->getBuffer() != nullptr);

    // 3. Initialize ST7789 SPI display (20 MHz SPI for reliable hand-soldered signal integrity)
    SPI.begin(PIN_TFT_SCL, -1, PIN_TFT_SDA, PIN_TFT_CS);
    tft.init(240, 240);
    tft.setSPISpeed(20000000);
    tft.setRotation(2);
    tft.fillScreen(ST77XX_BLACK);

    if (hasCanvas) {
        watchUi.renderBootSplash(*watchCanvas, tft, "Init Sensor...");
    } else {
        watchUi.renderBootSplashDirect(tft, "Init Sensor...");
    }
    rampBacklightSmooth(BL_PWM_ACTIVE);

    // 4. Initialize MAX30102 on SDA=6, SCL=7
    initMax30102();
    delay(120);  // Let 3.3V rail settle before BLE radio calibration peak

    if (hasCanvas) {
        watchUi.renderBootSplash(*watchCanvas, tft, sensorOnline ? "Init BLE 2x..." : "Sensor Offline!");
    } else {
        watchUi.renderBootSplashDirect(tft, sensorOnline ? "Init BLE 2x..." : "Sensor Offline!");
    }

    // 5. Initialize NimBLE-Arduino v2.x dual-client server
    setupBle();

    // 6. Launch Core 0 TFT UI task
    xTaskCreatePinnedToCore(taskTftCore0, "VitalXTft", 6144, NULL, 1, NULL, 0);

    char heapLine[72];
    snprintf(
        heapLine, sizeof(heapLine),
        "#VITALX_BOOT_HEAP:%u CANVAS:%s",
        (unsigned)ESP.getFreeHeap(),
        hasCanvas ? "OK" : "FALLBACK"
    );
    serialPrintlnNonBlocking(heapLine);
    serialPrintlnNonBlocking("#VITALX_V2.2_READY:BPM,HRV,SpO2,PI,State,RestSec,ExType,TUT,CleanPeak,HRR30,HRR60,CVDrift,SQI,MLRest");
}

// ============================================================================
// CORE 1 LOOP: 50 Hz DUAL-WAVELENGTH DSP + STATE MACHINE + BLE/SERIAL STREAM
// ============================================================================
static uint32_t lastDspTickMs     = 0;
static uint32_t lastStandbyTickMs = 0;
static uint32_t lastSensorRetryMs = 0;
static uint32_t lastTelemMs       = 0;
static uint32_t lastIrSample      = 0;
static uint32_t lastRedSample     = 0;
static bool     localHasFinger    = false;

static void publishSnapshot(const vitalx::TelemetrySnapshot& snap, uint32_t nowMs) {
    const char* toast = stateMachine.getActiveToast(nowMs);
    if (stateMutex && xSemaphoreTake(stateMutex, pdMS_TO_TICKS(5)) == pdTRUE) {
        sharedSnap = snap;
        if (snap.beatFlash) {
            sharedBeatLatch = true;
        }
        if (toast != nullptr) {
            snprintf(sharedToast, sizeof(sharedToast), "%s", toast);
        } else {
            sharedToast[0] = '\0';
        }
        xSemaphoreGive(stateMutex);
    }
}

static bool syncSensorStandby(uint32_t nowMs) {
    const bool wantStandby = (stateMachine.getState() == vitalx::STATE_EXER);
    if (wantStandby && !sensorInStandby) {
        if (sensorOnline) {
            particleSensor.shutDown();
        }
        sensorInStandby = true;
        lastStandbyTickMs = 0;  // Force immediate standby state tick
        return false;
    }
    if (!wantStandby && sensorInStandby) {
        if (sensorOnline) {
            particleSensor.wakeUp();
            particleSensor.clearFIFO();
            // Drain any residual samples in SparkFun MAX30105's software circular buffer
            while (particleSensor.available()) {
                particleSensor.nextSample();
            }
        }
        sensorInStandby = false;
        lastDspTickMs = nowMs;
        lastFifoSampleMs = nowMs;
        highIrStreak = 0;
        return true;  // Exited standby -> trigger DSP wake-up settle
    }
    return false;
}

void loop() {
    uint32_t nowMs = millis();

    // 1. Poll physical BOOT button (cycles REST -> EXER -> RECO -> REST)
    bool btn = digitalRead(PIN_BOOT_BTN);
    if (lastBtnState == HIGH && btn == LOW && (nowMs - lastBtnDebounce > 300u)) {
        lastBtnDebounce = nowMs;
        stateMachine.handleBootButton(nowMs, localHasFinger);
    }
    lastBtnState = btn;

    // 2. Drain thread-safe BLE command ring buffer
    char bleCmd = 0;
    while (dequeueBleCommand(bleCmd)) {
        stateMachine.handleCommand(bleCmd, nowMs);
    }

    // 3. Poll USB Serial control commands (Web Serial failsafe parity)
    while (Serial && Serial.available() > 0) {
        char c = (char)Serial.read();
        if (c != '\r' && c != '\n' && c != ' ') {
            stateMachine.handleCommand(c, nowMs);
        }
    }

    // 4. Synchronize MAX30102 hardware standby with STATE_EXER + apply DSP wake-up settle
    bool exitedStandby = syncSensorStandby(nowMs);
    bool wakeupReq     = stateMachine.consumeWakeupRequest();
    if (exitedStandby || wakeupReq) {
        dspEngine.triggerExerToRecoWakeup(nowMs);
        lastDspTickMs = nowMs;
        if (wakeupReq && !exitedStandby && sensorOnline) {
            // Discard pre-command buffered FIFO samples so post-command samples never carry older timestamps
            particleSensor.clearFIFO();
            while (particleSensor.available()) {
                particleSensor.nextSample();
            }
            lastFifoSampleMs = nowMs;
            highIrStreak = 0;
        }
        if (exitedStandby && sensorOnline) {
            // Immediately publish wake-settling snapshot so TFT & BLE switch out of EXER without waiting for FIFO
            vitalx::DspOutput wakeDsp = {};
            wakeDsp.hasFinger    = true;
            wakeDsp.motionActive = true;
            wakeDsp.sqi          = 15.0f;
            vitalx::TelemetrySnapshot wakeSnap = stateMachine.update(wakeDsp, nowMs);
            localHasFinger = wakeSnap.hasFinger;
            publishSnapshot(wakeSnap, nowMs);
        }
    }

    // 5. Sensor acquisition, EXER standby tick, or offline state-machine tick
    if (!sensorOnline) {
        // Retry sensor probe every 3s if disconnected at boot or after a mid-session I2C stall
        if (nowMs - lastSensorRetryMs >= 3000u) {
            lastSensorRetryMs = nowMs;
            initMax30102();
        }
    }

    if (sensorInStandby) {
        // Pre/Post-Set architecture: MAX30102 is in shutDown() during STATE_EXER.
        // Keep stateMachine ticking every 80 ms so TUT increments live and TFT + 2 Hz BLE stay updated.
        if (lastStandbyTickMs == 0u || (nowMs - lastStandbyTickMs >= STANDBY_TICK_MS)) {
            lastStandbyTickMs = nowMs;
            vitalx::DspOutput standbyDsp = {};
            standbyDsp.hasFinger    = true;
            standbyDsp.bpm          = 0;
            standbyDsp.sqi          = 0.0f;
            standbyDsp.motionActive = false;
            vitalx::TelemetrySnapshot snap = stateMachine.update(standbyDsp, nowMs);
            localHasFinger = snap.hasFinger;
            publishSnapshot(snap, nowMs);
        }
    } else if (sensorOnline) {
        // Drain MAX30102 FIFO @ 50 Hz (bounded drain with monotonic per-sample timestamps)
        particleSensor.check();
        int drained = 0;
        uint32_t sampleNowMs = (lastDspTickMs > 0u && (int32_t)(nowMs - lastDspTickMs) > 0) ? lastDspTickMs : nowMs;
        while (particleSensor.available() && drained < 16) {
            lastRedSample = particleSensor.getFIFORed();
            lastIrSample  = particleSensor.getFIFOIR();
            particleSensor.nextSample();
            ++drained;

            // Automatic LED brightness step-down safeguard if inner-forearm PPG approaches saturation
            if (lastIrSample > LED_STEPDOWN_IR_THRESH || lastRedSample > LED_STEPDOWN_IR_THRESH) {
                if (++highIrStreak >= 25u && currentLedBrightness > MIN_LED_BRIGHTNESS) {
                    highIrStreak = 0;
                    currentLedBrightness = (currentLedBrightness > (uint8_t)(MIN_LED_BRIGHTNESS + 15u))
                                           ? (uint8_t)(currentLedBrightness - 15u)
                                           : MIN_LED_BRIGHTNESS;
                    particleSensor.setPulseAmplitudeRed(currentLedBrightness);
                    particleSensor.setPulseAmplitudeIR(currentLedBrightness);
                }
            } else {
                highIrStreak = 0;
            }

            sampleNowMs += DSP_PERIOD_MS;
            if ((int32_t)(sampleNowMs - nowMs) > 0) {
                sampleNowMs = nowMs;
            }

            const vitalx::DspOutput& dspOut = dspEngine.update(lastIrSample, lastRedSample, sampleNowMs);
            vitalx::TelemetrySnapshot snap = stateMachine.update(dspOut, sampleNowMs);
            localHasFinger = snap.hasFinger;
            publishSnapshot(snap, sampleNowMs);
            lastDspTickMs = sampleNowMs;
        }
        if (drained > 0) {
            lastFifoSampleMs = nowMs;
        } else {
            if (nowMs - lastDspTickMs >= DSP_PERIOD_MS) {
                lastDspTickMs = nowMs;
            }
            // Mid-session FIFO stall watchdog: fall back to offline ticking & auto-reprobe if sensor hangs
            if (lastFifoSampleMs > 0u && (nowMs - lastFifoSampleMs >= SENSOR_STALL_MS)) {
                sensorOnline = false;
                lastStandbyTickMs = 0;
                lastSensorRetryMs = nowMs;
            }
        }
    } else {
        // Sensor offline and not in EXER: keep state machine/UI responsive to BLE/Serial/BOOT commands
        if (lastStandbyTickMs == 0u || (nowMs - lastStandbyTickMs >= STANDBY_TICK_MS)) {
            lastStandbyTickMs = nowMs;
            vitalx::DspOutput offlineDsp = {};
            vitalx::TelemetrySnapshot snap = stateMachine.update(offlineDsp, nowMs);
            localHasFinger = snap.hasFinger;
            publishSnapshot(snap, nowMs);
        }
    }

    // Re-check standby invariant in case stateMachine.update() transitioned out of STATE_EXER
    if (syncSensorStandby(nowMs)) {
        dspEngine.triggerExerToRecoWakeup(nowMs);
    }

    // 6. Emit 14-field BLE Notify + non-blocking USB Serial CSV at 2 Hz
    if (nowMs - lastTelemMs >= TELEM_INTERVAL_MS) {
        lastTelemMs = nowMs;

        vitalx::TelemetrySnapshot snapCopy = {};
        bool gotSnap = false;
        if (stateMutex && xSemaphoreTake(stateMutex, pdMS_TO_TICKS(5)) == pdTRUE) {
            snapCopy = sharedSnap;
            gotSnap = true;
            xSemaphoreGive(stateMutex);
        }

        if (gotSnap) {
            char csvBuf[160];
            int len = vitalx::WorkoutStateMachine::formatTelemetryCsv(snapCopy, csvBuf, sizeof(csvBuf));
            if (len > 0 && len < 160) {
                if (pTelemChar != nullptr && bleClientCount > 0) {
                    pTelemChar->setValue((const uint8_t*)csvBuf, (size_t)len);
                    pTelemChar->notify();
                }
                serialPrintlnNonBlocking(csvBuf);
            }
        }
    }

    delay(4);  // Yield to FreeRTOS IDLE / BLE stack without starving 50 Hz FIFO
}
