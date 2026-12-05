#ifndef VITALX_STATE_H
#define VITALX_STATE_H

/*
 * ============================================================================
 * VitalX v2.2 Workout State Machine, Checkpoint-Latched Countdown & TinyML
 * ============================================================================
 * Features:
 *   - States: NONE, REST, EXER, RECO
 *   - Exercise modes: PUSHUP ('P'), PULLUP ('U')
 *   - Command handler ('U','P','E','R','S','T') with 350 ms debounce
 *   - Checkpoint-latched monotonic rest countdown (t=0s, t=30s, t=60s)
 *     -> Eliminates 120s pinning and HR-noise backward jumps!
 *   - Real on-chip TinyML inference (`vitalx_predict_t30`, `vitalx_predict_t60`)
 *     with physiological safety guards and fallback.
 *   - Exact 14-field BLE telemetry CSV formatter (< 160 bytes guaranteed).
 * ============================================================================
 */

#include <stdint.h>
#include <stdio.h>
#include <math.h>
#include "vitalx_dsp.h"
#include "vitalx_model_t30.h"
#include "vitalx_model_t60.h"

namespace vitalx {

enum SystemState : uint8_t {
    STATE_NONE = 0,
    STATE_REST = 1,
    STATE_EXER = 2,
    STATE_RECO = 3
};

enum ExerciseType : uint8_t {
    EX_PUSHUP = 0,
    EX_PULLUP = 1
};

enum RestSource : uint8_t {
    REST_SRC_NONE   = 0,
    REST_SRC_BASE   = 1,
    REST_SRC_ML_T30 = 2,
    REST_SRC_ML_T60 = 3,
    REST_SRC_FALLBK = 4
};

struct TelemetrySnapshot {
    int          bpm;
    float        hrvRmssd;
    float        spo2;
    float        pi;
    SystemState  state;
    int          restSec;
    int          restTotalSec;
    ExerciseType exType;
    int          tutSec;
    int          cleanPeakHr;
    int          hrr30;
    int          hrr60;
    float        cvDrift;
    int          sqi;
    int          mlRestSec;
    RestSource   restSource;
    int          setIndex;
    bool         hasFinger;
    bool         motionActive;
    bool         beatFlash;
    float        ratioR;
    float        filtWave;
    uint32_t     rawIr;
};

static inline const char* stateToStr(SystemState st) {
    switch (st) {
        case STATE_REST: return "REST";
        case STATE_EXER: return "EXER";
        case STATE_RECO: return "RECO";
        default:         return "NONE";
    }
}

static inline const char* exTypeToStr(ExerciseType ex) {
    return (ex == EX_PULLUP) ? "PULLUP" : "PUSHUP";
}

class WorkoutStateMachine {
public:
    static constexpr uint32_t CMD_DEBOUNCE_MS   = 350;
    static constexpr int      MIN_REST_SEC      = 45;
    static constexpr int      MAX_REST_SEC      = 180;
    static constexpr int      HR_SAMPLE_WIN_MAX = 16;

    WorkoutStateMachine() {
        resetSession(70.0f);
    }

    void resetSession(float initialHrRest = 70.0f) {
        state_             = STATE_NONE;
        exType_            = EX_PULLUP;
        setIndex_          = 0;
        sessionStartHrRest_ = clampf(initialHrRest, 48.0f, 95.0f);
        currentHrRest_      = sessionStartHrRest_;
        sessionHrAnchored_  = false;
        cvDrift_            = 0.0f;
        lastHrRestUpdateMs_ = 0;
        recoCooldownUntilMs_ = 0;

        exerStartMs_       = 0;
        recoStartMs_       = 0;
        tutSec_            = 0;
        cleanPeakHr_       = 0;
        hrr30_             = 0;
        hrr60_             = 0;
        hrAt30_            = 0.0f;
        hrAt60_            = 0.0f;
        rmssdAt30_         = 0.0f;

        latchedTotalRestSec_   = 0;
        displayedTotalRestSec_ = 0;
        lastSlewMs_            = 0;
        restRemainingSec_      = 0;
        mlRestPredSec_       = 0;
        restSource_          = REST_SRC_NONE;
        ckpt30Done_          = false;
        ckpt60Done_          = false;
        wakeupRequested_     = false;

        lastCmdChar_       = 0;
        lastCmdMs_         = 0;
        toastUntilMs_      = 0;
        toastMsg_[0]       = '\0';

        t30WinCount_       = 0;
        t60WinCount_       = 0;
        lastWinSampleMs_   = 0;
        autoExerHoldMs_    = 0;
    }

    bool consumeWakeupRequest() {
        bool r = wakeupRequested_;
        wakeupRequested_ = false;
        return r;
    }

    const char* getActiveToast(uint32_t nowMs) const {
        return (isBeforeDeadline(nowMs, toastUntilMs_) && toastMsg_[0] != '\0') ? toastMsg_ : nullptr;
    }

    /*
     * Handles BLE & Serial 1-char commands ('U','P','E','R','S','T') with 350 ms debounce.
     * Returns true if command was accepted.
     */
    bool handleCommand(char rawCmd, uint32_t nowMs) {
        char cmd = rawCmd;
        if (cmd >= 'a' && cmd <= 'z') cmd = (char)(cmd - 'a' + 'A');
        if (cmd != 'U' && cmd != 'P' && cmd != 'E' && cmd != 'R' && cmd != 'S' && cmd != 'T') {
            return false;
        }
        if (cmd == lastCmdChar_ && (nowMs - lastCmdMs_ < CMD_DEBOUNCE_MS)) {
            return false;
        }
        lastCmdChar_ = cmd;
        lastCmdMs_ = nowMs;

        switch (cmd) {
            case 'U':
                exType_ = EX_PULLUP;
                setToast("MODE: PULL-UP", nowMs, 1800);
                return true;

            case 'P':
                exType_ = EX_PUSHUP;
                setToast("MODE: PUSH-UP", nowMs, 1800);
                return true;

            case 'E':
                if (state_ == STATE_EXER) return false;
                startExercise(nowMs);
                setToast("SET STARTED", nowMs, 1800);
                return true;

            case 'R':
                if (state_ == STATE_RECO) return false;
                enterRecovery(nowMs);
                setToast("RECOVERY START", nowMs, 1800);
                return true;

            case 'S':
                if (state_ == STATE_RECO) {
                    recoCooldownUntilMs_ = nowMs + 15000u;
                }
                state_ = STATE_REST;
                restRemainingSec_ = 0;
                latchedTotalRestSec_ = 0;
                displayedTotalRestSec_ = 0;
                restSource_ = REST_SRC_NONE;
                setToast("READY / REST", nowMs, 1800);
                return true;

            case 'T':
                // Tare / Session Reset: re-anchors resting baseline & clears CVDrift
                setIndex_ = 0;
                cvDrift_ = 0.0f;
                sessionHrAnchored_ = false;
                lastHrRestUpdateMs_ = 0;
                recoCooldownUntilMs_ = 0;
                if (state_ == STATE_RECO || state_ == STATE_EXER) {
                    state_ = STATE_REST;
                }
                exerStartMs_ = 0;
                recoStartMs_ = 0;
                restRemainingSec_ = 0;
                latchedTotalRestSec_ = 0;
                displayedTotalRestSec_ = 0;
                lastSlewMs_ = 0;
                mlRestPredSec_ = 0;
                tutSec_ = 0;
                cleanPeakHr_ = 0;
                hrr30_ = 0;
                hrr60_ = 0;
                hrAt30_ = 0.0f;
                hrAt60_ = 0.0f;
                rmssdAt30_ = 0.0f;
                restSource_ = REST_SRC_NONE;
                ckpt30Done_ = false;
                ckpt60Done_ = false;
                wakeupRequested_ = false;
                t30WinCount_ = 0;
                t60WinCount_ = 0;
                lastWinSampleMs_ = 0;
                autoExerHoldMs_ = 0;
                setToast("SESSION RESET", nowMs, 2200);
                return true;
        }
        return false;
    }

    // Physical BOOT button single-press cycles REST -> EXER -> RECO -> REST
    void handleBootButton(uint32_t nowMs, bool hasFinger) {
        // Allow finishing an active EXER set even if bar-grip briefly reduced optical contact
        if (!hasFinger && state_ != STATE_EXER) return;
        if (state_ == STATE_REST || state_ == STATE_NONE) {
            handleCommand('E', nowMs);
        } else if (state_ == STATE_EXER) {
            handleCommand('R', nowMs);
        } else if (state_ == STATE_RECO) {
            handleCommand('S', nowMs);
        }
    }

    TelemetrySnapshot update(const DspOutput& dsp, uint32_t nowMs) {
        if (!dsp.hasFinger) {
            // Preserve active EXER set timer against brief bar-grip optical contact loss
            if (state_ == STATE_EXER) {
                uint32_t exerElapsedMs = ((int32_t)(nowMs - exerStartMs_) > 0) ? (nowMs - exerStartMs_) : 0u;
                tutSec_ = (int)(exerElapsedMs / 1000u);
                if (tutSec_ <= 300) {
                    return buildSnapshot(dsp);
                }
            }
            state_ = STATE_NONE;
            restRemainingSec_ = 0;
            autoExerHoldMs_ = 0;
            return buildSnapshot(dsp);
        }

        if (state_ == STATE_NONE) {
            state_ = STATE_REST;
        }

        const bool isClean = (!dsp.motionActive && dsp.sqi >= 50.0f && dsp.bpm >= 42 && dsp.bpm <= 198);

        switch (state_) {
            case STATE_REST: {
                restRemainingSec_ = 0;
                // Update resting HR & CVDrift at 1 Hz (not 50 Hz!) after post-RECO cooldown
                // so residual post-set HR never causes CVDrift to spike +20 BPM in a few seconds.
                bool cooldownOver = !isBeforeDeadline(nowMs, recoCooldownUntilMs_);
                bool tick1Hz = (lastHrRestUpdateMs_ == 0u || (int32_t)(nowMs - lastHrRestUpdateMs_) >= 1000);
                if (isClean && cooldownOver && tick1Hz && dsp.bpm >= 48 && dsp.bpm <= 98) {
                    lastHrRestUpdateMs_ = nowMs;
                    if (!sessionHrAnchored_) {
                        sessionStartHrRest_ = (float)dsp.bpm;
                        currentHrRest_ = (float)dsp.bpm;
                        sessionHrAnchored_ = true;
                    } else {
                        currentHrRest_ = 0.96f * currentHrRest_ + 0.04f * (float)dsp.bpm;
                        cvDrift_ = clampf(currentHrRest_ - sessionStartHrRest_, -5.0f, 35.0f);
                    }
                }
                break;
            }

            case STATE_EXER: {
                restRemainingSec_ = 0;
                uint32_t exerElapsedMs = ((int32_t)(nowMs - exerStartMs_) > 0) ? (nowMs - exerStartMs_) : 0u;
                tutSec_ = (int)(exerElapsedMs / 1000u);
                if (isClean && dsp.bpm > cleanPeakHr_) {
                    cleanPeakHr_ = dsp.bpm;
                }
                break;
            }

            case STATE_RECO: {
                uint32_t elapsedMs = ((int32_t)(nowMs - recoStartMs_) > 0) ? (nowMs - recoStartMs_) : 0u;
                int elapsedSec = (int)(elapsedMs / 1000u);

                // 1. Capture CleanPeak during t = 2..18s (right after 1s wake-up discard settles,
                //    finishes well before the 27..30s T30 window)
                if (elapsedSec >= 2 && elapsedSec <= 18 && isClean) {
                    if (dsp.bpm > cleanPeakHr_) {
                        cleanPeakHr_ = dsp.bpm;
                    }
                }

                // 2. Collect clean HR samples around t = 30s (27..30s) at 4 Hz (250 ms)
                //    so 16 slots span the full 3s window instead of filling in 0.32s @ 50 Hz!
                if (elapsedSec >= 27 && elapsedSec <= 30 && isClean &&
                    t30WinCount_ < HR_SAMPLE_WIN_MAX &&
                    (lastWinSampleMs_ == 0u || (int32_t)(nowMs - lastWinSampleMs_) >= 250)) {
                    t30HrWin_[t30WinCount_++] = (float)dsp.bpm;
                    lastWinSampleMs_ = nowMs;
                }

                // 3. Collect clean HR samples around t = 60s (57..60s) at 4 Hz (250 ms)
                if (elapsedSec >= 57 && elapsedSec <= 60 && isClean &&
                    t60WinCount_ < HR_SAMPLE_WIN_MAX &&
                    (lastWinSampleMs_ == 0u || (int32_t)(nowMs - lastWinSampleMs_) >= 250)) {
                    t60HrWin_[t60WinCount_++] = (float)dsp.bpm;
                    lastWinSampleMs_ = nowMs;
                }

                // 4. Checkpoint T30 (latched ONCE at elapsedSec >= 30)
                if (!ckpt30Done_ && elapsedSec >= 30) {
                    runCheckpointT30(dsp, elapsedSec, nowMs);
                    ckpt30Done_ = true;
                }

                // 5. Checkpoint T60 (latched ONCE at elapsedSec >= 60)
                if (!ckpt60Done_ && elapsedSec >= 60) {
                    runCheckpointT60(dsp, elapsedSec, nowMs);
                    ckpt60Done_ = true;
                }

                // 6. Smoothly glide displayed target toward latched target (<= 3 s/s)
                //    so checkpoint updates (T30/T60) never look like an abrupt glitchy jump.
                if (displayedTotalRestSec_ != latchedTotalRestSec_ &&
                    (lastSlewMs_ == 0u || (int32_t)(nowMs - lastSlewMs_) >= 333)) {
                    lastSlewMs_ = nowMs;
                    if (displayedTotalRestSec_ > latchedTotalRestSec_) {
                        --displayedTotalRestSec_;
                    } else {
                        ++displayedTotalRestSec_;
                    }
                }

                // 7. Strictly monotonic countdown between checkpoints
                int rem = displayedTotalRestSec_ - elapsedSec;
                if (rem < 0) rem = 0;
                restRemainingSec_ = rem;

                if (restRemainingSec_ == 0 && (latchedTotalRestSec_ - elapsedSec) <= 0 && elapsedSec >= 10) {
                    state_ = STATE_REST;
                    recoCooldownUntilMs_ = nowMs + 15000u;
                    restSource_ = REST_SRC_NONE;
                    setToast("READY - NEXT SET", nowMs, 2500);
                }
                break;
            }

            default:
                break;
        }

        return buildSnapshot(dsp);
    }

    /*
     * Formats agreed 14-field BLE telemetry CSV payload (< 160 bytes guaranteed):
     *   BPM,HRV,SpO2,PI,State,RestSec,ExType,TUT,CleanPeak,HRR30,HRR60,CVDrift,SQI,MLRest
     */
    static int formatTelemetryCsv(const TelemetrySnapshot& s, char* buf, size_t maxLen) {
        return snprintf(
            buf, maxLen,
            "%d,%.1f,%.1f,%.2f,%s,%d,%s,%d,%d,%d,%d,%.1f,%d,%d",
            s.bpm,
            s.hrvRmssd,
            s.spo2,
            s.pi,
            stateToStr(s.state),
            s.restSec,
            exTypeToStr(s.exType),
            s.tutSec,
            s.cleanPeakHr,
            s.hrr30,
            s.hrr60,
            s.cvDrift,
            s.sqi,
            s.mlRestSec
        );
    }

    SystemState  getState()  const { return state_; }
    ExerciseType getExType() const { return exType_; }
    int          getSetIndex() const { return setIndex_; }
    float        getHrRest() const { return currentHrRest_; }

private:
    void setToast(const char* msg, uint32_t nowMs, uint32_t durationMs) {
        snprintf(toastMsg_, sizeof(toastMsg_), "%s", msg);
        toastUntilMs_ = nowMs + durationMs;
    }

    void startExercise(uint32_t nowMs) {
        state_ = STATE_EXER;
        exerStartMs_ = nowMs;
        ++setIndex_;
        tutSec_ = 0;
        cleanPeakHr_ = 0;
        hrr30_ = 0;
        hrr60_ = 0;
        mlRestPredSec_ = 0;
        restRemainingSec_ = 0;
        latchedTotalRestSec_ = 0;
        displayedTotalRestSec_ = 0;
        lastSlewMs_ = 0;
        restSource_ = REST_SRC_NONE;
    }

    void enterRecovery(uint32_t nowMs) {
        if (state_ == STATE_EXER) {
            uint32_t exerElapsedMs = ((int32_t)(nowMs - exerStartMs_) > 0) ? (nowMs - exerStartMs_) : 0u;
            tutSec_ = (int)(exerElapsedMs / 1000u);
        } else {
            // Manual jump into RECO without EXER
            if (setIndex_ == 0) setIndex_ = 1;
            if (tutSec_ <= 0) tutSec_ = (exType_ == EX_PULLUP) ? 35 : 40;
        }

        state_ = STATE_RECO;
        recoStartMs_ = nowMs;
        wakeupRequested_ = true;  // tells Core 1 to run DSP 1s discard + pre-seed + slew unclamp

        ckpt30Done_ = false;
        ckpt60Done_ = false;
        t30WinCount_ = 0;
        t60WinCount_ = 0;
        lastWinSampleMs_ = 0;
        hrr30_ = 0;
        hrr60_ = 0;
        hrAt30_ = 0.0f;
        hrAt60_ = 0.0f;
        rmssdAt30_ = 0.0f;
        mlRestPredSec_ = 0;

        // Checkpoint t = 0s: latch initial physiological rest baseline
        int baseSec = (exType_ == EX_PULLUP) ? 95 : 75;
        int tutAdj  = (int)(0.35f * fmaxf(0.0f, (float)tutSec_ - 25.0f));
        int setAdj  = 4 * ((setIndex_ > 1) ? (setIndex_ - 1) : 0);
        int driftAdj = (int)(1.5f * fmaxf(0.0f, cvDrift_));

        latchedTotalRestSec_ = clampi(baseSec + tutAdj + setAdj + driftAdj, MIN_REST_SEC, MAX_REST_SEC);
        displayedTotalRestSec_ = latchedTotalRestSec_;
        lastSlewMs_ = nowMs;
        restRemainingSec_ = latchedTotalRestSec_;
        restSource_ = REST_SRC_BASE;
    }

    static float computeMedian(float* arr, int n) {
        if (n <= 0) return 0.0f;
        for (int i = 1; i < n; ++i) {
            float k = arr[i];
            int j = i - 1;
            while (j >= 0 && arr[j] > k) {
                arr[j + 1] = arr[j];
                --j;
            }
            arr[j + 1] = k;
        }
        return arr[n / 2];
    }

    float fallbackPhysRest(float hrNow, float elapsedSec, float rmssd) const {
        float hrRest = currentHrRest_;
        float hrPeak = fmaxf((float)cleanPeakHr_, hrNow + 5.0f);
        float hrTarget = hrRest + 14.0f;
        if (hrNow <= hrTarget) {
            return clampf(elapsedSec + 10.0f, (float)MIN_REST_SEC, (float)MAX_REST_SEC);
        }
        float tau = 65.0f;
        if (hrPeak > hrNow + 2.0f && hrNow > hrRest + 1.0f) {
            float ratio = (hrPeak - hrRest) / (hrNow - hrRest);
            if (ratio > 1.05f) {
                float obsTau = clampf(elapsedSec / logf(ratio), 25.0f, 160.0f);
                tau = 0.50f * 65.0f + 0.50f * obsTau;
            }
        }
        if (rmssd > 1.0f && rmssd < 25.0f) {
            tau *= 1.0f + ((25.0f - rmssd) / 25.0f) * 0.20f;
        }
        float rem = tau * logf(fmaxf(1.0f, hrNow - hrRest) / fmaxf(1.0f, hrTarget - hrRest));
        return clampf(elapsedSec + rem, (float)MIN_REST_SEC, (float)MAX_REST_SEC);
    }

    void runCheckpointT30(const DspOutput& dsp, int elapsedSec, uint32_t nowMs) {
        hrAt30_ = (t30WinCount_ > 0) ? computeMedian(t30HrWin_, t30WinCount_) : (float)dsp.bpm;
        if (cleanPeakHr_ < 85) {
            cleanPeakHr_ = (hrAt30_ >= 85.0f) ? (int)(hrAt30_ + 18.0f) : (int)(currentHrRest_ + 55.0f);
        }
        if (hrAt30_ < 45.0f) {
            hrAt30_ = (float)cleanPeakHr_ - 18.0f;
        }
        hrr30_ = cleanPeakHr_ - (int)(hrAt30_ + 0.5f);
        rmssdAt30_ = (dsp.rmssdMs >= 3.0f) ? dsp.rmssdMs : 24.0f;

        float hrReservePct = clampf(
            ((float)cleanPeakHr_ - currentHrRest_) / fmaxf(10.0f, 195.0f - currentHrRest_) * 100.0f,
            5.0f, 100.0f
        );

        // Exact 9-feature order matching ml/preprocess.py FEATURES_T30
        float x30[VITALX_T30_N_FEATURES] = {
            (exType_ == EX_PULLUP) ? 1.0f : 0.0f,
            clampf((float)tutSec_, 5.0f, 180.0f),
            clampf((float)setIndex_, 1.0f, 20.0f),
            (float)cleanPeakHr_,
            hrReservePct,
            (float)hrr30_,
            hrAt30_ - currentHrRest_,
            clampf(rmssdAt30_, 3.0f, 150.0f),
            clampf(cvDrift_, -5.0f, 35.0f)
        };

        bool qualityOk = (t30WinCount_ >= 1 || dsp.sqi >= 50.0f);
        float pred = qualityOk ? vitalx_predict_t30(x30) : -1.0f;
        int prevTarget = latchedTotalRestSec_;

        if (pred >= (float)MIN_REST_SEC && pred <= (float)MAX_REST_SEC) {
            mlRestPredSec_ = (int)(pred + 0.5f);
            // Bounded T30 update (+-25s max step) so countdown never shocks the user
            int bounded = clampi(mlRestPredSec_, prevTarget - 25, prevTarget + 25);
            latchedTotalRestSec_ = clampi(bounded, elapsedSec + 10, MAX_REST_SEC);
            restSource_ = REST_SRC_ML_T30;
            int delta = latchedTotalRestSec_ - prevTarget;
            char tbuf[24];
            if (delta != 0) snprintf(tbuf, sizeof(tbuf), "ML-T30 %+ds", delta);
            else            snprintf(tbuf, sizeof(tbuf), "ML-T30 OK");
            setToast(tbuf, nowMs, 2200);
        } else {
            float fb = fallbackPhysRest(hrAt30_, 30.0f, rmssdAt30_);
            int bounded = clampi((int)(fb + 0.5f), prevTarget - 25, prevTarget + 25);
            latchedTotalRestSec_ = clampi(bounded, elapsedSec + 10, MAX_REST_SEC);
            restSource_ = REST_SRC_FALLBK;
            int delta = latchedTotalRestSec_ - prevTarget;
            char tbuf[24];
            if (delta != 0) snprintf(tbuf, sizeof(tbuf), "PHYS-30 %+ds", delta);
            else            snprintf(tbuf, sizeof(tbuf), "PHYS-30 OK");
            setToast(tbuf, nowMs, 2000);
        }
        lastSlewMs_ = nowMs;
    }

    void runCheckpointT60(const DspOutput& dsp, int elapsedSec, uint32_t nowMs) {
        hrAt60_ = (t60WinCount_ > 0) ? computeMedian(t60HrWin_, t60WinCount_) : (float)dsp.bpm;
        if (hrAt60_ < 45.0f) {
            hrAt60_ = fmaxf(currentHrRest_ + 10.0f, hrAt30_ - 12.0f);
        }
        hrr60_ = cleanPeakHr_ - (int)(hrAt60_ + 0.5f);

        float hrReservePct = clampf(
            ((float)cleanPeakHr_ - currentHrRest_) / fmaxf(10.0f, 195.0f - currentHrRest_) * 100.0f,
            5.0f, 100.0f
        );

        // Exact 11-feature order matching ml/preprocess.py FEATURES_T60
        float x60[VITALX_T60_N_FEATURES] = {
            (exType_ == EX_PULLUP) ? 1.0f : 0.0f,
            clampf((float)tutSec_, 5.0f, 180.0f),
            clampf((float)setIndex_, 1.0f, 20.0f),
            (float)cleanPeakHr_,
            hrReservePct,
            (float)hrr30_,
            hrAt30_ - currentHrRest_,
            clampf(rmssdAt30_, 3.0f, 150.0f),
            clampf(cvDrift_, -5.0f, 35.0f),
            (float)hrr60_,
            hrAt60_ - currentHrRest_
        };

        bool qualityOk = (t60WinCount_ >= 1 || dsp.sqi >= 50.0f);
        float pred = qualityOk ? vitalx_predict_t60(x60) : -1.0f;
        int prevTarget = latchedTotalRestSec_;

        if (pred >= (float)MIN_REST_SEC && pred <= (float)MAX_REST_SEC) {
            mlRestPredSec_ = (int)(pred + 0.5f);
            // Bounded T60 final refinement (+-20s max step)
            int bounded = clampi(mlRestPredSec_, prevTarget - 20, prevTarget + 20);
            latchedTotalRestSec_ = clampi(bounded, elapsedSec + 5, MAX_REST_SEC);
            restSource_ = REST_SRC_ML_T60;
            int delta = latchedTotalRestSec_ - prevTarget;
            char tbuf[24];
            if (delta != 0) snprintf(tbuf, sizeof(tbuf), "ML-T60 %+ds", delta);
            else            snprintf(tbuf, sizeof(tbuf), "ML-T60 OK");
            setToast(tbuf, nowMs, 2200);
        } else {
            float fb = fallbackPhysRest(hrAt60_, 60.0f, rmssdAt30_);
            int bounded = clampi((int)(fb + 0.5f), prevTarget - 20, prevTarget + 20);
            latchedTotalRestSec_ = clampi(bounded, elapsedSec + 5, MAX_REST_SEC);
            restSource_ = REST_SRC_FALLBK;
            int delta = latchedTotalRestSec_ - prevTarget;
            char tbuf[24];
            if (delta != 0) snprintf(tbuf, sizeof(tbuf), "PHYS-60 %+ds", delta);
            else            snprintf(tbuf, sizeof(tbuf), "PHYS-60 OK");
            setToast(tbuf, nowMs, 2000);
        }
        lastSlewMs_ = nowMs;
    }

    TelemetrySnapshot buildSnapshot(const DspOutput& dsp) const {
        TelemetrySnapshot s;
        s.bpm          = dsp.bpm;
        s.hrvRmssd     = dsp.rmssdMs;
        s.spo2         = dsp.spo2Pct;
        s.pi           = dsp.piPct;
        s.state        = state_;
        s.restSec      = restRemainingSec_;
        s.restTotalSec = displayedTotalRestSec_;
        s.exType       = exType_;
        s.tutSec       = tutSec_;
        s.cleanPeakHr  = cleanPeakHr_;
        s.hrr30        = hrr30_;
        s.hrr60        = hrr60_;
        s.cvDrift      = cvDrift_;
        s.sqi          = (int)(dsp.sqi + 0.5f);
        s.mlRestSec    = mlRestPredSec_;
        s.restSource   = restSource_;
        s.setIndex     = setIndex_;
        s.hasFinger    = dsp.hasFinger;
        s.motionActive = dsp.motionActive;
        s.beatFlash    = dsp.beatFlash;
        s.ratioR       = dsp.ratioR;
        s.filtWave     = dsp.filtWave;
        s.rawIr        = dsp.rawIr;
        return s;
    }

    SystemState  state_;
    ExerciseType exType_;
    int          setIndex_;

    float    sessionStartHrRest_;
    float    currentHrRest_;
    bool     sessionHrAnchored_;
    float    cvDrift_;
    uint32_t lastHrRestUpdateMs_;
    uint32_t recoCooldownUntilMs_;

    uint32_t exerStartMs_;
    uint32_t recoStartMs_;
    int      tutSec_;
    int      cleanPeakHr_;
    int      hrr30_;
    int      hrr60_;
    float    hrAt30_;
    float    hrAt60_;
    float    rmssdAt30_;

    int        latchedTotalRestSec_;
    int        displayedTotalRestSec_;
    uint32_t   lastSlewMs_;
    int        restRemainingSec_;
    int        mlRestPredSec_;
    RestSource restSource_;
    bool       ckpt30Done_;
    bool       ckpt60Done_;
    bool       wakeupRequested_;

    float t30HrWin_[HR_SAMPLE_WIN_MAX];
    int   t30WinCount_;
    float t60HrWin_[HR_SAMPLE_WIN_MAX];
    int   t60WinCount_;
    uint32_t lastWinSampleMs_;

    char     lastCmdChar_;
    uint32_t lastCmdMs_;
    uint32_t toastUntilMs_;
    char     toastMsg_[28];
    uint32_t autoExerHoldMs_;
};

}  // namespace vitalx

#endif  // VITALX_STATE_H
