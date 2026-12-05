#ifndef VITALX_DSP_H
#define VITALX_DSP_H

/*
 * ============================================================================
 * VitalX v2.2 Portable C++11 Dual-Wavelength PPG DSP Engine
 * ============================================================================
 * Solves all 4 critical signal-processing failures audited in code_on_dinh1.ino:
 *   1. Arm-swing HR spikes >100 BPM:
 *        Dual-wavelength Red + IR SQI (DC stability, AC surge gate, Red-IR
 *        Pearson correlation >= 0.75, arterial Ratio-of-Ratios R in [0.35, 0.85],
 *        and MOTION_HOLD_MS = 1100 ms artifact holdout).
 *   2. Half-rate locking (e.g. 140 BPM read as 70 BPM) & EXER->RECO wake-up:
 *        YIN CMNDF fundamental pitch estimator on 2.8s (140 samples @ 50 Hz) +
 *        parabolic interpolation + EXER->RECO 1.0s wake-up discard, IIR filter
 *        pre-seeding from settled DC, and 6.5s slew-rate gate unclamp.
 *   3. SpO2 85% lock:
 *        Windowed RMS Ratio-of-Ratios R gated strictly on SQI >= 65, PI >= 0.25%,
 *        corr >= 0.78, and direct first-lock initialization (no 0->85% crawl).
 *   4. RMSSD 170-199 ms spikes:
 *        Malik-20% filter + strict consecutive beat sequence ID guard + SQI gate.
 * ============================================================================
 */

#include <stdint.h>
#include <math.h>
#include <string.h>

namespace vitalx {

static inline float clampf(float v, float lo, float hi) {
    return (v < lo) ? lo : ((v > hi) ? hi : v);
}

static inline int clampi(int v, int lo, int hi) {
    return (v < lo) ? lo : ((v > hi) ? hi : v);
}

static inline bool isBeforeDeadline(uint32_t nowMs, uint32_t deadlineMs) {
    return (deadlineMs != 0u) && ((int32_t)(deadlineMs - nowMs) > 0);
}

struct DspOutput {
    bool     hasFinger;
    bool     motionActive;
    bool     beatFlash;
    bool     spo2Valid;
    int      bpm;
    float    rmssdMs;
    float    spo2Pct;
    float    piPct;
    float    sqi;          // 0..100
    float    redIrCorr;    // -1..1
    float    ratioR;       // arterial ratio-of-ratios
    float    filtWave;     // current bandpass IR sample (for live waveform display)
    int      yinBpm;       // diagnostic YIN fundamental BPM
    float    yinConf;      // 0..1
    uint32_t rawIr;
};

class PpgDspEngine {
public:
    static constexpr float    FS_HZ               = 50.0f;
    static constexpr uint32_t IR_FINGER_THRESH    = 18000;
    static constexpr uint32_t IR_SATURATION_LIMIT = 250000;
    static constexpr uint32_t FINGER_GRACE_MS     = 1500;
    static constexpr uint32_t MOTION_HOLD_MS      = 1100;  // 1000-1200 ms spec
    static constexpr int      SQI_WIN             = 64;    // 1.28 s @ 50 Hz
    static constexpr int      YIN_BUF_LEN         = 140;   // 2.80 s @ 50 Hz
    static constexpr int      YIN_LAG_MIN         = 15;    // 200 BPM
    static constexpr int      YIN_LAG_MAX         = 75;    // 40 BPM
    static constexpr int      IBI_BUF_LEN         = 12;

    PpgDspEngine() {
        fullReset();
    }

    void fullReset() {
        memset(&out_, 0, sizeof(out_));
        filterInitialized_ = false;
        fingerLostStartMs_ = 0;
        motionHoldUntilMs_ = 0;
        slewUnclampUntilMs_ = 0;
        wakeDiscardRemaining_ = 0;

        irDc_ = 0.0f;
        redDc_ = 0.0f;
        prevIrDc_ = 0.0f;
        irHpfW_ = 0.0f;
        redHpfW_ = 0.0f;
        irLpfX1_ = irLpfX2_ = irLpfY1_ = irLpfY2_ = 0.0f;
        redLpfX1_ = redLpfX2_ = redLpfY1_ = redLpfY2_ = 0.0f;

        sqiIdx_ = 0;
        sqiCount_ = 0;
        yinIdx_ = 0;
        yinCount_ = 0;
        sampleCounter_ = 0;

        acRmsBaseline_ = 0.0f;
        waveHist_[0] = waveHist_[1] = waveHist_[2] = 0.0f;
        adaptiveThresh_ = 12.0f;
        lastBeatMs_ = 0;
        lastBeatExactMs_ = -1.0f;
        beatSeqCounter_ = 0;
        ibiCount_ = 0;

        fusedBpmFloat_ = 0.0f;
        lastBpmUpdateMs_ = 0;
        lastCleanBpmMs_ = 0;
        rmssdFloat_ = 0.0f;
        spo2Float_ = 0.0f;
        spo2Locked_ = false;
    }

    /*
     * Called on EXER -> RECO transition:
     *   1. Discard first 1.0 s (50 samples) of wrist-settling transient
     *   2. Mark IIR filters for direct DC pre-seeding on first post-discard sample
     *   3. Unclamp HR slew-rate limiter for 6.5 s so true post-set HR locks immediately
     */
    void triggerExerToRecoWakeup(uint32_t nowMs) {
        wakeDiscardRemaining_ = 50;  // 1.0 s @ 50 Hz
        filterInitialized_ = false;
        slewUnclampUntilMs_ = nowMs + 6500;
        motionHoldUntilMs_ = 0;

        sqiIdx_ = 0;
        sqiCount_ = 0;
        yinIdx_ = 0;
        yinCount_ = 0;
        ibiCount_ = 0;
        beatSeqCounter_ += 10;  // break consecutive-pair continuity across transition
        waveHist_[0] = waveHist_[1] = waveHist_[2] = 0.0f;
        adaptiveThresh_ = 10.0f;
        acRmsBaseline_ = 0.0f;
        lastBeatExactMs_ = -1.0f;

        // Clear stale pre-EXER BPM & RMSSD so wake-up neither flashes old REST values nor biases post-set YIN/ML
        fusedBpmFloat_ = 0.0f;
        lastCleanBpmMs_ = 0;
        out_.bpm = 0;
        out_.yinBpm = 0;
        out_.yinConf = 0.0f;
        rmssdFloat_ = 0.0f;
        out_.rmssdMs = 0.0f;
        fingerLostStartMs_ = 0;
        lastBpmUpdateMs_ = 0;
    }

    const DspOutput& update(uint32_t rawIr, uint32_t rawRed, uint32_t nowMs) {
        out_.beatFlash = false;
        out_.rawIr = rawIr;

        // 1. Finger / wrist contact check with 1500 ms grace period
        if (rawIr < IR_FINGER_THRESH) {
            if (fingerLostStartMs_ == 0) {
                fingerLostStartMs_ = nowMs;
            }
            if (nowMs - fingerLostStartMs_ >= FINGER_GRACE_MS) {
                fullReset();
                out_.rawIr = rawIr;
                return out_;
            }
            filterInitialized_ = false;
            out_.motionActive = true;
            out_.sqi = 0.0f;
            return out_;
        }

        fingerLostStartMs_ = 0;
        out_.hasFinger = true;

        // 2. EXER -> RECO wake-up discard window
        if (wakeDiscardRemaining_ > 0) {
            --wakeDiscardRemaining_;
            out_.motionActive = true;
            out_.sqi = 15.0f;
            out_.filtWave = 0.0f;
            return out_;
        }

        // 3. Pre-seed DC & IIR filter states directly from fresh settled raw values
        float fIr  = (float)rawIr;
        float fRed = (float)rawRed;
        if (!filterInitialized_) {
            irDc_ = fIr;
            redDc_ = fRed;
            prevIrDc_ = fIr;
            // Invert PPG so systolic pulse peak is positive
            float invIr = -fIr;
            float invRed = -fRed;
            irHpfW_ = invIr / (1.0f - 0.94f);
            redHpfW_ = invRed / (1.0f - 0.94f);
            irLpfX1_ = irLpfX2_ = irLpfY1_ = irLpfY2_ = 0.0f;
            redLpfX1_ = redLpfX2_ = redLpfY1_ = redLpfY2_ = 0.0f;
            filterInitialized_ = true;
        }

        // 4. DC trackers
        prevIrDc_ = irDc_;
        irDc_  = 0.97f * irDc_  + 0.03f * fIr;
        redDc_ = 0.97f * redDc_ + 0.03f * fRed;

        // 5. Bandpass filters (0.5 Hz HPF + 4.0 Hz 2nd-order Butterworth LPF @ 50 Hz)
        float irBp  = bandpassIr(fIr);
        float redBp = bandpassRed(fRed);
        out_.filtWave = irBp;

        // Push into SQI & YIN ring buffers
        sqiIrAc_[sqiIdx_]  = irBp;
        sqiRedAc_[sqiIdx_] = redBp;
        sqiIrDc_[sqiIdx_]  = fIr;
        sqiIdx_ = (sqiIdx_ + 1) % SQI_WIN;
        if (sqiCount_ < SQI_WIN) ++sqiCount_;

        yinBuf_[yinIdx_] = irBp;
        yinIdx_ = (yinIdx_ + 1) % YIN_BUF_LEN;
        if (yinCount_ < YIN_BUF_LEN) ++yinCount_;

        ++sampleCounter_;

        // 6. Instantaneous DC-step spike check (catches sharp arm-swing impacts immediately)
        float dcStepPct = (irDc_ > 100.0f) ? (fabsf(fIr - prevIrDc_) / irDc_ * 100.0f) : 100.0f;
        bool saturated = (rawIr >= IR_SATURATION_LIMIT || rawRed >= IR_SATURATION_LIMIT);
        if (dcStepPct > 3.5f || saturated) {
            triggerMotionHold(nowMs);
        }

        // 7. Windowed Dual-Wavelength SQI + SpO2 + PI% (updated every 5 samples = 100 ms)
        if (sqiCount_ >= 32 && (sampleCounter_ % 5 == 0)) {
            evaluateDualWavelengthSqi(nowMs, saturated);
        }

        out_.motionActive = isBeforeDeadline(nowMs, motionHoldUntilMs_);
        if (out_.motionActive && out_.sqi > 25.0f) {
            out_.sqi = 25.0f;
        }

        // 8. YIN CMNDF fundamental pitch/HR estimator (every 10 samples = 200 ms)
        if (yinCount_ >= YIN_BUF_LEN && (sampleCounter_ % 10 == 0)) {
            if (!out_.motionActive && out_.sqi >= 30.0f) {
                computeYinCmndf();
            } else {
                out_.yinConf = 0.0f;
            }
            updateFusedBpm(nowMs);
        }

        // 9. Clean time-domain beat detector + Malik-20% consecutive-pair RMSSD
        waveHist_[0] = waveHist_[1];
        waveHist_[1] = waveHist_[2];
        waveHist_[2] = irBp;

        adaptiveThresh_ *= 0.985f;
        if (adaptiveThresh_ < 3.5f) adaptiveThresh_ = 3.5f;

        if (!out_.motionActive && out_.sqi >= 45.0f) {
            uint32_t expectedIbi = (out_.yinBpm >= 45 && out_.yinConf >= 0.65f)
                                   ? (uint32_t)(60000.0f / (float)out_.yinBpm)
                                   : 550u;
            uint32_t minRefractory = (uint32_t)clampf(0.55f * (float)expectedIbi, 270.0f, 520.0f);

            if ((waveHist_[1] > waveHist_[0]) &&
                (waveHist_[1] >= waveHist_[2]) &&
                (waveHist_[1] > adaptiveThresh_)) {

                // Sub-sample parabolic peak interpolation on hardware 50 Hz sample clock
                float denom = waveHist_[0] - 2.0f * waveHist_[1] + waveHist_[2];
                float subOff = (fabsf(denom) > 1e-4f)
                               ? clampf(0.5f * (waveHist_[0] - waveHist_[2]) / denom, -0.5f, 0.5f)
                               : 0.0f;
                float exactPeakMs = ((float)(sampleCounter_ - 1u) + subOff) * (1000.0f / FS_HZ);
                float exactIbiF   = (lastBeatExactMs_ > 0.0f) ? (exactPeakMs - lastBeatExactMs_) : 9999.0f;

                if (exactIbiF >= (float)minRefractory) {
                    lastBeatExactMs_ = exactPeakMs;
                    lastBeatMs_ = nowMs;
                    adaptiveThresh_ = clampf(waveHist_[1] * 0.55f, 3.5f, 350.0f);

                    if (exactIbiF >= 300.0f && exactIbiF <= 1500.0f) {
                        ++beatSeqCounter_;
                        pushCleanIbi((uint16_t)(exactIbiF + 0.5f), beatSeqCounter_, out_.sqi);
                        computeMalikRmssd();
                        out_.beatFlash = true;
                    } else {
                        // Out-of-range gap breaks consecutive-pair chain
                        beatSeqCounter_ += 10;
                    }
                }
            }
        } else {
            // Motion or low-SQI breaks consecutive-pair chain AND resets lastBeatExactMs_
            // so the first post-motion beat cannot form a bogus cross-motion IBI!
            beatSeqCounter_ += 10;
            lastBeatExactMs_ = -1.0f;
        }

        // Expire stale BPM if no clean lock for > 15 seconds (motion or persistent low-SQI)
        if (lastCleanBpmMs_ > 0 && (nowMs - lastCleanBpmMs_ > 15000u)) {
            fusedBpmFloat_ = 0.0f;
            out_.bpm = 0;
        }

        out_.rmssdMs = rmssdFloat_;
        out_.spo2Pct = spo2Locked_ ? spo2Float_ : 0.0f;
        out_.spo2Valid = spo2Locked_;
        return out_;
    }

private:
    struct IbiSample {
        uint16_t ibiMs;
        uint32_t seqId;
        float    sqi;
    };

    // 2nd-order Butterworth LPF fc = 4.0 Hz @ fs = 50 Hz (LPF_ prefix avoids Arduino <binary.h> B0/B1 macros)
    static constexpr float LPF_B0 =  0.04613180f;
    static constexpr float LPF_B1 =  0.09226360f;
    static constexpr float LPF_B2 =  0.04613180f;
    static constexpr float LPF_A1 = -1.30728503f;
    static constexpr float LPF_A2 =  0.49181224f;

    float bandpassIr(float rawIr) {
        float inv = -rawIr;
        float newW = inv + 0.94f * irHpfW_;
        float hpLim = fmaxf(4000.0f, 0.12f * irDc_);
        float hp = clampf(newW - irHpfW_, -hpLim, hpLim);
        irHpfW_ = newW;

        float y = LPF_B0 * hp + LPF_B1 * irLpfX1_ + LPF_B2 * irLpfX2_ - LPF_A1 * irLpfY1_ - LPF_A2 * irLpfY2_;
        irLpfX2_ = irLpfX1_;
        irLpfX1_ = hp;
        irLpfY2_ = irLpfY1_;
        irLpfY1_ = y;
        return y;
    }

    float bandpassRed(float rawRed) {
        float inv = -rawRed;
        float newW = inv + 0.94f * redHpfW_;
        float hpLim = fmaxf(4000.0f, 0.12f * redDc_);
        float hp = clampf(newW - redHpfW_, -hpLim, hpLim);
        redHpfW_ = newW;

        float y = LPF_B0 * hp + LPF_B1 * redLpfX1_ + LPF_B2 * redLpfX2_ - LPF_A1 * redLpfY1_ - LPF_A2 * redLpfY2_;
        redLpfX2_ = redLpfX1_;
        redLpfX1_ = hp;
        redLpfY2_ = redLpfY1_;
        redLpfY1_ = y;
        return y;
    }

    void triggerMotionHold(uint32_t nowMs) {
        uint32_t target = nowMs + MOTION_HOLD_MS;
        if (motionHoldUntilMs_ == 0u || (int32_t)(target - motionHoldUntilMs_) > 0) {
            motionHoldUntilMs_ = target;
        }
    }

    void evaluateDualWavelengthSqi(uint32_t nowMs, bool saturated) {
        int n = sqiCount_;
        float sumIr = 0.0f, sumRed = 0.0f;
        float dcMin = 1e9f, dcMax = -1e9f, dcSum = 0.0f;

        for (int i = 0; i < n; ++i) {
            sumIr  += sqiIrAc_[i];
            sumRed += sqiRedAc_[i];
            float d = sqiIrDc_[i];
            if (d < dcMin) dcMin = d;
            if (d > dcMax) dcMax = d;
            dcSum += d;
        }
        float meanIr  = sumIr  / (float)n;
        float meanRed = sumRed / (float)n;
        float dcMean  = dcSum  / (float)n;

        float varIr = 0.0f, varRed = 0.0f, cov = 0.0f;
        for (int i = 0; i < n; ++i) {
            float di = sqiIrAc_[i]  - meanIr;
            float dr = sqiRedAc_[i] - meanRed;
            varIr  += di * di;
            varRed += dr * dr;
            cov    += di * dr;
        }

        float irAcRms  = sqrtf(varIr  / (float)n);
        float redAcRms = sqrtf(varRed / (float)n);

        // Pearson correlation between Red & IR AC waveforms
        float denom = sqrtf(varIr * varRed);
        float corr = (denom > 1e-4f) ? clampf(cov / denom, -1.0f, 1.0f) : 0.0f;
        out_.redIrCorr = corr;

        // Perfusion Index (peak-to-peak approx = 2*sqrt(2)*RMS), bounded against motion spikes
        float piPct = (irDc_ > 1000.0f) ? clampf(2.828427f * irAcRms / irDc_ * 100.0f, 0.0f, 20.0f) : 0.0f;
        if (!saturated) {
            out_.piPct = (out_.piPct <= 0.001f) ? piPct : (0.80f * out_.piPct + 0.20f * piPct);
        }

        // Arterial Ratio-of-Ratios R = (AC_red / DC_red) / (AC_ir / DC_ir)
        float ratioR = 0.0f;
        if (irAcRms > 1.5f && irDc_ > 1000.0f && redDc_ > 1000.0f) {
            ratioR = (redAcRms / redDc_) / (irAcRms / irDc_);
        }
        out_.ratioR = ratioR;

        // DC stability metric (% peak-to-peak excursion over 1.28 s window)
        float dcRangePct = (dcMean > 1000.0f) ? ((dcMax - dcMin) / dcMean * 100.0f) : 100.0f;

        // AC surge detection against adaptive quiet baseline (normalized to irDc_ for LED=95, ADC=8192)
        float piCap = clampf(piPct, 0.0f, 5.0f);
        float safeIrDc = fmaxf(irDc_, 1000.0f);
        bool poorCorr     = (corr < 0.75f);
        bool arterialROk  = (ratioR >= 0.35f && ratioR <= 0.85f);
        bool acSurge = false;
        if (acRmsBaseline_ < 1.0f) {
            if (irAcRms > 0.018f * safeIrDc) {
                acSurge = true;
            } else if (dcRangePct < fmaxf(2.0f, 1.20f * piCap) && irAcRms > 2.0f &&
                       ((piPct < 5.0f && corr >= 0.75f && arterialROk) ||
                        (piPct < 0.80f && out_.yinConf >= 0.65f))) {
                acRmsBaseline_ = irAcRms;
            }
        } else {
            float surgeFloor = fmaxf(0.015f * irDc_, 15.0f);
            if (irAcRms > fmaxf(3.0f * acRmsBaseline_, surgeFloor)) {
                acSurge = true;
            } else if (dcRangePct < fmaxf(1.8f, 1.20f * piCap) &&
                       ((corr >= 0.75f && arterialROk) ||
                        (piPct < 0.80f && out_.yinConf >= 0.65f))) {
                acRmsBaseline_ = 0.94f * acRmsBaseline_ + 0.06f * irAcRms;
            }
        }

        // Motion artifact gate:
        //   - DC instability (> max(2.5%, 1.25 * capped PI%) drift in 1.28 s)
        //   - AC surge (> max(3x baseline, 1.5% DC))
        //   - High-energy common-mode / poor Red-IR correlation: gated strictly on
        //     elevated AC energy (PI > 0.80% & irAcRms > 45) so still inner-forearm
        //     PPG with weak 660 nm Red SNR never locks SQI at 25!
        bool dcUnstable         = (dcRangePct > fmaxf(2.5f, 1.25f * piCap));
        bool highAcEnergy       = (piPct > 0.80f && irAcRms > 45.0f);
        bool commonModeMa       = (highAcEnergy && !arterialROk);
        bool highEnergyPoorCorr = (highAcEnergy && poorCorr);

        if (saturated || dcUnstable || acSurge || commonModeMa || highEnergyPoorCorr) {
            triggerMotionHold(nowMs);
        }

        // Wrist-calibrated Composite SQI score (0..100)
        // Subtract expected arterial pulse excursion (0.90 * piCap) so strong healthy
        // pulses (PI = 1.4%..4.2%) are not penalized as DC baseline drift.
        float dcDriftExcursion = fmaxf(0.0f, dcRangePct - 0.90f * piCap);
        float sDc   = clampf(1.0f - (dcDriftExcursion / 2.2f), 0.0f, 1.0f) * 35.0f;
        float sPi   = clampf((piPct - 0.02f) / 0.18f, 0.0f, 1.0f) * 25.0f;
        float sYin  = clampf((out_.yinConf - 0.35f) / 0.50f, 0.0f, 1.0f) * 25.0f;
        float sDual = 0.0f;
        if (corr >= 0.72f && arterialROk) {
            sDual = 15.0f;
        } else if (corr >= 0.45f && ratioR >= 0.20f && ratioR <= 1.05f) {
            sDual = 8.0f;
        }
        float sqiNow = sDc + sPi + sYin + sDual;
        if (saturated || acSurge) sqiNow *= 0.25f;
        out_.sqi = clampf(sqiNow, 0.0f, 100.0f);

        // Strictly gated SpO2 update (eliminates 85% lock)
        if (!saturated &&
            !isBeforeDeadline(nowMs, motionHoldUntilMs_) &&
            out_.sqi >= 65.0f &&
            piPct >= 0.25f &&
            corr >= 0.78f &&
            ratioR >= 0.35f && ratioR <= 1.15f) {
            // Maxim empirical quadratic calibration for MAX30102
            float rawSpo2 = -45.060f * ratioR * ratioR + 30.354f * ratioR + 94.845f;
            rawSpo2 = clampf(rawSpo2, 85.0f, 100.0f);
            if (!spo2Locked_) {
                spo2Float_ = rawSpo2;
                spo2Locked_ = true;
            } else {
                spo2Float_ = 0.85f * spo2Float_ + 0.15f * rawSpo2;
            }
        }
    }

    void computeYinCmndf() {
        // Linearize latest YIN_BUF_LEN samples oldest -> newest
        float x[YIN_BUF_LEN];
        for (int i = 0; i < YIN_BUF_LEN; ++i) {
            int idx = (yinIdx_ + i) % YIN_BUF_LEN;
            x[i] = yinBuf_[idx];
        }

        const int W = YIN_BUF_LEN - YIN_LAG_MAX;  // 65 samples = 1.3 s correlation window
        float d[YIN_LAG_MAX + 1];
        float cmndf[YIN_LAG_MAX + 1];
        d[0] = 0.0f;
        cmndf[0] = 1.0f;

        float runningSum = 0.0f;
        for (int tau = 1; tau <= YIN_LAG_MAX; ++tau) {
            float sumSq = 0.0f;
            for (int j = 0; j < W; ++j) {
                float diff = x[j] - x[j + tau];
                sumSq += diff * diff;
            }
            d[tau] = sumSq;
            runningSum += sumSq;
            cmndf[tau] = (runningSum > 1e-6f) ? (sumSq * (float)tau / runningSum) : 1.0f;
        }

        // First-minimum-below-threshold search prevents half-rate (2T) subharmonic locking!
        // Raised to 0.32f for low-PI (0.08..0.15%) forearm PPG so fundamental is caught
        // before the global-min fallback can jump to the 2T subharmonic.
        const float YIN_THRESH = 0.32f;
        int bestTau = -1;
        for (int tau = YIN_LAG_MIN; tau <= YIN_LAG_MAX; ++tau) {
            if (cmndf[tau] < YIN_THRESH) {
                while (tau + 1 <= YIN_LAG_MAX && cmndf[tau + 1] < cmndf[tau]) {
                    ++tau;
                }
                bestTau = tau;
                break;
            }
        }

        // Fallback to global minimum in physiological band if clear enough
        if (bestTau < 0) {
            float minVal = 1.0f;
            for (int tau = YIN_LAG_MIN; tau <= YIN_LAG_MAX; ++tau) {
                if (cmndf[tau] < minVal) {
                    minVal = cmndf[tau];
                    bestTau = tau;
                }
            }
            if (minVal > 0.45f) {
                out_.yinConf = 0.0f;
                return;
            }
            // Octave-up subharmonic guard: if bestTau/2 is also a clear dip, prefer fundamental!
            if (bestTau >= 2 * YIN_LAG_MIN) {
                int halfCenter = bestTau / 2;
                int halfBest = halfCenter;
                float halfMin = cmndf[halfCenter];
                for (int t = halfCenter - 2; t <= halfCenter + 2; ++t) {
                    if (t >= YIN_LAG_MIN && t <= YIN_LAG_MAX && cmndf[t] < halfMin) {
                        halfMin = cmndf[t];
                        halfBest = t;
                    }
                }
                if (halfMin < 0.42f && halfMin <= minVal + 0.14f) {
                    bestTau = halfBest;
                }
            }
        }

        // Parabolic interpolation around bestTau for sub-sample precision
        float tauRefined = (float)bestTau;
        if (bestTau > YIN_LAG_MIN && bestTau < YIN_LAG_MAX) {
            float y0 = cmndf[bestTau - 1];
            float y1 = cmndf[bestTau];
            float y2 = cmndf[bestTau + 1];
            float denom = (y0 - 2.0f * y1 + y2);
            if (fabsf(denom) > 1e-6f) {
                float delta = clampf(0.5f * (y0 - y2) / denom, -0.5f, 0.5f);
                tauRefined += delta;
            }
        }

        float bpm = 60.0f * FS_HZ / tauRefined;
        if (bpm >= 40.0f && bpm <= 200.0f) {
            out_.yinBpm  = (int)(bpm + 0.5f);
            out_.yinConf = clampf(1.0f - cmndf[bestTau], 0.0f, 1.0f);
        } else {
            out_.yinConf = 0.0f;
        }
    }

    void pushCleanIbi(uint16_t ibiMs, uint32_t seqId, float sqi) {
        if (ibiCount_ < IBI_BUF_LEN) {
            ibiBuf_[ibiCount_++] = { ibiMs, seqId, sqi };
        } else {
            for (int i = 0; i < IBI_BUF_LEN - 1; ++i) {
                ibiBuf_[i] = ibiBuf_[i + 1];
            }
            ibiBuf_[IBI_BUF_LEN - 1] = { ibiMs, seqId, sqi };
        }
    }

    float computeMedianIbiBpm() const {
        if (ibiCount_ < 3) return 0.0f;
        uint16_t tmp[IBI_BUF_LEN];
        for (int i = 0; i < ibiCount_; ++i) tmp[i] = ibiBuf_[i].ibiMs;
        // Insertion sort small buffer
        for (int i = 1; i < ibiCount_; ++i) {
            uint16_t key = tmp[i];
            int j = i - 1;
            while (j >= 0 && tmp[j] > key) {
                tmp[j + 1] = tmp[j];
                --j;
            }
            tmp[j + 1] = key;
        }
        float medIbi = (float)tmp[ibiCount_ / 2];
        return (medIbi >= 300.0f) ? (60000.0f / medIbi) : 0.0f;
    }

    void computeMalikRmssd() {
        if (ibiCount_ < 5) return;
        float sumSqDiff = 0.0f;
        int validPairs = 0;

        for (int i = 1; i < ibiCount_; ++i) {
            // 1. Consecutive-pair guard: strictly adjacent heartbeats only
            if (ibiBuf_[i].seqId != ibiBuf_[i - 1].seqId + 1) continue;
            // 2. SQI guard on both beats
            if (ibiBuf_[i].sqi < 60.0f || ibiBuf_[i - 1].sqi < 60.0f) continue;

            float prev = (float)ibiBuf_[i - 1].ibiMs;
            float curr = (float)ibiBuf_[i].ibiMs;
            float diff = curr - prev;

            // 3. Malik 20% ectopic/artifact rejection filter
            if (fabsf(diff) > 0.20f * prev) continue;

            sumSqDiff += diff * diff;
            ++validPairs;
        }

        if (validPairs >= 4) {
            float rawRmssd = sqrtf(sumSqDiff / (float)validPairs);
            rawRmssd = clampf(rawRmssd, 3.0f, 150.0f);
            if (rmssdFloat_ <= 0.1f) {
                rmssdFloat_ = rawRmssd;
            } else {
                rmssdFloat_ = 0.78f * rmssdFloat_ + 0.22f * rawRmssd;
            }
        }
    }

    void updateFusedBpm(uint32_t nowMs) {
        if (out_.motionActive || out_.sqi < 35.0f) {
            return;  // Hold clean BPM during motion artifact
        }

        float ibiBpm = computeMedianIbiBpm();
        float candBpm = 0.0f;

        if (out_.yinConf >= 0.65f && out_.yinBpm >= 42 && out_.yinBpm <= 198) {
            if (ibiBpm > 0.0f) {
                // Half-rate lock guard: if time-domain IBI is ~0.5x YIN fundamental, trust YIN
                if (ibiBpm < 0.62f * (float)out_.yinBpm) {
                    candBpm = (float)out_.yinBpm;
                    ibiCount_ = 0;
                    adaptiveThresh_ = fmaxf(3.5f, adaptiveThresh_ * 0.65f);
                } else if (fabsf(ibiBpm - (float)out_.yinBpm) <= 12.0f) {
                    candBpm = 0.65f * (float)out_.yinBpm + 0.35f * ibiBpm;
                } else {
                    candBpm = (float)out_.yinBpm;
                }
            } else {
                candBpm = (float)out_.yinBpm;
            }
        } else if (ibiBpm >= 42.0f && ibiBpm <= 195.0f && out_.sqi >= 55.0f) {
            candBpm = ibiBpm;
        } else {
            return;
        }

        bool slewUnclamped = isBeforeDeadline(nowMs, slewUnclampUntilMs_);
        if (fusedBpmFloat_ < 35.0f || slewUnclamped) {
            fusedBpmFloat_ = (fusedBpmFloat_ < 35.0f) ? candBpm : (0.55f * candBpm + 0.45f * fusedBpmFloat_);
        } else {
            float dtSec = (lastBpmUpdateMs_ > 0) ? clampf((nowMs - lastBpmUpdateMs_) / 1000.0f, 0.1f, 2.0f) : 0.2f;
            float maxDelta = 10.0f * dtSec;  // max +-10 BPM/s in steady state
            float delta = clampf(candBpm - fusedBpmFloat_, -maxDelta, maxDelta);
            fusedBpmFloat_ = clampf(fusedBpmFloat_ + 0.45f * delta, 40.0f, 200.0f);
        }

        lastBpmUpdateMs_ = nowMs;
        lastCleanBpmMs_ = nowMs;
        out_.bpm = (int)(fusedBpmFloat_ + 0.5f);
    }

    DspOutput out_;
    bool      filterInitialized_;
    uint32_t  fingerLostStartMs_;
    uint32_t  motionHoldUntilMs_;
    uint32_t  slewUnclampUntilMs_;
    int       wakeDiscardRemaining_;

    float irDc_, redDc_, prevIrDc_;
    float irHpfW_, redHpfW_;
    float irLpfX1_, irLpfX2_, irLpfY1_, irLpfY2_;
    float redLpfX1_, redLpfX2_, redLpfY1_, redLpfY2_;

    float sqiIrAc_[SQI_WIN];
    float sqiRedAc_[SQI_WIN];
    float sqiIrDc_[SQI_WIN];
    int   sqiIdx_;
    int   sqiCount_;

    float yinBuf_[YIN_BUF_LEN];
    int   yinIdx_;
    int   yinCount_;
    uint32_t sampleCounter_;

    float    acRmsBaseline_;
    float    waveHist_[3];
    float    adaptiveThresh_;
    uint32_t lastBeatMs_;
    float    lastBeatExactMs_;
    uint32_t beatSeqCounter_;

    IbiSample ibiBuf_[IBI_BUF_LEN];
    int       ibiCount_;

    float    fusedBpmFloat_;
    uint32_t lastBpmUpdateMs_;
    uint32_t lastCleanBpmMs_;
    float    rmssdFloat_;
    float    spo2Float_;
    bool     spo2Locked_;
};

}  // namespace vitalx

#endif  // VITALX_DSP_H
