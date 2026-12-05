/**
 * VitalX v2.2 Shared Telemetry Parser, Set Aggregator, CSV Exporter & Replay Generator
 * Pure ES module (works identically in browser and Node.js unit tests).
 */

export const BLE_CONFIG = Object.freeze({
  deviceName: 'VITALX_Watch',
  serviceUuid: '4fafc201-1fb5-459e-8fcc-c5c9c331914b',
  telemetryUuid: 'beb5483e-36e1-4688-b7f5-ea07361b26a8',
  controlUuid: '1c95d5e3-d8f7-413a-bf3d-7a2e5d7be87e',
  validCommands: ['U', 'P', 'E', 'R', 'S', 'T'],
});

export const TELEMETRY_FIELDS = Object.freeze([
  'BPM', 'HRV', 'SpO2', 'PI', 'State', 'RestSec',
  'ExType', 'TUT', 'CleanPeak', 'HRR30', 'HRR60',
  'CVDrift', 'SQI', 'MLRest',
]);

/**
 * Parse a 14-field (or backwards-compatible 12-field) VitalX CSV telemetry line.
 * Returns null for comments, headers, or malformed lines.
 */
export function parseTelemetryLine(rawLine, timestampMs = Date.now()) {
  if (typeof rawLine !== 'string') return null;
  const trimmed = rawLine.trim();
  if (!trimmed || trimmed.startsWith('#')) return null;

  const parts = trimmed.split(',').map((s) => s.trim());
  if (parts.length < 12) return null;

  const stateRaw = (parts[4] || '').toUpperCase();
  if (!['NONE', 'REST', 'EXER', 'RECO'].includes(stateRaw)) return null;

  const strictNum = (idx) => {
    if (idx >= parts.length || parts[idx] === '') return null;
    const v = Number(parts[idx]);
    return Number.isFinite(v) ? v : null;
  };

  const bpmRaw = strictNum(0);
  const hrvRaw = strictNum(1);
  const spo2Raw = strictNum(2);
  const piRaw = strictNum(3);
  const restRaw = strictNum(5);
  const tutRaw = strictNum(7);
  if (bpmRaw === null || hrvRaw === null || spo2Raw === null || piRaw === null || restRaw === null || tutRaw === null) {
    return null;
  }

  const num = (idx, fallback = 0) => {
    const v = strictNum(idx);
    return v !== null ? v : fallback;
  };

  const exRaw = (parts[6] || 'PULLUP').toUpperCase();
  const exType = (exRaw === 'PUSHUP' || exRaw === 'PUSH' || exRaw === '0') ? 'PUSHUP' : 'PULLUP';

  return {
    ts: timestampMs,
    bpm: Math.round(bpmRaw),
    hrv: Number(hrvRaw.toFixed(1)),
    spo2: Number(spo2Raw.toFixed(1)),
    pi: Number(piRaw.toFixed(2)),
    state: stateRaw,
    restSec: Math.max(0, Math.round(restRaw)),
    exType,
    tut: Math.max(0, Math.round(tutRaw)),
    cleanPeak: Math.max(0, Math.round(num(8, 0))),
    hrr30: Math.round(num(9, 0)),
    hrr60: Math.round(num(10, 0)),
    cvDrift: Number(num(11, 0).toFixed(1)),
    sqi: parts.length >= 13 ? Math.max(0, Math.min(100, Math.round(num(12, 0)))) : 80,
    mlRest: parts.length >= 14 ? Math.max(0, Math.round(num(13, 0))) : 0,
  };
}

/**
 * Parse an uploaded CSV file (either raw 12/14-field watch CSV or exported
 * telemetry CSV with `timestamp_iso,elapsed_s,...` prefix) into replay frames.
 */
export function parseCsvReplayText(text) {
  if (typeof text !== 'string') return [];
  const frames = [];
  const lines = text.split(/\r?\n/);
  let fallbackSec = 0;

  for (const ln of lines) {
    const trimmed = ln.trim();
    if (!trimmed || trimmed.startsWith('#')) continue;
    const cols = trimmed.split(',').map((s) => s.trim());
    let candidate = trimmed;
    let tsMs = fallbackSec * 1000;

    // Detect exported stream CSV format: timestamp_iso, elapsed_s, BPM, HRV, ...
    if (cols.length >= 14 && cols[0].includes('T') && Number.isFinite(Number(cols[1]))) {
      const payload = cols.slice(2, Math.min(cols.length, 16));
      // Strip trailing `source` column ('ble'/'serial'/'replay') or empty trailing cell on 12/13-field stream CSVs
      while (payload.length > 12) {
        const last = payload[payload.length - 1];
        if (last === '' || !Number.isFinite(Number(last))) {
          payload.pop();
        } else {
          break;
        }
      }
      candidate = payload.join(',');
      tsMs = Math.max(0, Math.round(Number(cols[1]) * 1000));
    }

    const pkt = parseTelemetryLine(candidate, tsMs);
    if (pkt) {
      frames.push({ ...pkt, source: 'replay' });
      fallbackSec += 0.5;
    }
  }
  return frames;
}

/**
 * Evaluate wrist placement & signal quality coaching message from live packet.
 */
export function diagnoseSignalQuality(pkt) {
  if (pkt && pkt.state === 'EXER' && pkt.bpm === 0 && pkt.sqi === 0) {
    return { level: 'idle', badge: 'PPG STANDBY', hint: 'MAX30102 shutDown() active during set to save 500 mAh LiPo & eliminate motion noise.' };
  }
  if (!pkt || pkt.state === 'NONE' || (pkt.bpm === 0 && pkt.pi < 0.05)) {
    return { level: 'idle', badge: 'NO CONTACT', hint: 'Wear snug on inner forearm (2–3 cm above wrist crease).' };
  }
  if (pkt.sqi < 40) {
    return { level: 'danger', badge: 'MOTION / LOW SQI', hint: 'Hold wrist steady during rest; avoid gripping bar during RECO.' };
  }
  if (pkt.pi < 0.25) {
    return { level: 'warn', badge: 'LOW PERFUSION', hint: 'Slightly tighten strap or warm wrist for stronger PPG signal.' };
  }
  if (pkt.sqi < 70) {
    return { level: 'warn', badge: 'FAIR LOCK', hint: 'Signal stabilizing — keep forearm relaxed for clean HRR & HRV.' };
  }
  return { level: 'good', badge: 'OPTIMAL LOCK', hint: 'Clean dual-wavelength arterial lock (HR, HRV, SpO2 valid).' };
}

/**
 * Compute rep retention % relative to Set 1 of the same exercise.
 */
export function computeRepRetentionPct(repsDone, set1Reps) {
  if (!Number.isFinite(repsDone) || !Number.isFinite(set1Reps) || set1Reps <= 0) return 100.0;
  return Number(Math.max(10, Math.min(130, (repsDone / set1Reps) * 100)).toFixed(1));
}

/**
 * Format local calendar date as YYYY-MM-DD (avoids UTC midnight day-split in UTC+7).
 */
export function formatLocalDate(date = new Date()) {
  const d = date instanceof Date ? date : new Date(date);
  const y = d.getFullYear();
  const m = String(d.getMonth() + 1).padStart(2, '0');
  const day = String(d.getDate()).padStart(2, '0');
  return `${y}-${m}-${day}`;
}

/**
 * Create pure set-tagging state machine state.
 */
export function createSetTaggingState() {
  return {
    activeReco: null,         // Ongoing RECO (accumulates rest across RECO -> REST until next EXER)
    lastCompletedReco: null,  // Finalized Set k recovery + restGivenSec awaiting Set k+1 outcome
    set1RepsByEx: {},         // { PULLUP?: number, PUSHUP?: number }
    hrRestEst: 68,
    prevState: 'NONE',
    prevRestSec: 0,
    prevMlRest: 0,
  };
}

/**
 * Reset pure set-tagging state machine (used on Replay start and watch 'T' reset).
 * Pass { keepSet1Baselines: true } to preserve user-entered Set 1 rep baselines
 * (used when scrubbing/restarting Replay so rep_retention_pct is not corrupted).
 */
export function resetSetTaggingState(tagState, { keepSet1Baselines = false } = {}) {
  tagState.activeReco = null;
  tagState.lastCompletedReco = null;
  if (!keepSet1Baselines) tagState.set1RepsByEx = {};
  tagState.hrRestEst = 68;
  tagState.prevState = 'NONE';
  tagState.prevRestSec = 0;
  tagState.prevMlRest = 0;
  return tagState;
}

/**
 * Advance the set-tagging state machine by one telemetry packet.
 * Returns { events: string[], restDisplaySec: number | null }.
 */
export function stepSetTagging(tagState, pkt) {
  const events = [];
  if (!pkt) return { events, restDisplaySec: null };

  // Track resting HR EMA for empirical t_phys_sec
  if (pkt.state === 'REST' && pkt.sqi >= 70 && pkt.bpm >= 48 && pkt.bpm <= 95) {
    tagState.hrRestEst = 0.96 * tagState.hrRestEst + 0.04 * pkt.bpm;
  }

  const promoteActiveReco = (nextExType) => {
    if (!tagState.activeReco) return;
    const elapsed = Math.max(0, Math.round((pkt.ts - tagState.activeReco.startTs) / 1000));
    tagState.activeReco.restGivenSec = Math.max(tagState.activeReco.restGivenSec, elapsed);
    if (tagState.activeReco.cleanPeak >= 85) {
      if (tagState.activeReco.exType === nextExType) {
        tagState.lastCompletedReco = { ...tagState.activeReco, logged: false };
      } else {
        tagState.lastCompletedReco = null;
        events.push('exerciseSwitched');
      }
    }
    tagState.activeReco = null;
  };

  if (pkt.state !== tagState.prevState) {
    if (pkt.state === 'EXER') {
      events.push('exerStart');
      promoteActiveReco(pkt.exType);
      if (tagState.lastCompletedReco && tagState.lastCompletedReco.exType !== pkt.exType) {
        tagState.lastCompletedReco = null;
        if (!events.includes('exerciseSwitched')) events.push('exerciseSwitched');
      }
    } else if (
      pkt.state === 'RECO' &&
      tagState.prevState === 'NONE' &&
      tagState.activeReco &&
      tagState.activeReco.exType === pkt.exType
    ) {
      // Brief contact dropout mid-recovery (RECO -> NONE -> RECO): resume the same
      // recovery instead of promoting it as a finished set and restarting the timer.
    } else if (pkt.state === 'RECO') {
      events.push('recoStart');
      promoteActiveReco(pkt.exType);
      tagState.activeReco = {
        startTs: pkt.ts,
        exType: pkt.exType,
        tut: pkt.tut,
        hrRest: Number(tagState.hrRestEst.toFixed(1)),
        cleanPeak: pkt.cleanPeak,
        hrr30: 0,
        hrr60: 0,
        hrAt30: 0,
        hrAt60: 0,
        rmssdAt30: 0, // captured strictly in the 27..33 s window (24.0 ms fallback otherwise)
        cvDrift: pkt.cvDrift,
        mlRest: 0,
        sqiSum: 0,
        sqiCount: 0,
        tPhysSec: 0,
        restGivenSec: 0,
      };
    } else if (tagState.prevState === 'RECO' && pkt.state === 'REST') {
      events.push('ready');
      if (tagState.activeReco) {
        const elapsed = Math.max(0, Math.round((pkt.ts - tagState.activeReco.startTs) / 1000));
        if (elapsed >= 20) {
          tagState.activeReco.restGivenSec = Math.max(tagState.activeReco.restGivenSec, elapsed);
        }
      }
    }
  }

  if (pkt.state === 'REST' && tagState.activeReco) {
    const elapsed = Math.max(0, Math.round((pkt.ts - tagState.activeReco.startTs) / 1000));
    if (elapsed >= 20) {
      tagState.activeReco.restGivenSec = Math.max(tagState.activeReco.restGivenSec, elapsed);
    }
  }

  if (pkt.state === 'RECO') {
    if (pkt.mlRest > 0 && pkt.mlRest !== tagState.prevMlRest) {
      events.push('checkpoint');
    }
    if (pkt.restSec > 0 && pkt.restSec <= 3 && pkt.restSec !== tagState.prevRestSec) {
      events.push('countdown');
    }

    if (tagState.activeReco) {
      const ar = tagState.activeReco;
      const elapsedSec = Math.max(0, Math.round((pkt.ts - ar.startTs) / 1000));
      if (pkt.cleanPeak > ar.cleanPeak) ar.cleanPeak = pkt.cleanPeak;
      if (pkt.hrr30 !== 0) {
        ar.hrr30 = pkt.hrr30;
        ar.hrAt30 = Math.max(55, ar.cleanPeak - pkt.hrr30);
      }
      if (pkt.hrr60 !== 0) {
        ar.hrr60 = pkt.hrr60;
        ar.hrAt60 = Math.max(55, ar.cleanPeak - pkt.hrr60);
      }
      if (elapsedSec >= 27 && elapsedSec <= 33 && pkt.hrv >= 3) {
        ar.rmssdAt30 = pkt.hrv;
      }
      if (pkt.mlRest > 0) ar.mlRest = pkt.mlRest;
      ar.cvDrift = pkt.cvDrift;
      // Exclude initial 3s wake-up discard transient (SQI=15) from recovery SQI average
      if (elapsedSec >= 3) {
        ar.sqiSum += pkt.sqi;
        ar.sqiCount += 1;
      }
      const amp = ar.cleanPeak - tagState.hrRestEst;
      const fracRec = amp > 10 ? (ar.cleanPeak - pkt.bpm) / amp : 1;
      if (
        ar.tPhysSec === 0 &&
        elapsedSec >= 25 &&
        pkt.sqi >= 65 &&
        pkt.bpm > 0 &&
        pkt.bpm <= tagState.hrRestEst + 16 &&
        fracRec >= 0.70
      ) {
        ar.tPhysSec = elapsedSec;
      }
      ar.restGivenSec = Math.max(ar.restGivenSec, elapsedSec);
    }
  }

  tagState.prevState = pkt.state;
  tagState.prevRestSec = pkt.restSec;
  tagState.prevMlRest = pkt.mlRest;

  let restDisplaySec = null;
  if (tagState.lastCompletedReco && !tagState.lastCompletedReco.logged) {
    restDisplaySec = Math.max(30, tagState.lastCompletedReco.restGivenSec);
  } else if (tagState.activeReco) {
    restDisplaySec = Math.max(30, tagState.activeReco.restGivenSec);
  }

  return { events, restDisplaySec };
}

/**
 * Commit Set 1 baseline reps OR pair pending Set k recovery with Set k+1 outcome.
 * Returns { kind: 'set_logged' | 'baseline_saved' | 'error', ... }.
 */
export function commitSetLog(tagState, opts = {}) {
  const {
    currentPkt = null,
    repsDone,
    rpe = 8,
    nextSetReady = true,
    restOverrideSec,
    set1RepsOverride,
    dataOrigin = 'real_user_session',
    sessionDay,
    nextSetIdx = 1,
  } = opts;

  if (tagState.lastCompletedReco && !tagState.lastCompletedReco.logged) {
    const rec = tagState.lastCompletedReco;
    if (currentPkt && currentPkt.exType && currentPkt.exType !== rec.exType) {
      return {
        kind: 'error',
        reason: `Exercise changed (${rec.exType} -> ${currentPkt.exType}) since pending recovery. Switch back to ${rec.exType} or complete a new set.`,
      };
    }

    const repsNextSet = Math.max(1, Number(repsDone) || 10);
    const repsSet1 = tagState.set1RepsByEx[rec.exType] || (Number(set1RepsOverride) > 0 ? Number(set1RepsOverride) : repsNextSet);
    if (!tagState.set1RepsByEx[rec.exType]) {
      tagState.set1RepsByEx[rec.exType] = repsSet1;
    }

    const repRetentionPct = computeRepRetentionPct(repsNextSet, repsSet1);
    const restGivenSec = Math.max(30, Number(restOverrideSec) || rec.restGivenSec || 90);
    const rmssdAt30 = rec.rmssdAt30 >= 3 ? rec.rmssdAt30 : 24.0;
    const sqiMean = rec.sqiCount > 0
      ? Number((rec.sqiSum / rec.sqiCount).toFixed(1))
      : (currentPkt ? currentPkt.sqi : 85);
    const hrAt30 = rec.hrAt30 > 0 ? rec.hrAt30 : Math.max(55, rec.cleanPeak - rec.hrr30);
    const hrAt60 = rec.hrAt60 > 0 ? rec.hrAt60 : Math.max(55, rec.cleanPeak - rec.hrr60);
    const rpeClamped = Math.max(1, Math.min(10, Number(rpe) || 8));

    const entry = {
      sessionDay: sessionDay || formatLocalDate(),
      dataOrigin: dataOrigin || 'real_user_session',
      setIdx: nextSetIdx,
      exType: rec.exType,
      tut: rec.tut,
      hrRest: rec.hrRest,
      cleanPeak: rec.cleanPeak,
      hrr30: rec.hrr30,
      hrAt30,
      hrr60: rec.hrr60,
      hrAt60,
      rmssdAt30,
      cvDrift: rec.cvDrift,
      tPhysSec: rec.tPhysSec > 0 ? rec.tPhysSec : restGivenSec,
      restGivenSec,
      repsSet1,
      repsDone: repsNextSet,
      repsNextSet,
      repRetentionPct,
      rpe: rpeClamped,
      nextSetReady: Boolean(nextSetReady),
      sqiMean,
      mlRest: rec.mlRest,
    };

    tagState.lastCompletedReco.logged = true;
    tagState.lastCompletedReco = null;
    return { kind: 'set_logged', entry };
  }

  if (tagState.activeReco && tagState.activeReco.cleanPeak >= 85) {
    const ex = tagState.activeReco.exType;
    if (!tagState.set1RepsByEx[ex]) {
      const reps = Math.max(1, Number(repsDone) || 10);
      tagState.set1RepsByEx[ex] = reps;
      return { kind: 'baseline_saved', exType: ex, repsSet1: reps };
    }
    return {
      kind: 'error',
      reason: `Set 1 baseline for ${ex} is already saved (${tagState.set1RepsByEx[ex]} reps). Perform the next set (E -> R) before logging this set's outcome.`,
    };
  }

  return {
    kind: 'error',
    reason: 'Complete a set (E -> R) with CleanPeak >= 85 BPM, then perform the next set before logging its outcome.',
  };
}

/**
 * Serialize raw telemetry stream array into downloadable CSV string.
 */
export function buildTelemetryCsv(rows) {
  const header = ['timestamp_iso', 'elapsed_s', ...TELEMETRY_FIELDS, 'source'].join(',');
  if (!rows || rows.length === 0) return header + '\n';
  const t0 = rows[0].ts;
  const lines = rows.map((r) => {
    const iso = new Date(r.ts).toISOString();
    const elapsed = ((r.ts - t0) / 1000).toFixed(2);
    return [
      iso, elapsed,
      r.bpm, r.hrv.toFixed(1), r.spo2.toFixed(1), r.pi.toFixed(2),
      r.state, r.restSec, r.exType, r.tut, r.cleanPeak,
      r.hrr30, r.hrr60, r.cvDrift.toFixed(1), r.sqi, r.mlRest,
      r.source || 'ble',
    ].join(',');
  });
  return [header, ...lines].join('\n') + '\n';
}

/**
 * Serialize per-set labeled summary into exact CSV schema expected by ml/preprocess.py.
 */
export function buildSetsCsv(sets) {
  const cols = [
    'session_day', 'data_origin', 'ex_type_str', 'ex_type', 'set_idx',
    'tut_sec', 'hr_rest', 'clean_peak_hr', 'hr_reserve_pct',
    'hr_at_30s', 'hrr30', 'rmssd_at_30s', 'hr_at_60s', 'hrr60',
    'cv_drift', 't_phys_sec', 'rest_given_sec',
    'reps_set1', 'reps_next_set', 'rep_retention_pct',
    'rpe_1_10', 'next_set_ready', 'sqi_mean', 'ml_rest_pred',
  ];
  const lines = [cols.join(',')];
  for (const s of sets || []) {
    const hrRest = Number(s.hrRest || 68);
    const peak = Number(s.cleanPeak || 145);
    const hrResPct = Math.max(5, Math.min(100, ((peak - hrRest) / Math.max(10, 195 - hrRest)) * 100));
    const hrr30 = Number.isFinite(Number(s.hrr30)) ? Number(s.hrr30) : 0;
    const hrr60 = Number.isFinite(Number(s.hrr60)) ? Number(s.hrr60) : 0;
    lines.push([
      s.sessionDay || formatLocalDate(),
      s.dataOrigin || s.data_origin || 'real_user_session',
      s.exType,
      s.exType === 'PULLUP' ? '1.0' : '0.0',
      s.setIdx,
      s.tut,
      hrRest.toFixed(1),
      peak.toFixed(1),
      hrResPct.toFixed(2),
      Number(s.hrAt30 > 0 ? s.hrAt30 : Math.max(60, peak - hrr30)).toFixed(1),
      hrr30,
      Number(s.rmssdAt30 >= 3 ? s.rmssdAt30 : 24).toFixed(1),
      Number(s.hrAt60 > 0 ? s.hrAt60 : Math.max(58, peak - hrr60)).toFixed(1),
      hrr60,
      Number(s.cvDrift ?? 0).toFixed(2),
      Number(s.tPhysSec > 0 ? s.tPhysSec : (s.restGivenSec || 90)).toFixed(1),
      Number(s.restGivenSec || 90).toFixed(1),
      s.repsSet1 || s.repsDone || 10,
      s.repsNextSet || s.repsDone || 10,
      Number(s.repRetentionPct ?? 95).toFixed(1),
      s.rpe || 7,
      s.nextSetReady ? 1 : 0,
      Number(s.sqiMean ?? 85).toFixed(1),
      s.mlRest || 0,
    ].join(','));
  }
  return lines.join('\n') + '\n';
}

/**
 * Generate a realistic built-in multi-set Pull-up + Push-up Replay session
 * (2 Hz packets, showing clean REST, dynamic EXER with motion SQI drop,
 * EXER->RECO wake-up, monotonic T0/T30/T60 checkpoints, and MLRest updates).
 */
export function generateDemoReplaySession() {
  const frames = [];
  let t = 0;
  const pushFrame = (obj) => {
    frames.push({ ts: t * 1000, source: 'replay', ...obj });
    t += 0.5;
  };

  // 1. Pre-session REST (10s)
  for (let i = 0; i < 20; i++) {
    const bpm = Math.round(67 + Math.sin(i * 0.4) * 2);
    pushFrame({
      bpm, hrv: Number((52 + Math.cos(i * 0.3) * 3).toFixed(1)),
      spo2: 98.4, pi: 1.42, state: 'REST', restSec: 0, exType: 'PULLUP',
      tut: 0, cleanPeak: 0, hrr30: 0, hrr60: 0, cvDrift: 0.0, sqi: 92, mlRest: 0,
    });
  }

  const sets = [
    { exType: 'PULLUP', tut: 34, peak: 156, hrr30: 21, hrr60: 39, ml30: 102, ml60: 98, base: 98, drift: 0.0, hrv30: 21.4 },
    { exType: 'PUSHUP', tut: 40, peak: 144, hrr30: 25, hrr60: 44, ml30: 82, ml60: 78, base: 84, drift: 2.3, hrv30: 26.8 },
  ];

  for (const st of sets) {
    // Active EXER set (MAX30102 in hardware shutDown() standby to save LiPo & avoid motion noise)
    for (let s = 0; s < st.tut * 2; s++) {
      const sec = Math.floor(s / 2);
      pushFrame({
        bpm: 0, hrv: 0.0, spo2: 0.0, pi: 0.0, state: 'EXER', restSec: 0,
        exType: st.exType, tut: sec, cleanPeak: 0, hrr30: 0, hrr60: 0,
        cvDrift: st.drift, sqi: 0, mlRest: 0,
      });
    }

    // Recovery RECO (monotonically latched at T0, T30, T60!)
    let totalRest = st.base;
    let mlRest = 0;
    let hrr30 = 0;
    let hrr60 = 0;
    let cleanPeak = 0;

    for (let s = 0; s <= 180 * 2; s++) {
      const sec = Math.floor(s / 2);
      if (sec >= 2) cleanPeak = st.peak;
      if (sec === 30) { hrr30 = st.hrr30; mlRest = st.ml30; totalRest = st.ml30; }
      if (sec === 60) { hrr60 = st.hrr60; mlRest = st.ml60; totalRest = st.ml60; }

      const rem = Math.max(0, totalRest - sec);
      const decay = 0.52 * Math.exp(-sec / 28) + 0.48 * Math.exp(-sec / 95);
      const bpm = Math.round((68 + st.drift) + (st.peak - (68 + st.drift)) * decay);
      const hrv = Number((16 + (st.hrv30 - 16) * Math.min(1, sec / 30) + Math.max(0, sec - 30) * 0.25).toFixed(1));
      const sqi = sec < 2 ? 20 : Math.min(96, 82 + Math.round(Math.sin(sec * 0.2) * 5));

      pushFrame({
        bpm, hrv, spo2: Number((97.6 + Math.min(1.0, sec / 90)).toFixed(1)),
        pi: Number((1.15 + Math.min(0.4, sec / 120)).toFixed(2)),
        state: 'RECO', restSec: rem, exType: st.exType, tut: st.tut,
        cleanPeak, hrr30, hrr60, cvDrift: st.drift, sqi, mlRest,
      });

      if (rem === 0 && sec >= 10) break;
    }

    // Brief READY rest (6s)
    for (let i = 0; i < 12; i++) {
      pushFrame({
        bpm: Math.round(78 + st.drift), hrv: 41.2, spo2: 98.5, pi: 1.48,
        state: 'REST', restSec: 0, exType: st.exType, tut: st.tut,
        cleanPeak: st.peak, hrr30: st.hrr30, hrr60: st.hrr60,
        cvDrift: Number((st.drift + 1.8).toFixed(1)), sqi: 93, mlRest: st.ml60,
      });
    }
  }

  return frames;
}
