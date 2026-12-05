import test from 'node:test';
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
  buildTelemetryCsv,
  buildSetsCsv,
  generateDemoReplaySession,
} from '../../webapp/telemetry_core.js';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const REPO_ROOT = path.resolve(__dirname, '..', '..');

// ---------------------------------------------------------------------------
// F6: Companion Web App — BLE/Serial Transport, Decode & Diagnostics (5 tests)
// ---------------------------------------------------------------------------
test('t1_f6_ble_config_uuids_and_commands_match_r1', () => {
  assert.equal(BLE_CONFIG.deviceName, 'VITALX_Watch');
  assert.equal(BLE_CONFIG.serviceUuid, '4fafc201-1fb5-459e-8fcc-c5c9c331914b');
  assert.equal(BLE_CONFIG.telemetryUuid, 'beb5483e-36e1-4688-b7f5-ea07361b26a8');
  assert.equal(BLE_CONFIG.controlUuid, '1c95d5e3-d8f7-413a-bf3d-7a2e5d7be87e');
  assert.deepEqual(BLE_CONFIG.validCommands, ['U', 'P', 'E', 'R', 'S', 'T']);
  assert.equal(TELEMETRY_FIELDS.length, 14);
});

test('t1_f6_parse_14_field_telemetry_packet', () => {
  const pkt = parseTelemetryLine('142,24.6,98.2,1.35,RECO,64,PULLUP,36,158,22,41,2.4,88,96', 5000);
  assert.ok(pkt);
  assert.equal(pkt.ts, 5000);
  assert.equal(pkt.bpm, 142);
  assert.equal(pkt.hrv, 24.6);
  assert.equal(pkt.spo2, 98.2);
  assert.equal(pkt.pi, 1.35);
  assert.equal(pkt.state, 'RECO');
  assert.equal(pkt.restSec, 64);
  assert.equal(pkt.exType, 'PULLUP');
  assert.equal(pkt.tut, 36);
  assert.equal(pkt.cleanPeak, 158);
  assert.equal(pkt.hrr30, 22);
  assert.equal(pkt.hrr60, 41);
  assert.equal(pkt.cvDrift, 2.4);
  assert.equal(pkt.sqi, 88);
  assert.equal(pkt.mlRest, 96);
});

test('t1_f6_parse_12_field_legacy_compatibility', () => {
  const pkt = parseTelemetryLine('72,48.0,98.5,1.50,REST,0,PUSHUP,0,0,0,0,0.0', 2000);
  assert.ok(pkt);
  assert.equal(pkt.exType, 'PUSHUP');
  assert.equal(pkt.sqi, 80);
  assert.equal(pkt.mlRest, 0);
});

test('t1_f6_diagnose_signal_quality_all_levels', () => {
  assert.equal(diagnoseSignalQuality({ state: 'EXER', bpm: 0, sqi: 0, pi: 0 }).badge, 'PPG STANDBY');
  assert.equal(diagnoseSignalQuality({ state: 'NONE', bpm: 0, sqi: 0, pi: 0 }).badge, 'NO CONTACT');
  assert.equal(diagnoseSignalQuality({ state: 'REST', bpm: 72, sqi: 25, pi: 1.2 }).badge, 'MOTION / LOW SQI');
  assert.equal(diagnoseSignalQuality({ state: 'REST', bpm: 72, sqi: 75, pi: 0.12 }).badge, 'LOW PERFUSION');
  assert.equal(diagnoseSignalQuality({ state: 'REST', bpm: 72, sqi: 58, pi: 1.0 }).badge, 'FAIR LOCK');
  assert.equal(diagnoseSignalQuality({ state: 'REST', bpm: 72, sqi: 91, pi: 1.4 }).badge, 'OPTIMAL LOCK');
});

test('t1_f6_web_serial_dtr_rts_and_ios_roundrect_contract', () => {
  const appJs = fs.readFileSync(path.join(REPO_ROOT, 'webapp', 'app.js'), 'utf-8');
  assert.ok(appJs.includes('baudRate: 115200'));
  assert.ok(appJs.includes('dataTerminalReady: true'));
  assert.ok(appJs.includes('requestToSend: false'));
  assert.ok(appJs.includes('function traceRoundRect('));
  const rawCalls = [...appJs.matchAll(/ctx\.roundRect\(/g)];
  assert.equal(rawCalls.length, 1);
});

// ---------------------------------------------------------------------------
// F7: Companion Web App — Set Tagging, Demo Replay & CSV Export Safety (5 tests)
// ---------------------------------------------------------------------------
test('t1_f7_compute_rep_retention_pct_happy_path', () => {
  assert.equal(computeRepRetentionPct(10, 10), 100.0);
  assert.equal(computeRepRetentionPct(9, 10), 90.0);
  assert.equal(computeRepRetentionPct(11, 10), 110.0);
});

test('t1_f7_build_telemetry_csv_17_columns', () => {
  const pkt1 = parseTelemetryLine('72,48.0,98.5,1.50,REST,0,PULLUP,0,0,0,0,0.0,92,0', 10000);
  const pkt2 = parseTelemetryLine('142,24.6,98.2,1.35,RECO,64,PULLUP,36,158,22,41,2.4,88,96', 11500);
  const csv = buildTelemetryCsv([{ ...pkt1, source: 'ble' }, { ...pkt2, source: 'serial' }]);
  const lines = csv.trim().split('\n');
  assert.equal(lines.length, 3);
  assert.equal(lines[0].split(',').length, 17);
  assert.ok(lines[1].includes(',0.00,'));
  assert.ok(lines[2].includes(',1.50,'));
  assert.ok(lines[2].endsWith(',serial'));
});

test('t1_f7_build_sets_csv_24_columns_ml_compatible', () => {
  const csv = buildSetsCsv([
    {
      sessionDay: '2026-12-05',
      dataOrigin: 'real_user_session',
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
  const [header, row] = csv.trim().split('\n');
  assert.equal(header.split(',').length, 24);
  assert.equal(row.split(',').length, 24);
  assert.ok(row.startsWith('2026-12-05,real_user_session,PULLUP,1.0,1,36,'));
});

test('t1_f7_generate_demo_replay_session_structure', () => {
  const frames = generateDemoReplaySession();
  assert.ok(frames.length > 400);
  assert.ok(frames.some((f) => f.state === 'REST'));
  assert.ok(frames.some((f) => f.state === 'EXER' && f.exType === 'PULLUP' && f.bpm === 0 && f.sqi === 0));
  assert.ok(frames.some((f) => f.state === 'EXER' && f.exType === 'PUSHUP' && f.bpm === 0 && f.sqi === 0));
  assert.ok(frames.some((f) => f.state === 'RECO' && f.mlRest > 0));
});

test('t1_f7_parse_csv_replay_exported_stream_roundtrip', () => {
  const p1 = parseTelemetryLine('72,48.0,98.5,1.50,REST,0,PULLUP,0,0,0,0,0.0,92,0', 1000);
  const p2 = parseTelemetryLine('142,24.6,98.2,1.35,RECO,64,PULLUP,36,158,22,41,2.4,88,96', 2500);
  const csv = buildTelemetryCsv([p1, p2]);
  const frames = parseCsvReplayText(csv);
  assert.equal(frames.length, 2);
  assert.equal(frames[0].ts, 0);
  assert.equal(frames[1].ts, 1500);
  assert.equal(frames[0].source, 'replay');
  assert.equal(frames[1].mlRest, 96);
});

// ---------------------------------------------------------------------------
// F10: End-to-End Cross-Layer Contracts (5 tests)
// ---------------------------------------------------------------------------
test('t1_f10_watch_14_field_line_parses_to_webapp_packet', () => {
  const watchSample = '136,22.4,98.1,1.28,RECO,68,PULLUP,34,156,20,0,1.2,89,98';
  assert.equal(watchSample.split(',').length, 14);
  const pkt = parseTelemetryLine(watchSample, 30000);
  assert.ok(pkt);
  assert.equal(pkt.cleanPeak, 156);
  assert.equal(pkt.hrr30, 20);
  assert.equal(pkt.mlRest, 98);
});

test('t1_f10_webapp_sets_csv_header_aligns_with_ml_preprocess', () => {
  const prepPy = fs.readFileSync(path.join(REPO_ROOT, 'ml', 'preprocess.py'), 'utf-8');
  const csv = buildSetsCsv([
    {
      sessionDay: '2026-12-05',
      exType: 'PUSHUP',
      setIdx: 1,
      tut: 40,
      hrRest: 66,
      cleanPeak: 144,
      hrr30: 25,
      hrr60: 44,
      rmssdAt30: 26.8,
      cvDrift: 1.5,
      restGivenSec: 80,
      repsSet1: 20,
      repsDone: 20,
      repRetentionPct: 100,
      rpe: 7,
      nextSetReady: true,
      sqiMean: 90,
      mlRest: 78,
    },
  ]);
  const headerCols = csv.trim().split('\n')[0].split(',');
  for (const mlCol of ['ex_type', 'tut_sec', 'set_idx', 'clean_peak_hr', 'hr_reserve_pct', 'hrr30', 'rmssd_at_30s', 'cv_drift', 'hrr60']) {
    assert.ok(headerCols.includes(mlCol), `Missing column ${mlCol}`);
    assert.ok(prepPy.includes(mlCol), `ml/preprocess.py missing ${mlCol}`);
  }
});

test('t1_f10_demo_replay_t30_t60_monotonic_mlrest_flow', () => {
  const frames = generateDemoReplaySession();
  const pullReco = frames.filter((f) => f.state === 'RECO' && f.exType === 'PULLUP');
  assert.ok(pullReco.length > 100);
  const firstMl = pullReco.find((f) => f.mlRest > 0);
  assert.ok(firstMl);
  assert.ok(pullReco.some((f) => f.hrr30 > 0));
  assert.ok(pullReco.some((f) => f.hrr60 > 0));
  assert.equal(pullReco[pullReco.length - 1].restSec, 0);
});

test('t1_f10_dom_ids_and_inner_forearm_hint_consistency', () => {
  const html = fs.readFileSync(path.join(REPO_ROOT, 'webapp', 'index.html'), 'utf-8');
  const appJs = fs.readFileSync(path.join(REPO_ROOT, 'webapp', 'app.js'), 'utf-8');
  const ids = [...appJs.matchAll(/\$\('([a-zA-Z0-9_-]+)'\)/g)].map((m) => m[1]);
  assert.ok(ids.length >= 25);
  for (const id of ids) {
    assert.ok(html.includes(`id="${id}"`), `Missing DOM id="${id}" in webapp/index.html`);
  }
  assert.ok(html.toLowerCase().includes('inner forearm'));
  assert.ok(!html.toLowerCase().includes('wrist bone'));
});

test('t1_f10_exer_standby_diagnostics_to_reco_transition', () => {
  const exerPkt = parseTelemetryLine('0,0.0,0.0,0.00,EXER,0,PULLUP,28,0,0,0,0.0,0,0', 1000);
  const recoPkt = parseTelemetryLine('152,18.5,97.8,1.20,RECO,96,PULLUP,34,154,0,0,0.0,84,0', 2000);
  assert.equal(diagnoseSignalQuality(exerPkt).badge, 'PPG STANDBY');
  assert.equal(diagnoseSignalQuality(recoPkt).badge, 'OPTIMAL LOCK');
});
