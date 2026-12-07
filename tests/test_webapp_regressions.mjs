// Regression tests for the Web App edge-case bugs found by the M2 challenger
// (teamwork_challenger_m2_r1). Pure telemetry_core.js logic + static app.js guards.
// Run: node tests/test_webapp_regressions.mjs
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import path from 'node:path';
import {
  createSetTaggingState,
  resetSetTaggingState,
  stepSetTagging,
  commitSetLog,
} from '../webapp/telemetry_core.js';

const here = path.dirname(fileURLToPath(import.meta.url));
const appJs = readFileSync(path.join(here, '..', 'webapp', 'app.js'), 'utf8');

function pkt(overrides) {
  return {
    ts: 0, state: 'REST', exType: 'PULLUP', bpm: 70, hrv: 40, spo2: 98, pi: 1.0,
    restSec: 0, tut: 0, cleanPeak: 0, hrr30: 0, hrr60: 0, cvDrift: 0, sqi: 85, mlRest: 0,
    ...overrides,
  };
}

let passed = 0;
function check(name, fn) {
  fn();
  passed += 1;
  console.log(`[PASS] ${name}`);
}

// Bug 3: rmssdAt30 must be captured only in the 27..33 s window (24.0 ms fallback otherwise).
check('Bug 3: stale t=0 HRV does not mask the 24.0 ms rmssdAt30 fallback', () => {
  const tag = createSetTaggingState();
  stepSetTagging(tag, pkt({ ts: 0, state: 'EXER', tut: 0 }));
  stepSetTagging(tag, pkt({ ts: 30000, state: 'RECO', tut: 30, cleanPeak: 150, hrv: 16 }));
  for (let t = 1; t <= 40; t++) {
    stepSetTagging(tag, pkt({ ts: 30000 + t * 1000, state: 'RECO', cleanPeak: 150, bpm: 130, hrv: 2 }));
  }
  stepSetTagging(tag, pkt({ ts: 200000, state: 'EXER' }));
  const res = commitSetLog(tag, { repsDone: 8, set1RepsOverride: 10 });
  assert.equal(res.kind, 'set_logged');
  assert.equal(res.entry.rmssdAt30, 24.0);
});

check('Bug 3: valid 27..33 s HRV is still captured', () => {
  const tag = createSetTaggingState();
  stepSetTagging(tag, pkt({ ts: 0, state: 'EXER' }));
  stepSetTagging(tag, pkt({ ts: 30000, state: 'RECO', cleanPeak: 150, hrv: 16 }));
  for (let t = 1; t <= 40; t++) {
    stepSetTagging(tag, pkt({ ts: 30000 + t * 1000, state: 'RECO', cleanPeak: 150, bpm: 130, hrv: t >= 28 && t <= 32 ? 31 : 2 }));
  }
  stepSetTagging(tag, pkt({ ts: 200000, state: 'EXER' }));
  const res = commitSetLog(tag, { repsDone: 8, set1RepsOverride: 10 });
  assert.equal(res.entry.rmssdAt30, 31);
});

// Bug 4: RECO -> NONE -> RECO (contact dropout) must resume the same recovery.
check('Bug 4: RECO -> NONE -> RECO dropout keeps the original recovery timer', () => {
  const tag = createSetTaggingState();
  stepSetTagging(tag, pkt({ ts: 0, state: 'EXER' }));
  stepSetTagging(tag, pkt({ ts: 1000, state: 'RECO', cleanPeak: 150 }));
  for (let t = 2; t <= 31; t++) {
    stepSetTagging(tag, pkt({ ts: t * 1000, state: 'RECO', cleanPeak: 150, bpm: 130, hrr30: t >= 31 ? 21 : 0 }));
  }
  stepSetTagging(tag, pkt({ ts: 35000, state: 'NONE', bpm: 0 }));
  const res = stepSetTagging(tag, pkt({ ts: 37000, state: 'RECO', cleanPeak: 150, bpm: 125 }));
  assert.ok(!res.events.includes('recoStart'), 'dropout must not emit a new recoStart');
  assert.equal(tag.lastCompletedReco, null, 'partial recovery must not be promoted');
  assert.equal(tag.activeReco.startTs, 1000, 'recovery start must be preserved');
  assert.equal(tag.activeReco.hrr30, 21);
});

check('Bug 4: a genuine new set still opens a new recovery', () => {
  const tag = createSetTaggingState();
  stepSetTagging(tag, pkt({ ts: 0, state: 'EXER' }));
  stepSetTagging(tag, pkt({ ts: 1000, state: 'RECO', cleanPeak: 150 }));
  stepSetTagging(tag, pkt({ ts: 100000, state: 'REST' }));
  stepSetTagging(tag, pkt({ ts: 120000, state: 'EXER' }));
  const res = stepSetTagging(tag, pkt({ ts: 150000, state: 'RECO', cleanPeak: 148 }));
  assert.ok(res.events.includes('recoStart'));
  assert.equal(tag.activeReco.startTs, 150000);
  assert.ok(tag.lastCompletedReco, 'set 1 recovery promoted for pairing');
});

// Bug 2: scrubbing/restarting Replay must keep saved Set 1 rep baselines.
check('Bug 2: resetSetTaggingState(keepSet1Baselines) preserves set1RepsByEx', () => {
  const tag = createSetTaggingState();
  tag.set1RepsByEx.PULLUP = 10;
  resetSetTaggingState(tag, { keepSet1Baselines: true });
  assert.equal(tag.set1RepsByEx.PULLUP, 10);
  assert.equal(tag.activeReco, null);
  resetSetTaggingState(tag);
  assert.deepEqual(tag.set1RepsByEx, {}, 'full reset (watch T) still clears baselines');
});

check('Bug 2: app.js scrub + restart use keepSet1Baselines', () => {
  const scrubBlock = appJs.slice(appJs.indexOf("el.replayScrub.addEventListener('input'"));
  assert.match(scrubBlock.slice(0, 600), /resetSetTaggingState\(appState\.tagState, \{ keepSet1Baselines: true \}\)/);
  const playBlock = appJs.slice(appJs.indexOf("el.btnReplayPlayPause.addEventListener('click'"));
  assert.match(playBlock.slice(0, 600), /keepSet1Baselines: true/);
});

// Bug 1: Replay must close live transports, keep real sets and never mix streams.
check('Bug 1: startReplay disconnects BLE/Serial, keeps real sets, stops recording', () => {
  const start = appJs.indexOf('async function startReplay(frames)');
  assert.ok(start > 0, 'startReplay must be async');
  const body = appJs.slice(start, start + 1600);
  assert.match(body, /await disconnectBle\(\)/);
  assert.match(body, /await disconnectSerial\(\)/);
  assert.match(body, /loggedSets\.filter\(\(s\) => s\.dataOrigin !== 'replay_demo'\)/);
  assert.match(body, /appState\.recording = false/);
  assert.doesNotMatch(body, /appState\.loggedSets = \[\];/);
});

check('Bug 1: ingestPacket rejects live packets during Replay and replay frames when live', () => {
  const start = appJs.indexOf('function ingestPacket(');
  const body = appJs.slice(start, start + 700);
  assert.match(body, /connType === 'replay' && source !== 'replay'\) return;/);
  assert.match(body, /source === 'replay' && appState\.connType !== 'replay'\) return;/);
  assert.match(body, /appState\.recording && source !== 'replay'/);
});

// Bug 5: BLE link drop during GATT setup must not be reported as connected.
check('Bug 5: toggleBle re-checks gatt.connected before committing the device', () => {
  const start = appJs.indexOf('async function toggleBle()');
  const body = appJs.slice(start, start + 3000);
  const guard = body.indexOf('if (!device.gatt.connected)');
  const commit = body.indexOf('appState.bleDevice = device;');
  assert.ok(guard > 0 && commit > guard, 'connected check must precede bleDevice commit');
});

// Mobile CSV Export & Persistence Regressions (iPhone Bluefy WKWebView)
check('Mobile Export: downloadTextFile delays URL.revokeObjectURL instead of synchronous revoke', () => {
  const start = appJs.indexOf('function downloadTextFile(');
  const body = appJs.slice(start, start + 600);
  assert.match(body, /setTimeout\(\(\) => URL\.revokeObjectURL\(url\),\s*15000\)/);
  assert.doesNotMatch(body, /document\.body\.removeChild\(a\);\s*URL\.revokeObjectURL\(url\)/);
});

check('Mobile Persistence: localStorage persists real sets while excluding replay_demo rows', () => {
  const start = appJs.indexOf('function persistRealSets(');
  const body = appJs.slice(start, start + 500);
  assert.match(body, /dataOrigin !== 'replay_demo'/);
  assert.match(body, /localStorage\.setItem\(STORAGE_KEY_SETS/);
  assert.ok(appJs.includes("STORAGE_KEY_SETS = 'vitalx_v2_saved_sets'"));
});

check('Mobile Export: share/copy modal fallback is wired for mobile/WebView', () => {
  assert.ok(appJs.includes('function openExportModal('));
  assert.ok(appJs.includes('navigator.share'));
  assert.ok(appJs.includes("document.execCommand('copy')"));
});

console.log(`\n[PASS] All ${passed} Web App regression checks passed.`);
