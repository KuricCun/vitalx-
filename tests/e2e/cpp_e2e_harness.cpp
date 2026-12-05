#include <Arduino.h>
#include <Adafruit_GFX.h>
#include <Adafruit_ST7789.h>
#include <cassert>
#include <cmath>
#include <cstdio>
#include <cstring>

#include "vitalx_dsp.h"
#include "vitalx_model_t30.h"
#include "vitalx_model_t60.h"
#include "vitalx_state.h"
#include "vitalx_ui.h"

static void synthPpg(float tSec, float bpm, float irDc, float redDc, float piPct, float ratioR, uint32_t& outIr, uint32_t& outRed) {
    const float f = bpm / 60.0f;
    const float pulse = sinf(6.2831853f * f * tSec) + 0.30f * sinf(12.5663706f * f * tSec - 0.8f);
    const float irAcAmp = (piPct / 100.0f) * irDc * 0.5f;
    const float redAcAmp = irAcAmp * (redDc / irDc) * ratioR;
    outIr = (uint32_t)(irDc - irAcAmp * pulse);
    outRed = (uint32_t)(redDc - redAcAmp * pulse);
}

int main() {
    using namespace vitalx;

    // 1. High-DC LED=95, ADC=8192 rest lock (tests DC-normalized acSurge)
    PpgDspEngine dsp;
    WorkoutStateMachine sm;
    DspOutput out = {};
    for (int i = 0; i < 400; ++i) {
        uint32_t ir = 0, red = 0;
        synthPpg((float)i / 50.0f, 72.0f, 180000.0f, 165000.0f, 1.5f, 0.52f, ir, red);
        out = dsp.update(ir, red, (uint32_t)(i * 20));
        sm.update(out, (uint32_t)(i * 20));
    }
    assert(out.hasFinger);
    assert(!out.motionActive);
    assert(out.sqi >= 70.0f);
    assert(out.bpm >= 68 && out.bpm <= 76);
    assert(sm.getState() == STATE_REST);

    // 2. Same-state 'E' and 'R' idempotency + EXER->RECO rmssdFloat_ clear
    assert(sm.handleCommand('E', 8000u));
    assert(sm.getSetIndex() == 1);
    assert(sm.handleCommand('E', 8500u)); // same-state must not increment setIndex
    assert(sm.getSetIndex() == 1);
    assert(sm.handleCommand('R', 40000u));
    dsp.triggerExerToRecoWakeup(40000u);
    DspOutput postWake = dsp.update(92000u, 84000u, 40020u);
    assert(postWake.rmssdMs == 0.0f);

    // 3. C99 models + NaN guard + 14-field CSV < 160B
    float nanVec[9] = { NAN, 35.0f, 1.0f, 155.0f, 70.0f, 20.0f, 65.0f, 22.0f, 1.0f };
    assert(vitalx_predict_t30(nanVec) == -1.0f);
    float valid30[9] = { 1.0f, 35.0f, 2.0f, 156.0f, 72.0f, 22.0f, 66.0f, 22.0f, 2.5f };
    float p30 = vitalx_predict_t30(valid30);
    assert(p30 >= 45.0f && p30 <= 180.0f);

    TelemetrySnapshot snap = sm.update(postWake, 40040u);
    char buf[160];
    int len = WorkoutStateMachine::formatTelemetryCsv(snap, buf, sizeof(buf));
    assert(len > 0 && len < 160);

    // 4. WatchfaceRenderer compile & fallback smoke test
    GFXcanvas16 canvas(240, 240);
    Adafruit_ST7789 tft(nullptr, 9, 10, 11);
    WatchfaceRenderer ui;
    ui.pushWaveSample(snap.filtWave);
    ui.render(canvas, tft, snap, 2, true, "OK");
    ui.renderFallbackDirect(tft, snap, 2, true, "OK");

    // 5. uint32_t millis() wraparound toast test
    assert(isBeforeDeadline(0xFFFFFF00u, 0x00000100u));
    assert(!isBeforeDeadline(0x00000200u, 0x00000100u));

    printf("[PASS] C++11 E2E harness succeeded (BPM=%d, SQI=%.1f, T30=%.2f)\n", out.bpm, out.sqi, p30);
    return 0;
}
