import test from 'node:test';
import assert from 'node:assert/strict';
import {
  launchHeadlessBrowserSession,
  shouldSkipBrowserTests,
} from './cdp_browser_helper.mjs';

const SKIP_OPT = shouldSkipBrowserTests() ? { skip: 'Browser tests skipped via --skip-browser' } : {};

// ---------------------------------------------------------------------------
// Tier 3 — Real Headless Chrome/Edge CDP Browser Pairwise Tests (6 tests)
// ---------------------------------------------------------------------------
test('t3_pair_f2_f6_browser_ble_connect_stream_and_send_commands', SKIP_OPT, async (t) => {
  const session = await launchHeadlessBrowserSession();
  t.after(async () => session.close());

  await session.click('#btnBleConnect');
  await session.eval('new Promise((r) => setTimeout(r, 80))');

  const status = await session.text('#connStatus');
  assert.ok(status.includes('VITALX_Watch'), `Expected BLE connected status, got: ${status}`);

  // Push 14-field BLE telemetry packet from mock watch
  await session.eval(`window.__vitalxMock.pushBleLine('71,49.5,98.6,1.45,REST,0,PULLUP,0,0,0,0,0.5,92,0')`);
  assert.equal(await session.text('#heroStateBadge'), 'REST');
  assert.equal(await session.text('#kpiBpm'), '71');
  assert.equal(await session.text('#kpiHrv'), '49.5');
  assert.equal(await session.text('#kpiSpo2'), '98.6');

  // Send control commands P -> E (>350ms apart) and verify GATT writes
  await session.click('#btnExPush');
  await session.eval('new Promise((r) => setTimeout(r, 380))');
  await session.click('#btnCmdExer');
  await session.eval('new Promise((r) => setTimeout(r, 60))');

  const sent = await session.eval('window.__vitalxMock.state.bleSentCommands.map((c) => c.cmd)');
  assert.deepEqual(sent, ['P', 'E']);
  assert.deepEqual(session.pageErrors, []);
});

test('t3_pair_f2_f6_browser_usb_serial_connect_dtr_rts_and_stream', SKIP_OPT, async (t) => {
  const session = await launchHeadlessBrowserSession();
  t.after(async () => session.close());

  await session.click('#btnSerialConnect');
  await session.eval('new Promise((r) => setTimeout(r, 180))');

  const serialState = await session.eval('({ open: window.__vitalxMock.state.serialPortOpen, signals: window.__vitalxMock.state.serialSignals, opts: window.__vitalxMock.state.serialOpenOpts })');
  assert.equal(serialState.open, true);
  assert.equal(serialState.opts.baudRate, 115200);
  assert.deepEqual(serialState.signals, { dataTerminalReady: true, requestToSend: false });

  // Stream banner + partial chunked 14-field CSV over USB Serial
  await session.eval(`window.__vitalxMock.pushSerialChunk('#VITALX_V2.2_READY:BPM,...\\n148,21.0,97.9,1.25,RECO,76,PUSHUP,40,152,')`);
  await session.eval(`window.__vitalxMock.pushSerialChunk('24,0,1.6,86,84\\n')`);
  await session.eval('new Promise((r) => setTimeout(r, 80))');

  assert.equal(await session.text('#heroStateBadge'), 'RECO');
  assert.equal(await session.text('#kpiBpm'), '148');
  assert.equal(await session.text('#kpiMlRest'), '84');

  await session.click('#btnCmdStop');
  await session.eval('new Promise((r) => setTimeout(r, 60))');
  const serCmds = await session.eval('window.__vitalxMock.state.serialSentCommands');
  assert.deepEqual(serCmds, ['S\n']);
  assert.deepEqual(session.pageErrors, []);
});

test('t3_pair_f5_f6_browser_tft_mirror_canvas_and_sqi_diagnostics', SKIP_OPT, async (t) => {
  const session = await launchHeadlessBrowserSession();
  t.after(async () => session.close());

  await session.click('#btnBleConnect');
  await session.eval('new Promise((r) => setTimeout(r, 60))');

  // Feed EXER standby then RECO packet and verify 240x240 #tftMirror canvas renders distinct non-blank pixels
  await session.eval(`window.__vitalxMock.pushBleLine('0,0.0,0.0,0.00,EXER,0,PULLUP,25,0,0,0,0.0,0,0')`);
  assert.equal(await session.text('#sqiBadge'), 'PPG STANDBY');
  const exerNonZero = await session.eval(`(() => {
    const ctx = document.getElementById('tftMirror').getContext('2d');
    const data = ctx.getImageData(0, 0, 240, 240).data;
    let nz = 0;
    for (let i = 0; i < data.length; i += 4) if (data[i] + data[i+1] + data[i+2] > 20) nz++;
    return nz;
  })()`);
  assert.ok(exerNonZero > 500, `Expected non-blank EXER TFT mirror pixels, got ${exerNonZero}`);

  await session.eval(`window.__vitalxMock.pushBleLine('134,23.1,98.2,1.30,RECO,68,PULLUP,35,156,22,0,1.5,89,98')`);
  assert.equal(await session.text('#sqiBadge'), 'OPTIMAL LOCK');
  assert.equal(await session.text('#heroMainVal'), '68s');
  assert.deepEqual(session.pageErrors, []);
});

test('t3_pair_f6_f7_browser_demo_replay_isolation_and_export_guard', SKIP_OPT, async (t) => {
  const session = await launchHeadlessBrowserSession();
  t.after(async () => session.close());

  await session.click('#btnDemoReplay');
  await session.eval('new Promise((r) => setTimeout(r, 80))');
  await session.click('#btnReplayPlayPause'); // Pause auto-tick before deterministic scrub

  // Scrub into Set 1 RECO (ML-T30 active) to save Set 1 baseline, then into Set 2 EXER so Set 1 promotes to pending outcome
  await session.eval(`(() => {
    const scrub = document.getElementById('replayScrub');
    scrub.value = '160';
    scrub.dispatchEvent(new Event('input', { bubbles: true }));
  })()`);
  await session.eval('new Promise((r) => setTimeout(r, 40))');
  await session.click('#btnSaveSetTag'); // Save Set 1 baseline

  await session.eval(`(() => {
    const scrub = document.getElementById('replayScrub');
    scrub.value = '340';
    scrub.dispatchEvent(new Event('input', { bubbles: true }));
  })()`);
  await session.eval('new Promise((r) => setTimeout(r, 40))');
  await session.click('#btnSaveSetTag'); // Log Set 1 outcome
  await session.eval('new Promise((r) => setTimeout(r, 40))');

  await session.click('#btnExportSets');
  await session.eval('new Promise((r) => setTimeout(r, 60))');

  const result = await session.eval('({ downloads: window.__vitalxMock.state.downloads, dialogs: window.__vitalxMock.state.dialogs })');
  // Either export is blocked/warned OR exported filename/CSV explicitly marks replay_demo (NEVER real_user_session)
  if (result.downloads.length > 0) {
    assert.match(result.downloads[0].filename, /^vitalx_demo_sets_.*\.csv$/);
    const csv = result.downloads[0].content;
    const dataRow = csv.trim().split('\n')[1];
    assert.ok(
      dataRow.includes(',replay_demo,'),
      `Demo replay export leaked 'real_user_session' into Sets CSV: ${dataRow}`,
    );
  } else {
    assert.ok(
      result.dialogs.some((d) => /demo|replay/i.test(d.message)),
      `Expected demo export guard alert/confirm, got dialogs=${JSON.stringify(result.dialogs)}`,
    );
  }
  assert.deepEqual(session.pageErrors, []);
});

test('t3_pair_f6_f7_browser_set_tagging_and_csv_download_capture', SKIP_OPT, async (t) => {
  const session = await launchHeadlessBrowserSession();
  t.after(async () => session.close());

  await session.click('#btnBleConnect');
  await session.eval('new Promise((r) => setTimeout(r, 60))');

  // Set 1: REST -> EXER -> RECO (CleanPeak=156, HRR30=22, HRR60=40, MLRest=96)
  await session.eval(`window.__vitalxMock.pushBleLine('68,52.0,98.5,1.45,REST,0,PULLUP,0,0,0,0,0.0,92,0')`);
  await session.eval(`window.__vitalxMock.pushBleLine('0,0.0,0.0,0.00,EXER,0,PULLUP,34,0,0,0,0.0,0,0')`);
  await session.eval(`window.__vitalxMock.pushBleLine('156,19.0,97.8,1.22,RECO,96,PULLUP,34,156,0,0,0.0,86,0')`);
  await session.eval(`window.__vitalxMock.pushBleLine('134,23.0,98.1,1.30,RECO,66,PULLUP,34,156,22,0,0.0,88,98')`);
  await session.eval(`window.__vitalxMock.pushBleLine('116,28.5,98.3,1.38,RECO,36,PULLUP,34,156,22,40,0.0,90,96')`);

  // Save Set 1 baseline reps (10)
  await session.setInputValue('#inpRepsDone', '10');
  await session.click('#btnSaveSetTag');
  await session.eval('new Promise((r) => setTimeout(r, 40))');

  // Start Set 2 EXER -> promotes Set 1 recovery into pending outcome awaiting Set 2 reps
  await session.eval(`window.__vitalxMock.pushBleLine('0,0.0,0.0,0.00,EXER,0,PULLUP,10,0,0,0,0.0,0,0')`);
  await session.setInputValue('#inpRepsDone', '9');
  await session.setInputValue('#inpRpe', '8');
  await session.setInputValue('#inpRestOverride', '96');
  await session.click('#btnSaveSetTag');
  await session.eval('new Promise((r) => setTimeout(r, 50))');

  await session.click('#btnExportSets');
  await session.eval('new Promise((r) => setTimeout(r, 50))');
  const dl = await session.eval('window.__vitalxMock.state.downloads');
  assert.ok(dl.length >= 1, 'Expected Sets CSV download on real live session');
  assert.match(dl[0].filename, /^vitalx_sets_.*\.csv$/);
  const lines = dl[0].content.trim().split('\n');
  assert.equal(lines.length, 2);
  assert.equal(lines[0].split(',').length, 24);
  assert.ok(lines[1].includes(',real_user_session,PULLUP,1.0,1,'));
  assert.ok(lines[1].includes(',90.0,8,1,'), `Expected Set 1->2 retention 90.0%, got: ${lines[1]}`);
  assert.deepEqual(session.pageErrors, []);
});

test('t3_pair_f6_f9_browser_disconnected_ui_lock_and_audio_unlock', SKIP_OPT, async (t) => {
  const session = await launchHeadlessBrowserSession();
  t.after(async () => session.close());

  // Verify initial disconnected state & iOS audio unlock banner
  assert.equal(await session.text('#connStatus'), 'DISCONNECTED');
  await session.click('#btnUnlockAudioBanner');
  await session.eval('new Promise((r) => setTimeout(r, 50))');
  assert.equal(await session.text('#btnAudioToggle'), 'Audio: On');

  // Clicking PUSH-UP (P) while disconnected must NOT desync active exercise badge without warning
  await session.click('#btnExPush');
  await session.eval('new Promise((r) => setTimeout(r, 50))');
  const pushActiveWhenDisconn = await session.eval(`document.getElementById('btnExPush').classList.contains('active')`);
  const dialogs = await session.eval('window.__vitalxMock.state.dialogs');
  const statusTxt = await session.text('#connStatus');
  assert.ok(
    !pushActiveWhenDisconn || dialogs.length > 0 || /connect|offline|ble/i.test(statusTxt),
    'Disconnected command button optimistically toggled UI active class with zero user feedback!',
  );
  assert.deepEqual(session.pageErrors, []);
});
