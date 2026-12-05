#ifndef VITALX_UI_H
#define VITALX_UI_H

/*
 * ============================================================================
 * VitalX v2.2 ST7789 240x240 Flicker-Free Sport Watchface Renderer
 * ============================================================================
 * - Renders into a single reusable GFXcanvas16 (115,200 B allocated BEFORE BLE)
 *   and pushes atomically via tft.drawRGBBitmap() -> 100% flicker-free.
 * - Uses built-in Adafruit_GFX FreeFonts (zero external font files required).
 * - Dark OLED RGB565 palette for contrast and 500 mAh LiPo battery efficiency.
 * - Custom drawThickArc() radial countdown ring for RECO mode.
 * - Live PI% / SQI / R wrist-placement calibration strip.
 * ============================================================================
 */

#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <math.h>
#include <Adafruit_GFX.h>
#include <Adafruit_ST7789.h>
#include <Fonts/FreeSansBold24pt7b.h>
#include <Fonts/FreeSansBold18pt7b.h>
#include <Fonts/FreeSansBold12pt7b.h>
#include <Fonts/FreeSans9pt7b.h>
#include <Fonts/FreeMonoBold9pt7b.h>
#include "vitalx_state.h"

namespace vitalx {

// Dark OLED RGB565 Sport Telemetry Palette
namespace col {
    static constexpr uint16_t BG        = 0x0000;  // Pure OLED black
    static constexpr uint16_t CARD      = 0x10A2;  // Deep slate card
    static constexpr uint16_t CARD_ALT  = 0x18E4;  // Slightly lifted slate
    static constexpr uint16_t BORDER    = 0x2965;  // Subtle hairline border
    static constexpr uint16_t TRACK     = 0x2124;  // Arc background track
    static constexpr uint16_t WHITE     = 0xFFFF;
    static constexpr uint16_t TEXT_DIM  = 0x9CF3;  // Muted cool gray
    static constexpr uint16_t CYAN      = 0x07FF;  // Telemetry cyan
    static constexpr uint16_t EMERALD   = 0x07EC;  // REST / Ready green
    static constexpr uint16_t CORAL     = 0xF9A6;  // EXER / Heart pulse red
    static constexpr uint16_t AMBER     = 0xFD20;  // RECO / Caution gold
    static constexpr uint16_t BLUE      = 0x3C9F;  // BLE connected blue
    static constexpr uint16_t MAGENTA   = 0xE19F;  // TinyML accent
}

class WatchfaceRenderer {
public:
    static constexpr int W = 240;
    static constexpr int H = 240;
    static constexpr int WAVE_LEN = 88;

    WatchfaceRenderer()
        : waveIdx_(0),
          fbInitialized_(false),
          fbLastMode_(-1),
          fbLastExType_(EX_PULLUP),
          fbLastBleClients_(255),
          fbLastSqi_(-1),
          fbLastMotion_(false),
          fbLastPrimary_(-9999),
          fbLastSecondary_(-9999),
          fbLastHrv_(-9999),
          fbLastSpo2_(-9999),
          fbLastPiCenti_(-9999),
          fbLastDriftDeci_(-9999),
          fbLastPeak_(-9999),
          fbLastHrr_(-9999),
          fbLastSetIdx_(-1),
          fbLastRestSrc_(REST_SRC_NONE) {
        for (int i = 0; i < WAVE_LEN; ++i) waveRing_[i] = 0.0f;
        fbLastToast_[0] = '\0';
    }

    void pushWaveSample(float v) {
        waveRing_[waveIdx_] = v;
        waveIdx_ = (waveIdx_ + 1) % WAVE_LEN;
    }

    void renderBootSplash(GFXcanvas16& c, Adafruit_ST7789& tft, const char* subtitle) {
        c.fillScreen(col::BG);
        drawThickArc(c, 120, 100, 48, 8, 220.0f, 500.0f, col::TRACK);
        drawThickArc(c, 120, 100, 48, 8, 220.0f, 430.0f, col::EMERALD);

        drawCenteredText(c, "VITALX", 120, 108, &FreeSansBold12pt7b, col::WHITE);
        drawCenteredText(c, "v2.2 TINYML", 120, 174, &FreeMonoBold9pt7b, col::CYAN);
        drawCenteredText(c, subtitle, 120, 204, &FreeSans9pt7b, col::TEXT_DIM);

        tft.drawRGBBitmap(0, 0, c.getBuffer(), W, H);
    }

    void renderBootSplashDirect(Adafruit_ST7789& tft, const char* subtitle) {
        tft.fillScreen(col::BG);
        tft.setFont(nullptr);
        tft.setTextWrap(false);
        tft.setTextSize(3);
        tft.setTextColor(col::WHITE, col::BG);
        tft.setCursor(66, 68);
        tft.print("VITALX");

        tft.setTextSize(2);
        tft.setTextColor(col::CYAN, col::BG);
        tft.setCursor(54, 112);
        tft.print("v2.2 DIRECT");

        tft.setTextSize(1);
        tft.setTextColor(col::TEXT_DIM, col::BG);
        tft.setCursor(24, 152);
        tft.print(subtitle != nullptr ? subtitle : "Booting...");
        fbInitialized_ = false;
    }

    /*
     * Lightweight dirty-checked direct-to-ST7789 fallback renderer.
     * Used only if GFXcanvas16(240, 240) allocation fails on low-SRAM boards,
     * ensuring the screen never stays permanently black.
     */
    void renderFallbackDirect(
        Adafruit_ST7789& tft,
        const TelemetrySnapshot& s,
        uint8_t bleClients,
        bool sensorOnline,
        const char* toastMsg
    ) {
        int mode = 2;  // REST
        if (!sensorOnline) {
            mode = 0;  // ERR
        } else if (s.state == STATE_NONE || (!s.hasFinger && s.state != STATE_EXER)) {
            mode = 1;  // WAIT
        } else if (s.state == STATE_EXER) {
            mode = 3;  // EXER
        } else if (s.state == STATE_RECO) {
            mode = 4;  // RECO
        }

        bool fullRedraw = (!fbInitialized_ || mode != fbLastMode_);
        if (fullRedraw) {
            tft.fillScreen(col::BG);
            tft.drawFastHLine(8, 36, W - 16, col::BORDER);
            tft.drawFastHLine(8, 188, W - 16, col::BORDER);
            fbInitialized_ = true;
            fbLastMode_ = mode;
            fbLastPrimary_ = -9999;
            fbLastSecondary_ = -9999;
            fbLastHrv_ = -9999;
            fbLastSpo2_ = -9999;
            fbLastPiCenti_ = -9999;
            fbLastDriftDeci_ = -9999;
            fbLastPeak_ = -9999;
            fbLastHrr_ = -9999;
            fbLastSetIdx_ = -1;
            fbLastSqi_ = -1;
            fbLastBleClients_ = 255;
            fbLastToast_[0] = '\0';
        }

        tft.setFont(nullptr);
        tft.setTextWrap(false);

        const bool exTypeChanged = (s.exType != fbLastExType_);
        const bool motionChanged = (s.motionActive != fbLastMotion_);
        const bool sqiChanged    = (s.sqi != fbLastSqi_);

        // 1. Top status bar (dirty-checked)
        if (fullRedraw || exTypeChanged || bleClients != fbLastBleClients_ ||
            sqiChanged || motionChanged) {
            const char* stLbl = (mode == 0) ? "ERR " : (mode == 1) ? "WAIT" : stateToStr(s.state);
            uint16_t stCol = (mode == 0 || mode == 3) ? col::CORAL
                             : (mode == 4) ? col::AMBER
                             : (mode == 2) ? col::EMERALD : col::TEXT_DIM;
            const char* exLbl = (s.exType == EX_PULLUP) ? "PULL" : "PUSH";

            tft.fillRect(0, 4, W, 28, col::BG);
            tft.setTextSize(2);
            tft.setTextColor(stCol, col::BG);
            tft.setCursor(8, 10);
            tft.print(stLbl);

            char hdr[20];
            snprintf(hdr, sizeof(hdr), "%s B%u Q%02d", exLbl, (unsigned)bleClients, clampi(s.sqi, 0, 99));
            tft.setTextColor(col::WHITE, col::BG);
            tft.setCursor(68, 10);
            tft.print(hdr);

            fbLastExType_ = s.exType;
            fbLastBleClients_ = bleClients;
            fbLastSqi_ = s.sqi;
            fbLastMotion_ = s.motionActive;
        }

        // 2. Mode body (dirty-checked per field)
        if (mode == 0) {
            if (fullRedraw) {
                tft.setTextSize(3);
                tft.setTextColor(col::CORAL, col::BG);
                tft.setCursor(44, 72);
                tft.print("MAX30102");
                tft.setTextColor(col::WHITE, col::BG);
                tft.setCursor(54, 112);
                tft.print("OFFLINE");
                tft.setTextSize(2);
                tft.setTextColor(col::TEXT_DIM, col::BG);
                tft.setCursor(32, 152);
                tft.print("SDA:6  SCL:7");
            }
        } else if (mode == 1) {
            if (fullRedraw) {
                tft.setTextSize(2);
                tft.setTextColor(col::CYAN, col::BG);
                tft.setCursor(42, 64);
                tft.print("PLACE WATCH");
                tft.setTextSize(1);
                tft.setTextColor(col::TEXT_DIM, col::BG);
                tft.setCursor(48, 96);
                tft.print("Inner forearm 2-3cm");
            }
            int irK = (int)(s.rawIr / 1000u);
            int piCenti = (int)(s.pi * 100.0f + 0.5f);
            if (fullRedraw || irK != fbLastPrimary_ || piCenti != fbLastPiCenti_) {
                char buf[36];
                snprintf(buf, sizeof(buf), "IR:%dk  PI:%.2f%%", irK, s.pi);
                tft.fillRect(8, 128, W - 16, 28, col::BG);
                tft.setTextSize(2);
                tft.setTextColor(col::WHITE, col::BG);
                tft.setCursor(16, 134);
                tft.print(buf);
                fbLastPrimary_ = irK;
                fbLastPiCenti_ = piCenti;
            }
        } else if (mode == 2) {
            if (fullRedraw || s.bpm != fbLastPrimary_) {
                char bpmBuf[8];
                if (s.bpm > 0) snprintf(bpmBuf, sizeof(bpmBuf), "%3d", s.bpm);
                else           snprintf(bpmBuf, sizeof(bpmBuf), " --");
                tft.fillRect(16, 56, 208, 56, col::BG);
                tft.setTextSize(5);
                tft.setTextColor(col::WHITE, col::BG);
                tft.setCursor(36, 62);
                tft.print(bpmBuf);
                tft.setTextSize(2);
                tft.setTextColor(col::CYAN, col::BG);
                tft.setCursor(148, 86);
                tft.print("BPM");
                fbLastPrimary_ = s.bpm;
            }
            int hrvI = (int)(s.hrvRmssd + 0.5f);
            int spo2I = (int)(s.spo2 + 0.5f);
            int piCenti = (int)(s.pi * 100.0f + 0.5f);
            int driftDeci = (int)roundf(s.cvDrift * 10.0f);
            if (fullRedraw || hrvI != fbLastHrv_ || spo2I != fbLastSpo2_ ||
                piCenti != fbLastPiCenti_ || driftDeci != fbLastDriftDeci_) {
                char line1[32];
                char line2[32];
                snprintf(line1, sizeof(line1), "HRV:%3d O2:%3d%%", hrvI, spo2I);
                snprintf(line2, sizeof(line2), "PI:%.2f DRF:%+.1f", s.pi, s.cvDrift);
                tft.fillRect(8, 126, W - 16, 52, col::BG);
                tft.setTextSize(2);
                tft.setTextColor(col::EMERALD, col::BG);
                tft.setCursor(16, 130);
                tft.print(line1);
                tft.setTextColor(col::AMBER, col::BG);
                tft.setCursor(16, 156);
                tft.print(line2);
                fbLastHrv_ = hrvI;
                fbLastSpo2_ = spo2I;
                fbLastPiCenti_ = piCenti;
                fbLastDriftDeci_ = driftDeci;
            }
        } else if (mode == 3) {
            if (fullRedraw || s.setIndex != fbLastSetIdx_ || exTypeChanged) {
                char setBuf[24];
                snprintf(setBuf, sizeof(setBuf), "SET %d - %s", s.setIndex, exTypeToStr(s.exType));
                tft.fillRect(8, 48, W - 16, 22, col::BG);
                tft.setTextSize(2);
                tft.setTextColor(col::CORAL, col::BG);
                tft.setCursor(20, 50);
                tft.print(setBuf);
                fbLastSetIdx_ = s.setIndex;
            }
            if (fullRedraw || s.tutSec != fbLastPrimary_) {
                char tutBuf[12];
                snprintf(tutBuf, sizeof(tutBuf), "%02d:%02d", s.tutSec / 60, s.tutSec % 60);
                tft.fillRect(24, 82, 192, 48, col::BG);
                tft.setTextSize(4);
                tft.setTextColor(col::WHITE, col::BG);
                tft.setCursor(60, 88);
                tft.print(tutBuf);
                fbLastPrimary_ = s.tutSec;
            }
            if (fullRedraw || s.bpm != fbLastSecondary_ || motionChanged || sqiChanged) {
                tft.fillRect(8, 144, W - 16, 28, col::BG);
                tft.setTextSize(2);
                if (s.bpm == 0 && s.sqi == 0 && !s.motionActive) {
                    tft.setTextColor(col::TEXT_DIM, col::BG);
                    tft.setCursor(32, 148);
                    tft.print("PPG STANDBY");
                } else {
                    char hrBuf[20];
                    snprintf(hrBuf, sizeof(hrBuf), "HR:%d BPM", s.bpm);
                    tft.setTextColor(col::CYAN, col::BG);
                    tft.setCursor(52, 148);
                    tft.print(hrBuf);
                }
                fbLastSecondary_ = s.bpm;
            }
        } else if (mode == 4) {
            if (fullRedraw || s.restSec != fbLastPrimary_) {
                char remBuf[12];
                snprintf(remBuf, sizeof(remBuf), "%3ds", s.restSec);
                uint16_t remCol = (s.restSec <= 10) ? col::EMERALD : col::AMBER;
                tft.fillRect(24, 50, 192, 54, col::BG);
                tft.setTextSize(5);
                tft.setTextColor(remCol, col::BG);
                tft.setCursor(54, 56);
                tft.print(remBuf);
                fbLastPrimary_ = s.restSec;
            }
            int hrrShow = (s.hrr60 != 0) ? s.hrr60 : s.hrr30;
            if (fullRedraw || s.bpm != fbLastSecondary_ || s.restSource != fbLastRestSrc_ ||
                s.cleanPeakHr != fbLastPeak_ || hrrShow != fbLastHrr_) {
                const char* srcLbl = "BASE";
                if (s.restSource == REST_SRC_ML_T30)      srcLbl = "ML30";
                else if (s.restSource == REST_SRC_ML_T60) srcLbl = "ML60";
                else if (s.restSource == REST_SRC_FALLBK) srcLbl = "PHYS";

                char bpmPart[8];
                if (s.bpm > 0) snprintf(bpmPart, sizeof(bpmPart), "%3d", s.bpm);
                else           snprintf(bpmPart, sizeof(bpmPart), " --");

                char hrrPart[8];
                if (hrrShow == 0 && s.restSource == REST_SRC_BASE) {
                    snprintf(hrrPart, sizeof(hrrPart), "--");
                } else {
                    snprintf(hrrPart, sizeof(hrrPart), "%+d", -hrrShow);
                }

                char line1[28];
                char line2[28];
                snprintf(line1, sizeof(line1), "%s BPM  [%s]", bpmPart, srcLbl);
                snprintf(line2, sizeof(line2), "PK:%3d  HRR:%s", s.cleanPeakHr, hrrPart);
                tft.fillRect(8, 118, W - 16, 58, col::BG);
                tft.setTextSize(2);
                tft.setTextColor(col::CYAN, col::BG);
                tft.setCursor(20, 122);
                tft.print(line1);
                tft.setTextColor(col::TEXT_DIM, col::BG);
                tft.setCursor(20, 152);
                tft.print(line2);
                fbLastSecondary_ = s.bpm;
                fbLastRestSrc_ = s.restSource;
                fbLastPeak_ = s.cleanPeakHr;
                fbLastHrr_ = hrrShow;
            }
        }

        // 3. Bottom toast / direct-mode footer (dirty-checked)
        const char* safeToast = (toastMsg != nullptr) ? toastMsg : "";
        if (fullRedraw || strcmp(safeToast, fbLastToast_) != 0) {
            tft.fillRect(0, 194, W, 42, col::BG);
            if (safeToast[0] != '\0') {
                tft.drawRoundRect(8, 198, W - 16, 30, 6, col::CYAN);
                tft.setTextSize(2);
                tft.setTextColor(col::WHITE, col::BG);
                tft.setCursor(16, 205);
                tft.print(safeToast);
            } else {
                tft.setTextSize(1);
                tft.setTextColor(col::TEXT_DIM, col::BG);
                tft.setCursor(44, 210);
                tft.print("DIRECT MODE (LOW RAM)");
            }
            snprintf(fbLastToast_, sizeof(fbLastToast_), "%s", safeToast);
        }
    }

    void render(
        GFXcanvas16& c,
        Adafruit_ST7789& tft,
        const TelemetrySnapshot& s,
        uint8_t bleClients,
        bool sensorOnline,
        const char* toastMsg
    ) {
        c.fillScreen(col::BG);

        if (!sensorOnline) {
            renderSensorError(c, bleClients);
        } else if (s.state == STATE_NONE || (!s.hasFinger && s.state != STATE_EXER)) {
            renderStandbyCalibration(c, s, bleClients);
        } else if (s.state == STATE_RECO) {
            renderRecoveryFace(c, s, bleClients);
        } else if (s.state == STATE_EXER) {
            renderExerciseFace(c, s, bleClients);
        } else {
            renderRestFace(c, s, bleClients);
        }

        // Brief floating toast overlay at bottom when BLE/button command fires
        if (toastMsg != nullptr && toastMsg[0] != '\0') {
            c.fillRoundRect(10, 204, 220, 28, 10, col::CARD_ALT);
            c.drawRoundRect(10, 204, 220, 28, 10, col::CYAN);
            drawCenteredText(c, toastMsg, 120, 223, &FreeMonoBold9pt7b, col::WHITE);
        }

        tft.drawRGBBitmap(0, 0, c.getBuffer(), W, H);
    }

    /*
     * Smooth thick circular arc (0 deg = 12 o'clock, clockwise sweep).
     * Rendered via contiguous radial quads split into filled triangles -> zero gaps.
     */
    static void drawThickArc(
        GFXcanvas16& c,
        int cx, int cy,
        int rOuter,
        int thickness,
        float startDeg,
        float endDeg,
        uint16_t color
    ) {
        if (endDeg <= startDeg || thickness <= 0 || rOuter <= thickness) return;
        const float rOut = (float)rOuter;
        const float rIn  = (float)(rOuter - thickness);
        const float stepDeg = 4.0f;
        const float deg2rad = 0.0174532925f;

        float a0 = startDeg;
        while (a0 < endDeg) {
            float a1 = a0 + stepDeg;
            if (a1 > endDeg) a1 = endDeg;

            float rad0 = (a0 - 90.0f) * deg2rad;
            float rad1 = (a1 - 90.0f) * deg2rad;

            int x0o = cx + (int)roundf(cosf(rad0) * rOut);
            int y0o = cy + (int)roundf(sinf(rad0) * rOut);
            int x0i = cx + (int)roundf(cosf(rad0) * rIn);
            int y0i = cy + (int)roundf(sinf(rad0) * rIn);

            int x1o = cx + (int)roundf(cosf(rad1) * rOut);
            int y1o = cy + (int)roundf(sinf(rad1) * rOut);
            int x1i = cx + (int)roundf(cosf(rad1) * rIn);
            int y1i = cy + (int)roundf(sinf(rad1) * rIn);

            c.fillTriangle(x0o, y0o, x1o, y1o, x0i, y0i, color);
            c.fillTriangle(x1o, y1o, x1i, y1i, x0i, y0i, color);

            a0 = a1;
        }
    }

private:
    static uint16_t sqiColor(int sqi, bool motion) {
        if (motion || sqi < 45) return col::CORAL;
        if (sqi < 72)           return col::AMBER;
        return col::EMERALD;
    }

    static void drawCenteredText(
        GFXcanvas16& c,
        const char* str,
        int cx,
        int baselineY,
        const GFXfont* font,
        uint16_t color
    ) {
        c.setFont(font);
        c.setTextSize(1);
        c.setTextColor(color);
        int16_t x1, y1;
        uint16_t w, h;
        c.getTextBounds(str, 0, 0, &x1, &y1, &w, &h);
        c.setCursor(cx - x1 - (int16_t)(w / 2), baselineY);
        c.print(str);
    }

    static void drawTopStatusBar(
        GFXcanvas16& c,
        const char* stateLabel,
        uint16_t stateCol,
        ExerciseType exType,
        uint8_t bleClients,
        int sqi,
        bool motion
    ) {
        // Left state pill
        c.fillRoundRect(8, 8, 74, 24, 8, stateCol);
        drawCenteredText(c, stateLabel, 45, 25, &FreeMonoBold9pt7b, col::BG);

        // Center exercise badge
        const char* exShort = (exType == EX_PULLUP) ? "PULL" : "PUSH";
        c.fillRoundRect(88, 8, 56, 24, 8, col::CARD_ALT);
        c.drawRoundRect(88, 8, 56, 24, 8, col::BORDER);
        drawCenteredText(c, exShort, 116, 25, &FreeMonoBold9pt7b, col::WHITE);

        // Right BLE client badge + SQI dot
        char bleBuf[12];
        snprintf(bleBuf, sizeof(bleBuf), "B%u/2", (unsigned)bleClients);
        uint16_t bleCol = (bleClients > 0) ? col::BLUE : col::TEXT_DIM;
        c.fillRoundRect(150, 8, 48, 24, 8, col::CARD);
        c.drawRoundRect(150, 8, 48, 24, 8, bleCol);
        drawCenteredText(c, bleBuf, 174, 25, &FreeMonoBold9pt7b, bleCol);

        // SQI indicator pill (centered 6x8 font)
        uint16_t sCol = sqiColor(sqi, motion);
        char sqiBuf[8];
        int sqiLen = snprintf(sqiBuf, sizeof(sqiBuf), "%d", sqi);
        c.fillRoundRect(202, 8, 30, 24, 8, col::CARD);
        c.drawRoundRect(202, 8, 30, 24, 8, sCol);
        c.setFont(nullptr);
        c.setTextSize(1);
        c.setTextColor(sCol);
        c.setCursor(217 - (sqiLen * 3), 16);
        c.print(sqiBuf);
    }

    void renderSensorError(GFXcanvas16& c, uint8_t bleClients) {
        drawTopStatusBar(c, "ERR", col::CORAL, EX_PULLUP, bleClients, 0, true);
        c.fillRoundRect(16, 56, 208, 128, 14, col::CARD);
        c.drawRoundRect(16, 56, 208, 128, 14, col::CORAL);
        drawCenteredText(c, "MAX30102", 120, 96, &FreeSansBold12pt7b, col::CORAL);
        drawCenteredText(c, "OFFLINE", 120, 126, &FreeSansBold12pt7b, col::WHITE);
        drawCenteredText(c, "Check SDA:6 SCL:7", 120, 160, &FreeSans9pt7b, col::TEXT_DIM);
    }

    void renderStandbyCalibration(GFXcanvas16& c, const TelemetrySnapshot& s, uint8_t bleClients) {
        drawTopStatusBar(c, "WAIT", col::TEXT_DIM, s.exType, bleClients, s.sqi, false);

        drawThickArc(c, 120, 96, 40, 6, 0.0f, 360.0f, col::TRACK);
        uint16_t ringCol = (s.rawIr > 10000u) ? col::AMBER : col::CYAN;
        drawThickArc(c, 120, 96, 40, 6, 0.0f, (s.rawIr > 10000u) ? 240.0f : 90.0f, ringCol);
        drawCenteredText(c, "PPG", 120, 102, &FreeSansBold12pt7b, col::WHITE);

        drawCenteredText(c, "PLACE WATCH", 120, 160, &FreeSansBold12pt7b, col::CYAN);
        drawCenteredText(c, "Inner forearm 2-3cm", 120, 182, &FreeSans9pt7b, col::TEXT_DIM);

        // Live wrist-placement calibration bar
        c.fillRoundRect(10, 196, 220, 34, 8, col::CARD);
        c.drawRoundRect(10, 196, 220, 34, 8, col::BORDER);
        char calBuf[40];
        snprintf(calBuf, sizeof(calBuf), "IR:%luk  PI:%.2f%%  R:%.2f", (unsigned long)(s.rawIr / 1000u), s.pi, s.ratioR);
        c.setFont(nullptr);
        c.setTextSize(1);
        c.setTextColor(col::TEXT_DIM);
        c.setCursor(18, 209);
        c.print(calBuf);
    }

    void renderRestFace(GFXcanvas16& c, const TelemetrySnapshot& s, uint8_t bleClients) {
        drawTopStatusBar(c, "REST", col::EMERALD, s.exType, bleClients, s.sqi, s.motionActive);

        // Pulsing heart dot + giant BPM
        uint16_t heartCol = s.beatFlash ? col::CORAL : 0x5000;
        c.fillCircle(30, 78, s.beatFlash ? 9 : 7, heartCol);

        char bpmBuf[8];
        if (s.bpm > 0) snprintf(bpmBuf, sizeof(bpmBuf), "%d", s.bpm);
        else           snprintf(bpmBuf, sizeof(bpmBuf), "--");
        drawCenteredText(c, bpmBuf, 118, 96, &FreeSansBold24pt7b, col::WHITE);

        c.setFont(&FreeSans9pt7b);
        c.setTextColor(col::CYAN);
        c.setCursor(184, 94);
        c.print("BPM");

        // Motion warning badge or live mini PPG waveform strip
        c.fillRoundRect(10, 112, 220, 36, 8, col::CARD);
        if (s.motionActive) {
            c.drawRoundRect(10, 112, 220, 36, 8, col::CORAL);
            drawCenteredText(c, "MOTION - HOLD STILL", 120, 136, &FreeMonoBold9pt7b, col::CORAL);
        } else {
            c.drawRoundRect(10, 112, 220, 36, 8, col::BORDER);
            drawMiniWaveform(c, 16, 116, 208, 28, col::EMERALD);
        }

        // Bottom 3 metric cards: HRV | SpO2 | Calibration (PI / R)
        drawMetricCard(c, 10,  156, 70, 50, "HRV",  s.hrvRmssd, "%.0f", "ms", col::EMERALD);
        drawMetricCard(c, 85,  156, 70, 50, "SpO2", s.spo2,     "%.0f", "%",  col::CYAN);
        drawMetricCard(c, 160, 156, 70, 50, "PI",   s.pi,       "%.2f", "%",  col::AMBER);

        // Bottom calibration & drift telemetry line
        char foot[44];
        snprintf(foot, sizeof(foot), "SQI:%d%%  R:%.2f  DRIFT:%+.1f", s.sqi, s.ratioR, s.cvDrift);
        c.setFont(nullptr);
        c.setTextSize(1);
        c.setTextColor(sqiColor(s.sqi, s.motionActive));
        c.setCursor(18, 218);
        c.print(foot);
    }

    void renderExerciseFace(GFXcanvas16& c, const TelemetrySnapshot& s, uint8_t bleClients) {
        drawTopStatusBar(c, "EXER", col::CORAL, s.exType, bleClients, s.sqi, s.motionActive);

        // Set number header
        char setBuf[24];
        snprintf(setBuf, sizeof(setBuf), "SET %d  -  %s", s.setIndex, exTypeToStr(s.exType));
        drawCenteredText(c, setBuf, 120, 58, &FreeMonoBold9pt7b, col::CORAL);

        // Primary focus during dynamic reps: TUT Timer (MM:SS)
        int mins = s.tutSec / 60;
        int secs = s.tutSec % 60;
        char tutBuf[12];
        snprintf(tutBuf, sizeof(tutBuf), "%02d:%02d", mins, secs);
        c.fillRoundRect(14, 70, 212, 74, 14, col::CARD);
        c.drawRoundRect(14, 70, 212, 74, 14, col::CORAL);
        drawCenteredText(c, tutBuf, 120, 124, &FreeSansBold24pt7b, col::WHITE);

        // Secondary status: PPG standby indicator during active EXER (or live HR if active)
        char hrBuf[28];
        if (s.bpm == 0 && s.sqi == 0 && !s.motionActive) {
            snprintf(hrBuf, sizeof(hrBuf), "PPG STANDBY (SAVE)");
        } else if (s.motionActive) {
            snprintf(hrBuf, sizeof(hrBuf), "HR:%d (MOTION)", s.bpm);
        } else {
            snprintf(hrBuf, sizeof(hrBuf), "HR:%d BPM  SQI:%d", s.bpm, s.sqi);
        }
        uint16_t hrCol = (s.bpm == 0 && s.sqi == 0 && !s.motionActive)
                         ? col::TEXT_DIM
                         : (s.motionActive ? col::AMBER : col::CYAN);
        drawCenteredText(c, hrBuf, 120, 174, &FreeSans9pt7b, hrCol);

        // Prompt (16 chars * 11px = 176px, fits cleanly inside 204px box)
        c.fillRoundRect(18, 192, 204, 34, 10, col::CARD_ALT);
        drawCenteredText(c, "BOOT / R -> REST", 120, 214, &FreeMonoBold9pt7b, col::TEXT_DIM);
    }

    void renderRecoveryFace(GFXcanvas16& c, const TelemetrySnapshot& s, uint8_t bleClients) {
        drawTopStatusBar(c, "RECO", col::AMBER, s.exType, bleClients, s.sqi, s.motionActive);

        // Radial Countdown Ring (270-degree sport gauge: 225 deg -> 495 deg)
        const int cx = 120;
        const int cy = 122;
        const int rOuter = 74;
        const int thick = 11;
        const float startDeg = 225.0f;
        const float spanDeg  = 270.0f;

        drawThickArc(c, cx, cy, rOuter, thick, startDeg, startDeg + spanDeg, col::TRACK);

        float frac = 0.0f;
        if (s.restTotalSec > 0) {
            frac = clampf((float)s.restSec / (float)s.restTotalSec, 0.0f, 1.0f);
        }
        uint16_t arcCol = (s.restSec <= 10) ? col::EMERALD : col::AMBER;
        if (frac > 0.01f) {
            drawThickArc(c, cx, cy, rOuter, thick, startDeg, startDeg + spanDeg * frac, arcCol);
        }

        // Giant centered remaining seconds inside the ring
        char remBuf[12];
        snprintf(remBuf, sizeof(remBuf), "%ds", s.restSec);
        drawCenteredText(c, remBuf, cx, 124, &FreeSansBold24pt7b, col::WHITE);

        // Live BPM + TinyML checkpoint badge inside lower arc opening
        char bpmLine[24];
        if (s.bpm > 0) snprintf(bpmLine, sizeof(bpmLine), "%d BPM", s.bpm);
        else           snprintf(bpmLine, sizeof(bpmLine), "-- BPM");
        drawCenteredText(c, bpmLine, cx, 152, &FreeSansBold12pt7b, col::CYAN);

        const char* srcLabel = "BASE";
        uint16_t srcCol = col::TEXT_DIM;
        if (s.restSource == REST_SRC_ML_T30)      { srcLabel = "ML-T30"; srcCol = col::MAGENTA; }
        else if (s.restSource == REST_SRC_ML_T60) { srcLabel = "ML-T60"; srcCol = col::EMERALD; }
        else if (s.restSource == REST_SRC_FALLBK) { srcLabel = "PHYS";   srcCol = col::AMBER;   }
        drawCenteredText(c, srcLabel, cx, 178, &FreeMonoBold9pt7b, srcCol);

        // Bottom recovery telemetry bar: Peak, HRR30/60, HRV, SpO2 (safe unlocked formatting)
        c.fillRoundRect(8, 198, 224, 34, 8, col::CARD);
        c.drawRoundRect(8, 198, 224, 34, 8, col::BORDER);
        char hrrPart[12];
        char o2Part[12];
        int hrrShow = (s.hrr60 != 0) ? s.hrr60 : s.hrr30;
        if (hrrShow == 0 && s.restSource == REST_SRC_BASE) {
            snprintf(hrrPart, sizeof(hrrPart), "--");
        } else {
            snprintf(hrrPart, sizeof(hrrPart), "%+d", -hrrShow);
        }
        if (s.spo2 >= 1.0f) {
            snprintf(o2Part, sizeof(o2Part), "%.0f%%", s.spo2);
        } else {
            snprintf(o2Part, sizeof(o2Part), "--");
        }
        char recFoot[48];
        snprintf(
            recFoot, sizeof(recFoot),
            "PK:%d HRR:%s HRV:%.0f O2:%s",
            s.cleanPeakHr, hrrPart, s.hrvRmssd, o2Part
        );
        c.setFont(nullptr);
        c.setTextSize(1);
        c.setTextColor(col::TEXT_DIM);
        c.setCursor(16, 211);
        c.print(recFoot);
    }

    static void drawMetricCard(
        GFXcanvas16& c,
        int x, int y, int w, int h,
        const char* label,
        float val,
        const char* fmt,
        const char* unit,
        uint16_t accent
    ) {
        c.fillRoundRect(x, y, w, h, 8, col::CARD);
        c.drawRoundRect(x, y, w, h, 8, col::BORDER);

        // Header row: label left + unit right (prevents overlap with large centered value)
        c.setFont(nullptr);
        c.setTextSize(1);
        c.setTextColor(col::TEXT_DIM);
        c.setCursor(x + 6, y + 6);
        c.print(label);
        int unitW = (int)strlen(unit) * 6;
        c.setCursor(x + w - unitW - 6, y + 6);
        c.print(unit);

        char vBuf[16];
        if (val > 0.01f) {
            if (val >= 10.0f && strcmp(fmt, "%.2f") == 0) {
                snprintf(vBuf, sizeof(vBuf), "%.1f", val);
            } else {
                snprintf(vBuf, sizeof(vBuf), fmt, val);
            }
        } else {
            snprintf(vBuf, sizeof(vBuf), "--");
        }
        drawCenteredText(c, vBuf, x + w / 2, y + 39, &FreeSansBold12pt7b, accent);
    }

    void drawMiniWaveform(GFXcanvas16& c, int x, int y, int w, int h, uint16_t color) const {
        float maxAbs = 25.0f;
        for (int i = 0; i < WAVE_LEN; ++i) {
            float a = fabsf(waveRing_[i]);
            if (a > maxAbs) maxAbs = a;
        }
        int midY = y + h / 2;
        float scale = (float)(h / 2 - 2) / maxAbs;
        float dx = (float)w / (float)(WAVE_LEN - 1);

        int prevX = x;
        int prevY = midY;
        for (int i = 0; i < WAVE_LEN; ++i) {
            int idx = (waveIdx_ + i) % WAVE_LEN;
            int px = x + (int)(i * dx);
            int py = midY - (int)(waveRing_[idx] * scale);
            py = clampi(py, y + 1, y + h - 2);
            if (i > 0) {
                c.drawLine(prevX, prevY, px, py, color);
            }
            prevX = px;
            prevY = py;
        }
    }

    float waveRing_[WAVE_LEN];
    int   waveIdx_;

    // Dirty-checked state for renderFallbackDirect() when GFXcanvas16 alloc fails
    bool         fbInitialized_;
    int          fbLastMode_;
    ExerciseType fbLastExType_;
    uint8_t      fbLastBleClients_;
    int          fbLastSqi_;
    bool         fbLastMotion_;
    int          fbLastPrimary_;
    int          fbLastSecondary_;
    int          fbLastHrv_;
    int          fbLastSpo2_;
    int          fbLastPiCenti_;
    int          fbLastDriftDeci_;
    int          fbLastPeak_;
    int          fbLastHrr_;
    int          fbLastSetIdx_;
    RestSource   fbLastRestSrc_;
    char         fbLastToast_[28];
};

}  // namespace vitalx

#endif  // VITALX_UI_H
