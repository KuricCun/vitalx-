import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import {
  parseTelemetryLine,
  parseCsvReplayText,
  computeRepRetentionPct,
  buildSetsCsv,
  buildTelemetryCsv,
  createSetTaggingState,
  resetSetTaggingState,
  stepSetTagging,
} from '../../webapp/telemetry_core.js';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const REPO_ROOT = path.resolve(__dirname, '..', '..');
const APP_JS_PATH = path.join(REPO_ROOT, 'webapp', 'app.js');

// ---------------------------------------------------------------------------
// F6: Companion Web App — Transport, Parsing & Error Boundaries (6 tests)
// ---------------------------------------------------------------------------
test('t2_f6_parse_rejects_headers_comments_empty_and_nan', () => {
  assert.equal(parseTelemetryLine(null), null);
  assert.equal(parseTelemetryLine(undefined), null);
  assert.equal(parseTelemetryLine(''), null);
  assert.equal(parseTelemetryLine('   '), null);
  assert.equal(parseTelemetryLine('#VITALX_BOOT_HEAP:180000 CANVAS:OK'), null);
  assert.equal(parseTelemetryLine('BPM,HRV,SpO2,PI,State,RestSec,ExType,TUT,CleanPeak,HRR30,HRR60,CVDrift,SQI,MLRest'), null);
  assert.equal(parseTelemetryLine('72,48.0,98.5,1.50,BADSTATE,0,PULLUP,0,0,0,0,0.0,90,0'), null);
  assert.equal(parseTelemetryLine('NaN,48.0,98.5,1.50,REST,0,PULLUP,0,0,0,0,0.0,90,0'), null);
  assert.equal(parseTelemetryLine('72,48.0,98.5,1.50,REST,0,PULLUP,0,0,0,0'), null);
});

test('t2_f6_parse_signed_negative_hrr_and_cv_drift', () => {
  const pkt = parseTelemetryLine('160,18.2,97.4,1.10,RECO,95,PULLUP,32,155,-5,-8,-1.5,82,110', 999);
  assert.ok(pkt);
  assert.equal(pkt.hrr30, -5);
  assert.equal(pkt.hrr60, -8);
  assert.equal(pkt.cvDrift, -1.5);
});

test('t2_f6_ble_connect_inflight_lock_and_error_cleanup', () => {
  // PROJECT #9: toggleBle() must prevent concurrent requestDevice() calls and call gatt.disconnect() on mid-connect error
  const appJs = fs.readFileSync(APP_JS_PATH, 'utf-8');
  const toggleBleBody = appJs.split('async function toggleBle()')[1].split('async function toggleSerial()')[0];
  assert.ok(
    /bleConnecting|connecting/i.test(toggleBleBody),
    'toggleBle() missing in-flight connection lock against double-click!',
  );
  assert.ok(
    toggleBleBody.includes('.disconnect()'),
    'toggleBle() catch/cleanup path missing orphan gatt.disconnect()!',
  );
});

test('t2_f6_disconnected_cmd_feedback_and_up_sync', () => {
  // PROJECT #9: Sending E/R/S/T/U/P while disconnected must warn/toast instead of silently desyncing U/P active state
  const appJs = fs.readFileSync(APP_JS_PATH, 'utf-8');
  const sendBody = appJs.split('async function sendWatchCommand(')[1].split('async function disconnectBle()')[0];
  const hasDisconnectedGuard =
    sendBody.includes("connType === 'none'") ||
    sendBody.includes("connType !== 'ble' && appState.connType !== 'serial'");
  assert.ok(
    hasDisconnectedGuard,
    'sendWatchCommand() silently runs & toggles U/P active UI even when watch is disconnected!',
  );
});

test('t2_f6_serial_release_lock_on_error_and_close', () => {
  // PROJECT #9: toggleSerial() must release reader/writer locks in finally even when read loop throws
  const appJs = fs.readFileSync(APP_JS_PATH, 'utf-8');
  const toggleSerialBody = appJs.split('async function toggleSerial()')[1].split('function ingestPacket(')[0];
  assert.ok(
    toggleSerialBody.includes('finally') && toggleSerialBody.includes('releaseLock()'),
    'toggleSerial() missing finally { releaseLock() } cleanup on stream error!',
  );
});

test('t2_f6_audio_chime_resumes_suspended_context', () => {
  // PROJECT #9: ChimeEngine.play / unlock must handle ctx.state !== "running" (iOS Safari background suspend)
  const appJs = fs.readFileSync(APP_JS_PATH, 'utf-8');
  const chimeBody = appJs.split('class ChimeEngine')[1].split('const chime = new ChimeEngine()')[0];
  assert.ok(
    chimeBody.includes("!== 'running'") || chimeBody.includes("=== 'suspended'"),
    'ChimeEngine must guard suspended/interrupted AudioContext state!',
  );
  const playSection = chimeBody.split('playTone(')[1];
  assert.ok(
    playSection.includes("state !== 'running'") || playSection.includes('resume()'),
    'ChimeEngine.playTone/play must check/resume non-running AudioContext after iOS backgrounding!',
  );
});

// ---------------------------------------------------------------------------
// F7: Set Tagging, Demo Isolation & Replay Boundaries (5 tests)
// ---------------------------------------------------------------------------
test('t2_f7_build_sets_csv_preserves_data_origin_replay_vs_real', () => {
  // PROJECT #8: buildSetsCsv() must honor s.dataOrigin ('replay_demo' vs 'real_user_session'), never hardcode 'real_user_session'
  const csv = buildSetsCsv([
    {
      sessionDay: '2026-12-05',
      dataOrigin: 'replay_demo',
      exType: 'PULLUP',
      setIdx: 1,
      tut: 34,
      cleanPeak: 156,
      hrr30: 21,
      hrr60: 39,
      restGivenSec: 98,
      repsDone: 10,
      repRetentionPct: 100,
      rpe: 8,
      nextSetReady: true,
      sqiMean: 88,
      mlRest: 98,
    },
  ]);
  const cols = csv.trim().split('\n')[1].split(',');
  assert.equal(cols[1], 'replay_demo', `Expected data_origin='replay_demo', got '${cols[1]}'`);
});

test('t2_f7_export_blocks_or_warns_demo_replay_as_real', () => {
  // PROJECT #8: Export Sets CSV must block or warn when exporting demo/replay sets as real user training data
  const appJs = fs.readFileSync(APP_JS_PATH, 'utf-8');
  const exportSection = appJs.split('el.btnExportSets.addEventListener')[1].split('el.btnExportTelemetry.addEventListener')[0];
  assert.ok(
    exportSection.includes('replay_demo') || exportSection.includes('dataOrigin') || exportSection.includes('connType'),
    'btnExportSets click handler has no demo/replay data_origin isolation check!',
  );
});

test('t2_f7_set_k_vs_k_plus_1_tagging_and_local_session_day', () => {
  // PROJECT #7 & #10: Must use local YYYY-MM-DD (not UTC toISOString) and separate Set k recovery from Set k+1 outcome
  const appJs = fs.readFileSync(APP_JS_PATH, 'utf-8');
  const logBody = appJs.split('function logCurrentSet()')[1].split('function renderSetsTable()')[0];
  assert.ok(
    !logBody.includes('new Date().toISOString().slice(0, 10)'),
    'logCurrentSet() uses UTC toISOString() instead of local YYYY-MM-DD for session_day!',
  );
  assert.ok(
    !logBody.includes('repsNextSet: repsDone'),
    'logCurrentSet() equates repsNextSet = repsDone instead of linking Set k rest to Set k+1 performance!',
  );
});

test('t2_f7_parse_legacy_12_field_exported_stream_csv_for_replay', () => {
  // PROJECT #10: Exported 12-field stream CSV (15 cols with timestamp_iso, elapsed_s, ..., source) must keep SQI=80, not 'ble'->0!
  const legacyStreamCsv = [
    'timestamp_iso,elapsed_s,BPM,HRV,SpO2,PI,State,RestSec,ExType,TUT,CleanPeak,HRR30,HRR60,CVDrift,source',
    '2026-12-05T10:00:00.000Z,0.00,72,48.0,98.5,1.50,REST,0,PUSHUP,0,0,0,0,0.0,ble',
  ].join('\n');
  const frames = parseCsvReplayText(legacyStreamCsv);
  assert.equal(frames.length, 1);
  assert.equal(frames[0].exType, 'PUSHUP');
  assert.equal(frames[0].sqi, 80, `Expected legacy 12-field stream CSV SQI default 80, got ${frames[0].sqi}`);
});

test('t2_f7_start_replay_full_state_reset_and_rest_override_no_t0_flash', () => {
  // PROJECT #10: startReplay() resets set-tagging & loggedSets; RECO t=0 with restSec=0 does not flash 45s
  const appJs = fs.readFileSync(APP_JS_PATH, 'utf-8');
  const startReplayBody = appJs.split('function startReplay(')[1].split('function scheduleReplayTick()')[0];
  assert.ok(startReplayBody.includes('resetSetTaggingState'), 'startReplay() must reset set-tagging state!');
  assert.ok(startReplayBody.includes('loggedSets'), 'startReplay() must clear loggedSets!');

  const ts = createSetTaggingState();
  stepSetTagging(ts, { ts: 1000, state: 'EXER', exType: 'PULLUP', tut: 34, cleanPeak: 0, hrv: 0, sqi: 0, bpm: 0, restSec: 0, hrr30: 0, hrr60: 0, cvDrift: 0, mlRest: 0 });
  const r0 = stepSetTagging(ts, { ts: 2000, state: 'RECO', exType: 'PULLUP', tut: 34, cleanPeak: 155, hrv: 20, sqi: 85, bpm: 155, restSec: 98, hrr30: 0, hrr60: 0, cvDrift: 0, mlRest: 0 });
  assert.ok(r0.restDisplaySec === null || r0.restDisplaySec >= 30);
  resetSetTaggingState(ts);
  assert.equal(ts.activeReco, null);
  assert.equal(ts.lastCompletedReco, null);
  assert.deepEqual(ts.set1RepsByEx, {});
});

// ---------------------------------------------------------------------------
// F10: Cross-Layer Degenerate & Boundary Cases (5 tests)
// ---------------------------------------------------------------------------
test('t2_f10_watch_extreme_bounds_csv_parses_in_webapp', () => {
  const pkt = parseTelemetryLine('200,150.0,100.0,19.99,RECO,180,PULLUP,999,200,-50,-80,-35.0,150,180', 100);
  assert.ok(pkt);
  assert.equal(pkt.sqi, 100); // clamped to [0, 100]
  assert.equal(pkt.mlRest, 180);
});

test('t2_f10_low_sqi_filtered_before_tinyml_training', () => {
  const csv = buildSetsCsv([
    {
      sessionDay: '2026-12-05',
      dataOrigin: 'real_user_session',
      exType: 'PULLUP',
      setIdx: 1,
      tut: 35,
      cleanPeak: 155,
      hrr30: 20,
      hrr60: 38,
      restGivenSec: 95,
      repsDone: 10,
      repRetentionPct: 100,
      rpe: 8,
      nextSetReady: true,
      sqiMean: 32,
      mlRest: 95,
    },
  ]);
  const cols = csv.trim().split('\n')[1].split(',');
  assert.equal(Number(cols[22]), 32.0);
});

test('t2_f10_compute_rep_retention_extreme_clamping_10_to_130', () => {
  assert.equal(computeRepRetentionPct(0, 10), 10.0);
  assert.equal(computeRepRetentionPct(25, 10), 130.0);
  assert.equal(computeRepRetentionPct(5, 0), 100.0);
  assert.equal(computeRepRetentionPct(Number.NaN, 10), 100.0);
});

test('t2_f10_replay_scrub_and_empty_csv_rejection', () => {
  assert.deepEqual(parseCsvReplayText(''), []);
  assert.deepEqual(parseCsvReplayText('# comment only\n'), []);
  assert.deepEqual(parseCsvReplayText('not,a,valid,telemetry,csv'), []);
  assert.equal(buildTelemetryCsv([]).trim().split('\n').length, 1);
});

test('t2_f10_webapp_mlrest_zero_vs_nonzero_rendering_contract', () => {
  const baseLine = parseTelemetryLine('145,20.0,98.0,1.20,RECO,88,PULLUP,34,156,0,0,0.0,85,0', 1000);
  const mlLine = parseTelemetryLine('135,23.5,98.2,1.30,RECO,68,PULLUP,34,156,21,0,0.0,88,98', 30000);
  assert.equal(baseLine.mlRest, 0);
  assert.equal(mlLine.mlRest, 98);
});
