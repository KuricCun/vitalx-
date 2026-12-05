import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import {
  BLE_CONFIG,
  TELEMETRY_FIELDS,
  parseTelemetryLine,
  parseCsvReplayText,
  diagnoseSignalQuality,
  computeRepRetentionPct,
  formatLocalDate,
  createSetTaggingState,
  resetSetTaggingState,
  stepSetTagging,
  commitSetLog,
  buildTelemetryCsv,
  buildSetsCsv,
  generateDemoReplaySession,
} from '../webapp/telemetry_core.js';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const rootDir = path.resolve(__dirname, '..');

// 1. BLE UUID & Command Contract
assert.equal(BLE_CONFIG.deviceName, 'VITALX_Watch');
assert.equal(BLE_CONFIG.serviceUuid, '4fafc201-1fb5-459e-8fcc-c5c9c331914b');
assert.equal(BLE_CONFIG.telemetryUuid, 'beb5483e-36e1-4688-b7f5-ea07361b26a8');
assert.equal(BLE_CONFIG.controlUuid, '1c95d5e3-d8f7-413a-bf3d-7a2e5d7be87e');
assert.deepEqual(BLE_CONFIG.validCommands, ['U', 'P', 'E', 'R', 'S', 'T']);
assert.equal(TELEMETRY_FIELDS.length, 14);
assert.equal(TELEMETRY_FIELDS[12], 'SQI');
assert.equal(TELEMETRY_FIELDS[13], 'MLRest');

// 2. 14-Field CSV Parsing + 12-Field Backwards Compatibility + Malformed Inputs
const pkt14 = parseTelemetryLine('142,24.6,98.2,1.35,RECO,64,PULLUP,36,158,22,41,2.4,88,96', 1000);
assert.ok(pkt14);
assert.equal(pkt14.bpm, 142);
assert.equal(pkt14.hrv, 24.6);
assert.equal(pkt14.spo2, 98.2);
assert.equal(pkt14.pi, 1.35);
assert.equal(pkt14.state, 'RECO');
assert.equal(pkt14.restSec, 64);
assert.equal(pkt14.exType, 'PULLUP');
assert.equal(pkt14.tut, 36);
assert.equal(pkt14.cleanPeak, 158);
assert.equal(pkt14.hrr30, 22);
assert.equal(pkt14.hrr60, 41);
assert.equal(pkt14.cvDrift, 2.4);
assert.equal(pkt14.sqi, 88);
assert.equal(pkt14.mlRest, 96);

const pkt12 = parseTelemetryLine('72,48.0,98.5,1.50,REST,0,PUSHUP,0,0,0,0,0.0', 2000);
assert.ok(pkt12);
assert.equal(pkt12.exType, 'PUSHUP');
assert.equal(pkt12.sqi, 80); // safe default for legacy 12-field
assert.equal(pkt12.mlRest, 0);

assert.equal(parseTelemetryLine('#VITALX_V2.2_READY:...'), null);
assert.equal(parseTelemetryLine(''), null);
assert.equal(parseTelemetryLine('1,2,3'), null);
assert.equal(
  parseTelemetryLine('timestamp_iso,elapsed_s,BPM,HRV,SpO2,PI,State,RestSec,ExType,TUT,CleanPeak,HRR30,HRR60,CVDrift,SQI,MLRest,source'),
  null,
  'Exported CSV header must NOT parse as a telemetry packet!'
);
assert.equal(
  parseTelemetryLine('a,b,c,d,e,f,g,h,i,j,k,l,m,n'),
  null,
  'Non-numeric garbage must NOT parse as a telemetry packet!'
);

// 2b. Exported Telemetry CSV -> Replay Round-Trip preserves true elapsed_s and ignores header
const exportedReplayCsv = buildTelemetryCsv([pkt14, pkt12]);
const reparsedFrames = parseCsvReplayText(exportedReplayCsv);
assert.equal(reparsedFrames.length, 2, 'Expected exact 2 frames (header skipped)');
assert.equal(reparsedFrames[0].ts, 0);
assert.equal(reparsedFrames[1].ts, 1000, 'Expected elapsed_s=1.00s preserved as 1000ms');
assert.equal(reparsedFrames[0].bpm, 142);
assert.equal(reparsedFrames[1].exType, 'PUSHUP');

// 3. Signal Diagnostics (including EXER PPG standby & inner-forearm hint)
assert.equal(diagnoseSignalQuality(pkt14).level, 'good');
assert.equal(diagnoseSignalQuality({ ...pkt14, sqi: 20 }).level, 'danger');
assert.equal(diagnoseSignalQuality({ ...pkt14, pi: 0.12 }).level, 'warn');
const idleDiag = diagnoseSignalQuality({ ...pkt14, state: 'NONE', bpm: 0, pi: 0 });
assert.equal(idleDiag.level, 'idle');
assert.ok(idleDiag.hint.toLowerCase().includes('inner forearm'), 'Idle hint must reference inner forearm placement');
assert.ok(!idleDiag.hint.toLowerCase().includes('wrist bone'), 'Idle hint must not reference wrist bone');
const exerStandbyDiag = diagnoseSignalQuality({ ...pkt14, state: 'EXER', bpm: 0, pi: 0, sqi: 0 });
assert.equal(exerStandbyDiag.badge, 'PPG STANDBY');
assert.equal(exerStandbyDiag.level, 'idle');

// 4. Rep Retention & CSV Schema Compatibility with ml/preprocess.py
assert.equal(computeRepRetentionPct(9, 10), 90.0);
assert.equal(computeRepRetentionPct(10, 0), 100.0);

const streamCsv = buildTelemetryCsv([pkt14, pkt12]);
assert.equal(streamCsv.trim().split('\n').length, 3);

const setsCsv = buildSetsCsv([
  {
    sessionDay: '2026-12-05',
    exType: 'PULLUP',
    setIdx: 1,
    tut: 36,
    hrRest: 68,
    cleanPeak: 158,
    hrr30: 22,
    hrAt30: 136,
    hrr60: 41,
    hrAt60: 117,
    rmssdAt30: 24.6,
    cvDrift: 2.4,
    tPhysSec: 94,
    restGivenSec: 95,
    repsSet1: 10,
    repsDone: 10,
    repsNextSet: 10,
    repRetentionPct: 100,
    rpe: 8,
    nextSetReady: true,
    sqiMean: 88,
    mlRest: 96,
  },
]);
const setsHeader = setsCsv.trim().split('\n')[0].split(',');
for (const reqCol of ['session_day', 'ex_type', 'tut_sec', 'set_idx', 'clean_peak_hr', 'hrr30', 'hrr60', 'rmssd_at_30s', 'cv_drift', 'rep_retention_pct', 'rpe_1_10']) {
  assert.ok(setsHeader.includes(reqCol), `Missing ML column ${reqCol} in sets CSV`);
}

// 5. Built-in Demo Replay Session Verification (including EXER standby TUT progression)
const demo = generateDemoReplaySession();
assert.ok(demo.length > 300, `Expected >300 replay frames, got ${demo.length}`);
const pullExerFrames = demo.filter((f) => f.state === 'EXER' && f.exType === 'PULLUP');
assert.ok(pullExerFrames.length > 20);
assert.ok(pullExerFrames.every((f) => f.bpm === 0 && f.sqi === 0), 'EXER frames must reflect MAX30102 standby');
assert.ok(pullExerFrames[pullExerFrames.length - 1].tut > pullExerFrames[0].tut, 'TUT must increment during EXER standby');
assert.ok(demo.some((f) => f.state === 'EXER' && f.exType === 'PUSHUP'));
assert.ok(demo.some((f) => f.state === 'RECO' && f.mlRest > 0));

// 6. Verify every DOM ID queried in app.js exists in index.html + inner-forearm hint consistency
const html = fs.readFileSync(path.join(rootDir, 'webapp', 'index.html'), 'utf-8');
const appJs = fs.readFileSync(path.join(rootDir, 'webapp', 'app.js'), 'utf-8');
assert.ok(html.toLowerCase().includes('inner forearm'), 'index.html must reference inner forearm placement');
assert.ok(!html.toLowerCase().includes('wrist bone'), 'index.html must not contain outdated wrist bone placement hint');
const idMatches = [...appJs.matchAll(/\$\('([a-zA-Z0-9_-]+)'\)/g)].map((m) => m[1]);
assert.ok(idMatches.length >= 25, 'Expected >=25 DOM IDs bound in app.js');
for (const id of idMatches) {
  assert.ok(html.includes(`id="${id}"`), `DOM element id="${id}" referenced in app.js is missing from index.html!`);
}

// 7. Verify Web Serial DTR/RTS setSignals & iOS-safe traceRoundRect helper in app.js
assert.ok(appJs.includes('dataTerminalReady: true'), 'Missing Web Serial DTR signal');
assert.ok(appJs.includes('requestToSend: false'), 'Missing Web Serial RTS=false anti-reset signal');
assert.ok(appJs.includes('function traceRoundRect('), 'Missing iOS <15.4 roundRect fallback helper');
const rawRoundRects = [...appJs.matchAll(/ctx\.roundRect\(/g)];
assert.equal(rawRoundRects.length, 1, 'Only traceRoundRect() should call ctx.roundRect() behind feature detection');
assert.ok(
  !/id="btnModeToggle"[^>]*desktop-only|class="[^"]*desktop-only[^"]*"[^>]*id="btnModeToggle"/.test(html),
  'btnModeToggle must NOT carry desktop-only class (would hide itself on force-mobile)'
);

// 8. Signed / negative HRR30, HRR60, CVDrift
const pktNeg = parseTelemetryLine('148,18.2,97.5,1.10,RECO,45,PULLUP,32,140,-8,-12,-2.5,82,95', 3000);
assert.ok(pktNeg);
assert.equal(pktNeg.hrr30, -8);
assert.equal(pktNeg.hrr60, -12);
assert.equal(pktNeg.cvDrift, -2.5);

// 9. Legacy 12-field exported stream CSV with trailing `source` column
const legacy12Csv = [
  'timestamp_iso,elapsed_s,BPM,HRV,SpO2,PI,State,RestSec,ExType,TUT,CleanPeak,HRR30,HRR60,CVDrift,source',
  '2026-12-05T08:00:00.000Z,1.50,72,48.0,98.5,1.50,REST,0,PUSHUP,0,0,0,0,0.0,ble',
].join('\n');
const legacy12Frames = parseCsvReplayText(legacy12Csv);
assert.equal(legacy12Frames.length, 1);
assert.equal(legacy12Frames[0].ts, 1500);
assert.equal(legacy12Frames[0].sqi, 80);
assert.equal(legacy12Frames[0].mlRest, 0);
assert.equal(legacy12Frames[0].exType, 'PUSHUP');

// 10. Local calendar date formatting (no UTC shift)
assert.equal(formatLocalDate(new Date(2026, 11, 5, 0, 30, 0)), '2026-12-05');

// 11. data_origin separation & exact 24-column buildSetsCsv schema
const expectedCols24 = [
  'session_day', 'data_origin', 'ex_type_str', 'ex_type', 'set_idx',
  'tut_sec', 'hr_rest', 'clean_peak_hr', 'hr_reserve_pct',
  'hr_at_30s', 'hrr30', 'rmssd_at_30s', 'hr_at_60s', 'hrr60',
  'cv_drift', 't_phys_sec', 'rest_given_sec',
  'reps_set1', 'reps_next_set', 'rep_retention_pct',
  'rpe_1_10', 'next_set_ready', 'sqi_mean', 'ml_rest_pred',
];
const originCsv = buildSetsCsv([
  { sessionDay: '2026-12-05', dataOrigin: 'replay_demo', exType: 'PULLUP', setIdx: 1, tut: 34, hrRest: 68, cleanPeak: 156, hrr30: -5, hrr60: 12, cvDrift: -1.2, rmssdAt30: 22, restGivenSec: 90, repsSet1: 10, repsNextSet: 9, repRetentionPct: 90, rpe: 8, nextSetReady: true, sqiMean: 86, mlRest: 95 },
  { sessionDay: '2026-12-05', dataOrigin: 'real_user_session', exType: 'PUSHUP', setIdx: 2, tut: 38, hrRest: 69, cleanPeak: 148, hrr30: 20, hrr60: 38, cvDrift: 1.5, rmssdAt30: 25, restGivenSec: 85, repsSet1: 15, repsNextSet: 14, repRetentionPct: 93.3, rpe: 8, nextSetReady: true, sqiMean: 90, mlRest: 82 },
  { sessionDay: '2026-12-05', exType: 'PULLUP', setIdx: 3, tut: 30, hrRest: 70, cleanPeak: 150, hrr30: 18, hrr60: 34, cvDrift: 2.0, rmssdAt30: 20, restGivenSec: 95, repsSet1: 10, repsNextSet: 8, repRetentionPct: 80, rpe: 9, nextSetReady: false, sqiMean: 88, mlRest: 98 },
]);
const originLines = originCsv.trim().split('\n');
assert.equal(originLines.length, 4);
assert.deepEqual(originLines[0].split(','), expectedCols24, 'buildSetsCsv must preserve exact 24-column ML header');
for (let i = 1; i < originLines.length; i++) {
  assert.equal(originLines[i].split(',').length, 24, `Row ${i} must have 24 columns`);
}
assert.equal(originLines[1].split(',')[1], 'replay_demo');
assert.equal(originLines[1].split(',')[10], '-5');
assert.equal(originLines[2].split(',')[1], 'real_user_session');
assert.equal(originLines[3].split(',')[1], 'real_user_session');

// 12. Pure Set-Tagging State Machine: Set 1 baseline -> Set 1 rest -> Set 2 outcome pairing
const tagState = createSetTaggingState();
// Pre-set REST establishes resting HR ~68
stepSetTagging(tagState, parseTelemetryLine('68,48.0,98.5,1.40,REST,0,PULLUP,0,0,0,0,0.0,92,0', 1000));
// Set 1 EXER (30s)
stepSetTagging(tagState, parseTelemetryLine('0,0.0,0.0,0.00,EXER,0,PULLUP,15,0,0,0,0.0,0,0', 16000));
// Set 1 RECO start at t=31000 (restSec=95 countdown must NOT flash 95 in restDisplaySec)
const recoT0 = stepSetTagging(tagState, parseTelemetryLine('156,15.0,97.6,1.10,RECO,95,PULLUP,30,156,0,0,0.0,85,0', 31000));
assert.equal(recoT0.restDisplaySec, 30, 'restDisplaySec at RECO t=0 must be clamped to 30, not pkt.restSec (95)');
assert.ok(recoT0.events.includes('recoStart'));

// User saves Set 1 baseline during Set 1 RECO -> no fake 100% row!
const baseRes = commitSetLog(tagState, { repsDone: 10, rpe: 8, nextSetReady: true, dataOrigin: 'real_user_session' });
assert.equal(baseRes.kind, 'baseline_saved');
assert.equal(baseRes.exType, 'PULLUP');
assert.equal(baseRes.repsSet1, 10);
assert.equal(tagState.set1RepsByEx.PULLUP, 10);

// Clicking again before Set 2 returns error (does not emit fake 100% row)
const prematureRes = commitSetLog(tagState, { repsDone: 10, rpe: 8, nextSetReady: true });
assert.equal(prematureRes.kind, 'error');

// RECO at t+30s (ts=61000): captures HRR30=22, rmssdAt30=21.4, mlRest=98
const recoT30 = stepSetTagging(tagState, parseTelemetryLine('134,21.4,98.1,1.30,RECO,68,PULLUP,30,156,22,0,0.0,88,98', 61000));
assert.ok(recoT30.events.includes('checkpoint'));
assert.equal(tagState.activeReco.rmssdAt30, 21.4);

// RECO at t+60s (ts=91000): HR=84 -> <= 68+16 and fracRec=(156-84)/(156-68)=0.818 >= 0.70 -> tPhysSec=60
stepSetTagging(tagState, parseTelemetryLine('84,32.0,98.4,1.40,RECO,38,PULLUP,30,156,22,40,0.0,90,98', 91000));
assert.equal(tagState.activeReco.tPhysSec, 60);

// RECO -> REST transition at t+98s (ts=129000), athlete keeps resting until t+105s (ts=136000)
const readyEvt = stepSetTagging(tagState, parseTelemetryLine('76,38.0,98.5,1.45,REST,0,PULLUP,30,156,22,40,0.0,91,98', 129000));
assert.ok(readyEvt.events.includes('ready'));
assert.ok(tagState.activeReco, 'activeReco must stay open across RECO -> REST');
stepSetTagging(tagState, parseTelemetryLine('74,39.0,98.5,1.45,REST,0,PULLUP,30,156,22,40,0.0,91,98', 136000));
assert.equal(tagState.activeReco.restGivenSec, 105);

// Set 2 EXER starts at ts=136000 -> promotes Set 1 activeReco to lastCompletedReco
const set2Exer = stepSetTagging(tagState, parseTelemetryLine('0,0.0,0.0,0.00,EXER,0,PULLUP,1,0,0,0,0.0,0,0', 136000));
assert.ok(set2Exer.events.includes('exerStart'));
assert.equal(tagState.activeReco, null);
assert.ok(tagState.lastCompletedReco);
assert.equal(tagState.lastCompletedReco.cleanPeak, 156);
assert.equal(tagState.lastCompletedReco.restGivenSec, 105);

// Set 2 RECO starts with Peak=162; restDisplaySec MUST still reflect pending Set 1's 105s!
const set2Reco = stepSetTagging(tagState, parseTelemetryLine('162,14.0,97.4,1.05,RECO,100,PULLUP,32,162,0,0,1.2,86,0', 168000));
assert.equal(set2Reco.restDisplaySec, 105, 'Pending Set 1 restDisplaySec (105s) must not be overwritten by Set 2 RECO');

// User logs Set 1's outcome after Set 2 completes (8 reps vs Set 1 10 reps => 80.0%)
const logRes = commitSetLog(tagState, {
  currentPkt: parseTelemetryLine('162,14.0,97.4,1.05,RECO,100,PULLUP,32,162,0,0,1.2,86,0', 168000),
  repsDone: 8,
  rpe: 9,
  nextSetReady: false,
  dataOrigin: 'real_user_session',
  sessionDay: '2026-12-05',
  nextSetIdx: 1,
});
assert.equal(logRes.kind, 'set_logged');
assert.equal(logRes.entry.cleanPeak, 156);
assert.equal(logRes.entry.restGivenSec, 105);
assert.equal(logRes.entry.repsSet1, 10);
assert.equal(logRes.entry.repsNextSet, 8);
assert.equal(logRes.entry.repRetentionPct, 80.0);
assert.equal(logRes.entry.rpe, 9);
assert.equal(logRes.entry.nextSetReady, false);
assert.equal(logRes.entry.rmssdAt30, 21.4);
assert.equal(logRes.entry.tPhysSec, 60);
assert.equal(logRes.entry.dataOrigin, 'real_user_session');

// Double-log guard: immediate second commit cannot re-log Set 1
const dupRes = commitSetLog(tagState, { repsDone: 8, rpe: 9, nextSetReady: false });
assert.equal(dupRes.kind, 'error');

// Exercise switch guard: PULLUP activeReco followed by PUSHUP EXER discards cross-exercise pairing
const switchEvt = stepSetTagging(tagState, parseTelemetryLine('0,0.0,0.0,0.00,EXER,0,PUSHUP,1,0,0,0,0.0,0,0', 220000));
assert.ok(switchEvt.events.includes('exerciseSwitched'));
assert.equal(tagState.lastCompletedReco, null);

// rmssdAt30 fallback to 24.0 when hrv < 3 during RECO
const fallbackState = createSetTaggingState();
stepSetTagging(fallbackState, parseTelemetryLine('150,0.0,97.5,1.20,RECO,90,PUSHUP,30,150,0,0,0.0,85,0', 10000));
stepSetTagging(fallbackState, parseTelemetryLine('130,1.5,97.5,1.20,RECO,60,PUSHUP,30,150,20,0,0.0,85,90', 40000));
stepSetTagging(fallbackState, parseTelemetryLine('0,0.0,0.0,0.00,EXER,0,PUSHUP,1,0,0,0,0.0,0,0', 100000));
const fbLog = commitSetLog(fallbackState, { repsDone: 12, set1RepsOverride: 15, rpe: 8, nextSetReady: true });
assert.equal(fbLog.kind, 'set_logged');
assert.equal(fbLog.entry.rmssdAt30, 24.0);
assert.equal(fbLog.entry.repRetentionPct, 80.0);

// resetSetTaggingState clears all state cleanly
resetSetTaggingState(fallbackState);
assert.equal(fallbackState.activeReco, null);
assert.equal(fallbackState.lastCompletedReco, null);
assert.deepEqual(fallbackState.set1RepsByEx, {});

console.log(`[PASS] All Web App logic, CSV schema, Replay (${demo.length} frames), and DOM binding (${idMatches.length} IDs) checks passed!`);
