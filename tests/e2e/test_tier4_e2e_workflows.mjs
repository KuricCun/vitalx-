import test from 'node:test';
import assert from 'node:assert/strict';
import {
  launchHeadlessBrowserSession,
  shouldSkipBrowserTests,
} from './cdp_browser_helper.mjs';

const SKIP_OPT = shouldSkipBrowserTests() ? { skip: 'Browser tests skipped via --skip-browser' } : {};

// ---------------------------------------------------------------------------
// Tier 4 — Real-World Browser + Cross-Stack E2E Scenarios (Scenarios 1, 2, 4)
// ---------------------------------------------------------------------------
test('t4_s1_browser_4set_pullup_pushup_tagging_and_sets_csv_export', SKIP_OPT, async (t) => {
  const session = await launchHeadlessBrowserSession();
  t.after(async () => session.close());

  await session.click('#btnBleConnect');
  await session.eval('new Promise((r) => setTimeout(r, 70))');

  // Pre-set REST
  await session.eval(`window.__vitalxMock.pushBleLine('66,54.0,98.6,1.48,REST,0,PULLUP,0,0,0,0,0.0,93,0')`);

  // Set 1 PULLUP -> RECO -> Save Set 1 Baseline (10 reps)
  await session.eval(`window.__vitalxMock.pushBleLine('0,0.0,0.0,0.00,EXER,0,PULLUP,34,0,0,0,0.0,0,0')`);
  await session.eval(`window.__vitalxMock.pushBleLine('156,18.0,97.8,1.25,RECO,98,PULLUP,34,156,0,0,0.0,86,0')`);
  await session.eval(`window.__vitalxMock.pushBleLine('135,22.5,98.1,1.30,RECO,68,PULLUP,34,156,21,0,0.0,88,98')`);
  await session.eval(`window.__vitalxMock.pushBleLine('117,27.5,98.3,1.38,RECO,38,PULLUP,34,156,21,39,0.0,90,98')`);
  await session.setInputValue('#inpRepsDone', 10);
  await session.click('#btnSaveSetTag'); // Baseline saved

  // Set 2 PULLUP -> logs Set 1 outcome (9 reps, RPE 9), then Set 2 RECO
  await session.eval(`window.__vitalxMock.pushBleLine('0,0.0,0.0,0.00,EXER,0,PULLUP,36,0,0,0,1.8,0,0')`);
  await session.setInputValue('#inpRepsDone', 9);
  await session.setInputValue('#inpRpe', 9);
  await session.setInputValue('#selReady', '0');
  await session.setInputValue('#inpRestOverride', 98);
  await session.click('#btnSaveSetTag'); // Logs Set 1

  await session.eval(`window.__vitalxMock.pushBleLine('160,18.0,97.8,1.25,RECO,106,PULLUP,36,160,0,0,1.8,86,0')`);
  await session.eval(`window.__vitalxMock.pushBleLine('141,21.5,98.1,1.30,RECO,76,PULLUP,36,160,19,0,1.8,88,106')`);
  await session.eval(`window.__vitalxMock.pushBleLine('124,25.5,98.3,1.38,RECO,46,PULLUP,36,160,19,36,1.8,90,106')`);

  // Set 3 PULLUP -> logs Set 2 outcome (8 reps), then switch to PUSHUP Set 1
  await session.eval(`window.__vitalxMock.pushBleLine('0,0.0,0.0,0.00,EXER,0,PULLUP,35,0,0,0,2.5,0,0')`);
  await session.setInputValue('#inpRepsDone', 8);
  await session.setInputValue('#inpRpe', 9);
  await session.setInputValue('#selReady', '0');
  await session.setInputValue('#inpRestOverride', 106);
  await session.click('#btnSaveSetTag'); // Logs Set 2

  // PUSHUP Set 1 -> Save baseline (22 reps) -> PUSHUP Set 2 -> Log PUSHUP Set 1 (21 reps)
  await session.eval(`window.__vitalxMock.pushBleLine('0,0.0,0.0,0.00,EXER,0,PUSHUP,40,0,0,0,3.1,0,0')`);
  await session.eval(`window.__vitalxMock.pushBleLine('144,24.0,98.0,1.30,RECO,78,PUSHUP,40,144,25,44,3.1,89,78')`);
  await session.setInputValue('#inpRepsDone', 22);
  await session.click('#btnSaveSetTag'); // PUSHUP Set 1 baseline

  await session.eval(`window.__vitalxMock.pushBleLine('0,0.0,0.0,0.00,EXER,0,PUSHUP,42,0,0,0,4.2,0,0')`);
  await session.setInputValue('#inpRepsDone', 21);
  await session.setInputValue('#inpRpe', 7);
  await session.setInputValue('#selReady', '1');
  await session.setInputValue('#inpRestOverride', 78);
  await session.click('#btnSaveSetTag'); // Logs PUSHUP Set 1

  // Export Sets CSV and verify 24-column real_user_session output
  await session.click('#btnExportSets');
  await session.eval('new Promise((r) => setTimeout(r, 60))');

  const downloads = await session.eval('window.__vitalxMock.state.downloads');
  assert.ok(downloads.length >= 1, 'Expected Sets CSV download after 4-set workout');
  const lines = downloads[0].content.trim().split('\n');
  assert.equal(lines.length, 4, `Expected 3 logged sets + header, got ${lines.length - 1}`);
  assert.equal(lines[0].split(',').length, 24);
  for (let i = 1; i < lines.length; i++) {
    const cols = lines[i].split(',');
    assert.equal(cols.length, 24);
    assert.equal(cols[1], 'real_user_session');
  }
  assert.deepEqual(session.pageErrors, []);
});

test('t4_s2_browser_dual_client_ios_audio_and_desktop_debounced_ctrl', SKIP_OPT, async (t) => {
  const session = await launchHeadlessBrowserSession();
  t.after(async () => session.close());

  // 1. Unlock audio via iOS Bluefy banner, verify ChimeEngine runs & recovers from suspended state
  await session.click('#btnUnlockAudioBanner');
  await session.eval('new Promise((r) => setTimeout(r, 50))');
  assert.equal(await session.text('#btnAudioToggle'), 'Audio: On');

  // 2. Connect BLE and stream telemetry while exercising 350ms client debounce
  await session.click('#btnBleConnect');
  await session.eval('new Promise((r) => setTimeout(r, 60))');
  await session.click('#btnCmdExer');
  await session.click('#btnCmdReco'); // within < 300ms client debounce -> ignored by 300ms throttle
  await session.eval('new Promise((r) => setTimeout(r, 340))');
  await session.click('#btnCmdReco'); // accepted after debounce window
  await session.eval('new Promise((r) => setTimeout(r, 50))');

  const sent = await session.eval('window.__vitalxMock.state.bleSentCommands.map((c) => c.cmd)');
  assert.deepEqual(sent, ['E', 'R']);

  // 3. Verify live RECO countdown + TFT mirror + BLE disconnect recovery
  await session.eval(`window.__vitalxMock.pushBleLine('128,24.0,98.2,1.35,RECO,3,PULLUP,35,156,22,40,1.2,89,96')`);
  await session.eval(`window.__vitalxMock.pushBleLine('124,25.0,98.3,1.38,RECO,2,PULLUP,35,156,22,40,1.2,90,96')`);
  const oscCount = await session.eval('window.__vitalxMock.state.audioOscStarts');
  assert.ok(oscCount >= 2, `Expected audio chimes on RECO checkpoint/countdown, got ${oscCount}`);

  await session.eval('window.__vitalxMock.triggerBleDisconnect()');
  await session.eval('new Promise((r) => setTimeout(r, 50))');
  assert.equal(await session.text('#connStatus'), 'BLE DROPPED');
  assert.deepEqual(session.pageErrors, []);
});

test('t4_s4_browser_usb_serial_failsafe_legacy_12field_replay_and_isolation', SKIP_OPT, async (t) => {
  const session = await launchHeadlessBrowserSession();
  t.after(async () => session.close());

  // 1. Connect USB-C Serial (115200, DTR=1 RTS=0), start recording, receive packets, export stream CSV
  await session.click('#btnSerialConnect');
  await session.eval('new Promise((r) => setTimeout(r, 170))');
  await session.click('#btnRecordToggle');
  await session.eval(`window.__vitalxMock.pushSerialChunk('#VITALX_BOOT_HEAP:182000 CANVAS:OK\\n#VITALX_V2.2_READY:BPM,HRV,SpO2,PI,State,RestSec,ExType,TUT,CleanPeak,HRR30,HRR60,CVDrift,SQI,MLRest\\n')`);
  await session.eval(`window.__vitalxMock.pushSerialChunk('70,51.0,98.5,1.42,REST,0,PULLUP,0,0,0,0,0.0,92,0\\n')`);
  await session.eval(`window.__vitalxMock.pushSerialChunk('138,24.0,98.0,1.30,RECO,62,PULLUP,34,155,20,0,0.8,87,94\\n')`);
  await session.eval('new Promise((r) => setTimeout(r, 60))');

  await session.click('#btnExportTelemetry');
  await session.eval('new Promise((r) => setTimeout(r, 60))');
  const dlStream = await session.eval('window.__vitalxMock.state.downloads');
  assert.equal(dlStream.length, 1);
  assert.match(dlStream[0].filename, /^vitalx_telemetry_.*\.csv$/);

  // 2. Disconnect serial and upload a legacy 12-field exported stream CSV for Replay
  await session.click('#btnSerialConnect');
  await session.eval('new Promise((r) => setTimeout(r, 80))');
  await session.eval('window.__vitalxMock.clearDownloads(); window.__vitalxMock.clearDialogs();');

  const legacyCsv = [
    'timestamp_iso,elapsed_s,BPM,HRV,SpO2,PI,State,RestSec,ExType,TUT,CleanPeak,HRR30,HRR60,CVDrift,source',
    '2026-12-05T10:00:00.000Z,0.00,72,48.0,98.5,1.50,REST,0,PUSHUP,0,0,0,0,0.0,serial',
    '2026-12-05T10:00:00.500Z,0.50,148,22.0,98.0,1.25,RECO,75,PUSHUP,38,154,24,40,1.2,serial',
    '2026-12-05T10:01:20.000Z,80.00,0,0.0,0.0,0.00,EXER,0,PUSHUP,15,0,0,0,1.5,serial',
  ].join('\n');

  await session.uploadCsv('#csvReplayInput', 'legacy_stream.csv', legacyCsv);
  await session.eval('new Promise((r) => setTimeout(r, 120))');
  await session.click('#btnReplayPlayPause'); // Pause for deterministic scrub

  const connStatus = await session.text('#connStatus');
  assert.ok(connStatus.includes('REPLAY (3 frames)'), `Expected REPLAY (3 frames), got ${connStatus}`);

  // Scrub to frame 1 (RECO) -> verify SQI=80% preserved & save Set 1 baseline
  await session.eval(`(() => { const s = document.getElementById('replayScrub'); s.value = '1'; s.dispatchEvent(new Event('input', { bubbles: true })); })()`);
  await session.eval('new Promise((r) => setTimeout(r, 40))');
  const sqiTxt = await session.text('#sqiNumText');
  assert.ok(sqiTxt.includes('SQI 80%'), `Expected legacy 12-field stream CSV to preserve SQI 80%, got ${sqiTxt}`);
  await session.click('#btnSaveSetTag'); // Save Set 1 baseline

  // Scrub to frame 2 (EXER) -> promotes Set 1 -> log Set 1 outcome -> export
  await session.eval(`(() => { const s = document.getElementById('replayScrub'); s.value = '2'; s.dispatchEvent(new Event('input', { bubbles: true })); })()`);
  await session.eval('new Promise((r) => setTimeout(r, 40))');
  await session.click('#btnSaveSetTag'); // Log Set 1 outcome in replay
  await session.eval('new Promise((r) => setTimeout(r, 40))');
  await session.click('#btnExportSets');
  await session.eval('new Promise((r) => setTimeout(r, 50))');
  const res = await session.eval('({ downloads: window.__vitalxMock.state.downloads, dialogs: window.__vitalxMock.state.dialogs })');
  if (res.downloads.length > 0) {
    assert.ok(res.downloads[0].content.includes(',replay_demo,'), 'Replay CSV export must not tag real_user_session');
  } else {
    assert.ok(res.dialogs.some((d) => /demo|replay/i.test(d.message)));
  }
  assert.deepEqual(session.pageErrors, []);
});
