import {
  BLE_CONFIG,
  parseTelemetryLine,
  parseCsvReplayText,
  diagnoseSignalQuality,
  buildTelemetryCsv,
  buildSetsCsv,
  generateDemoReplaySession,
  formatLocalDate,
  createSetTaggingState,
  resetSetTaggingState,
  stepSetTagging,
  commitSetLog,
} from './telemetry_core.js';

// Cross-browser rounded-rectangle path helper (iOS < 15.4 WKWebView / Bluefy safe)
function traceRoundRect(ctx, x, y, w, h, r) {
  const rad = Math.min(r, w / 2, h / 2);
  ctx.beginPath();
  if (typeof ctx.roundRect === 'function') {
    ctx.roundRect(x, y, w, h, rad);
    return;
  }
  ctx.moveTo(x + rad, y);
  ctx.arcTo(x + w, y, x + w, y + h, rad);
  ctx.arcTo(x + w, y + h, x, y + h, rad);
  ctx.arcTo(x, y + h, x, y, rad);
  ctx.arcTo(x, y, x + w, y, rad);
  ctx.closePath();
}

// ============================================================================
// WEB AUDIO CHIME ENGINE (iOS Bluefy / Safari Safe Unlock)
// ============================================================================
class ChimeEngine {
  constructor() {
    this.ctx = null;
    this.unlocked = false;
    this.muted = false;
  }

  async unlock() {
    try {
      const AudioCtx = window.AudioContext || window.webkitAudioContext;
      if (!AudioCtx) return false;
      if (!this.ctx) this.ctx = new AudioCtx();
      if (this.ctx.state !== 'running') {
        await this.ctx.resume();
      }
      // Prime silent buffer for iOS WebKit unlock
      const buf = this.ctx.createBuffer(1, 1, 22050);
      const src = this.ctx.createBufferSource();
      src.buffer = buf;
      src.connect(this.ctx.destination);
      src.start(0);
      this.unlocked = true;
      return true;
    } catch {
      return false;
    }
  }

  playTone(freq, durSec = 0.14, delaySec = 0, type = 'sine', gainPeak = 0.22) {
    if (!this.unlocked || this.muted || !this.ctx) return;
    if (this.ctx.state !== 'running') {
      this.ctx.resume().catch(() => {});
    }
    const now = this.ctx.currentTime + delaySec;
    const osc = this.ctx.createOscillator();
    const gain = this.ctx.createGain();
    osc.type = type;
    osc.frequency.setValueAtTime(freq, now);
    gain.gain.setValueAtTime(0.001, now);
    gain.gain.exponentialRampToValueAtTime(gainPeak, now + 0.015);
    gain.gain.exponentialRampToValueAtTime(0.001, now + durSec);
    osc.connect(gain);
    gain.connect(this.ctx.destination);
    osc.start(now);
    osc.stop(now + durSec + 0.02);
  }

  play(kind) {
    if (!this.unlocked || this.muted) return;
    if (kind === 'exerStart') {
      this.playTone(523.25, 0.12, 0, 'triangle');
      this.playTone(659.25, 0.16, 0.12, 'triangle');
    } else if (kind === 'recoStart') {
      this.playTone(659.25, 0.12, 0, 'sine');
      this.playTone(493.88, 0.18, 0.12, 'sine');
    } else if (kind === 'checkpoint') {
      this.playTone(783.99, 0.11, 0, 'sine', 0.16);
      this.playTone(987.77, 0.14, 0.11, 'sine', 0.16);
    } else if (kind === 'countdown') {
      this.playTone(880, 0.08, 0, 'sine', 0.18);
    } else if (kind === 'ready') {
      this.playTone(587.33, 0.14, 0, 'triangle', 0.25);
      this.playTone(783.99, 0.14, 0.14, 'triangle', 0.25);
      this.playTone(1174.66, 0.28, 0.28, 'triangle', 0.25);
    }
  }
}

// ============================================================================
// APPLICATION STATE
// ============================================================================
const chime = new ChimeEngine();
const appState = {
  connType: 'none', // 'none' | 'ble' | 'serial' | 'replay'
  bleConnecting: false,
  bleDevice: null,
  bleTelemChar: null,
  bleCtrlChar: null,
  serialConnecting: false,
  serialPort: null,
  serialReader: null,
  serialWriter: null,
  serialKeepReading: false,
  toastTimer: null,
  pendingExport: null,
  clearSetsArmTimer: null,

  recording: false,
  recordedStream: [],
  loggedSets: [],
  layoutMode: 'auto', // 'auto' | 'mobile' | 'desktop'

  latest: null,
  lastCmdSentMs: 0,

  // Pure set-tagging & recovery state machine
  tagState: createSetTaggingState(),
  userEditedRest: false,

  // Rolling 180-sample history for live charts
  history: [],

  // Replay engine
  replayFrames: [],
  replayIdx: 0,
  replayPlaying: false,
  replaySpeed: 5,
  replayTimer: null,
};

// ============================================================================
// DOM REFERENCES
// ============================================================================
const $ = (id) => document.getElementById(id);
const el = {
  connDot: $('connDot'),
  connStatus: $('connStatus'),
  btnBleConnect: $('btnBleConnect'),
  btnSerialConnect: $('btnSerialConnect'),
  btnDemoReplay: $('btnDemoReplay'),
  csvReplayInput: $('csvReplayInput'),
  btnAudioToggle: $('btnAudioToggle'),
  btnRecordToggle: $('btnRecordToggle'),
  btnModeToggle: $('btnModeToggle'),
  audioBanner: $('audioBanner'),
  btnUnlockAudioBanner: $('btnUnlockAudioBanner'),
  statusToast: $('statusToast'),

  heroCard: $('heroCard'),
  heroProgressFill: $('heroProgressFill'),
  heroStateBadge: $('heroStateBadge'),
  heroMainVal: $('heroMainVal'),
  heroSubText: $('heroSubText'),
  btnExPull: $('btnExPull'),
  btnExPush: $('btnExPush'),
  sqiDiagBox: $('sqiDiagBox'),
  sqiBadge: $('sqiBadge'),
  sqiNumText: $('sqiNumText'),
  sqiBarFill: $('sqiBarFill'),
  sqiHintText: $('sqiHintText'),

  tftMirror: $('tftMirror'),
  tftModeLabel: $('tftModeLabel'),

  replayBar: $('replayBar'),
  btnReplayPlayPause: $('btnReplayPlayPause'),
  selReplaySpeed: $('selReplaySpeed'),
  replayScrub: $('replayScrub'),
  replayTimeLbl: $('replayTimeLbl'),
  btnReplayClose: $('btnReplayClose'),

  kpiBpm: $('kpiBpm'),
  kpiHrv: $('kpiHrv'),
  kpiSpo2: $('kpiSpo2'),
  kpiPeak: $('kpiPeak'),
  kpiHrrUnit: $('kpiHrrUnit'),
  kpiMlRest: $('kpiMlRest'),
  kpiDrift: $('kpiDrift'),
  kpiTutUnit: $('kpiTutUnit'),

  chartHr: $('chartHr'),
  chartSqi: $('chartSqi'),
  chartHrMeta: $('chartHrMeta'),
  chartSqiMeta: $('chartSqiMeta'),

  recCountPill: $('recCountPill'),
  btnExportSets: $('btnExportSets'),
  btnCopySets: $('btnCopySets'),
  btnExportTelemetry: $('btnExportTelemetry'),
  btnClearSets: $('btnClearSets'),
  exportModal: $('exportModal'),
  exportModalFilename: $('exportModalFilename'),
  exportModalNote: $('exportModalNote'),
  exportModalText: $('exportModalText'),
  btnExportShare: $('btnExportShare'),
  btnExportCopy: $('btnExportCopy'),
  btnExportDirectDl: $('btnExportDirectDl'),
  btnExportModalClose: $('btnExportModalClose'),
  setTagHint: $('setTagHint'),
  inpRepsDone: $('inpRepsDone'),
  inpRpe: $('inpRpe'),
  selReady: $('selReady'),
  inpRestOverride: $('inpRestOverride'),
  btnSaveSetTag: $('btnSaveSetTag'),
  setsTableBody: $('setsTableBody'),
};

function showStatusToast(msg, level = 'info', ms = 3200) {
  if (!el.statusToast) return;
  if (appState.toastTimer) clearTimeout(appState.toastTimer);
  el.statusToast.textContent = msg;
  el.statusToast.className = `status-toast ${level}`;
  appState.toastTimer = setTimeout(() => {
    el.statusToast.classList.add('hidden');
  }, ms);
}

function updateSetTagHint() {
  if (!el.setTagHint || !el.btnSaveSetTag) return;
  const ts = appState.tagState;
  if (ts.lastCompletedReco && !ts.lastCompletedReco.logged) {
    const r = ts.lastCompletedReco;
    el.btnSaveSetTag.textContent = 'Log Set Outcome';
    el.setTagHint.textContent = `Pending ${r.exType} recovery (Peak ${r.cleanPeak} BPM, Rest ${Math.max(30, r.restGivenSec)}s): enter NEXT set Reps, RPE & Ready, then click "Log Set Outcome".`;
    el.setTagHint.className = 'set-tag-hint pending';
  } else if (ts.activeReco && ts.activeReco.cleanPeak >= 85 && !ts.set1RepsByEx[ts.activeReco.exType]) {
    const ar = ts.activeReco;
    el.btnSaveSetTag.textContent = 'Save Set 1 Baseline';
    el.setTagHint.textContent = `Set 1 ${ar.exType} recovery active (Peak ${ar.cleanPeak} BPM): enter Set 1 Reps & click "Save Set 1 Baseline", then start Set 2 (E).`;
    el.setTagHint.className = 'set-tag-hint baseline';
  } else if (ts.activeReco && ts.set1RepsByEx[ts.activeReco.exType]) {
    const ar = ts.activeReco;
    const base = ts.set1RepsByEx[ar.exType];
    el.btnSaveSetTag.textContent = 'Log Set Outcome';
    el.setTagHint.textContent = `${ar.exType} Set 1 baseline = ${base} reps. Finish resting, start next set (E), then log this set's outcome after the next set.`;
    el.setTagHint.className = 'set-tag-hint';
  } else {
    el.btnSaveSetTag.textContent = 'Log Set Outcome';
    el.setTagHint.textContent = 'Complete Set 1 (E -> R) with CleanPeak >= 85 BPM, save Set 1 baseline reps, then log Set k outcome after Set k+1.';
    el.setTagHint.className = 'set-tag-hint';
  }
}

// ============================================================================
// CONNECTION STATUS & CONTROL COMMAND DISPATCHER
// ============================================================================
function setConnStatus(type, label) {
  appState.connType = type;
  el.connStatus.textContent = label;
  el.connStatus.className = 'status-pill';
  if (type === 'ble' || type === 'serial') {
    el.connStatus.classList.add('connected');
    el.connDot.style.background = 'var(--emerald)';
    el.tftModeLabel.textContent = type === 'ble' ? 'BLE LIVE' : 'USB-C LIVE';
  } else if (type === 'replay') {
    el.connStatus.classList.add('replay');
    el.connDot.style.background = 'var(--purple)';
    el.tftModeLabel.textContent = 'REPLAY SIM';
  } else {
    el.connDot.style.background = 'var(--muted)';
    el.tftModeLabel.textContent = 'IDLE';
  }
  const setBtnLabel = (btn, text) => {
    const lbl = btn?.querySelector?.('.btn-label');
    if (lbl) lbl.textContent = text;
    else if (btn) btn.textContent = text;
  };
  setBtnLabel(el.btnBleConnect, type === 'ble' ? 'Disconnect BLE' : 'Connect BLE');
  setBtnLabel(el.btnSerialConnect, type === 'serial' ? 'Disconnect USB' : 'USB Serial');
}

async function sendWatchCommand(cmd) {
  if (!BLE_CONFIG.validCommands.includes(cmd)) return;
  const now = Date.now();
  if (now - appState.lastCmdSentMs < 300) return; // client debounce
  appState.lastCmdSentMs = now;

  // Auto-unlock Web Audio on first user button gesture (essential for iOS Bluefy)
  if (!chime.unlocked) {
    await handleAudioUnlock();
  }

  if (appState.connType !== 'ble' && appState.connType !== 'serial') {
    showStatusToast(
      appState.connType === 'replay'
        ? `Replay mode is read-only — connect BLE or USB Serial to send "${cmd}".`
        : `Watch not connected — connect BLE or USB Serial first.`,
      'warn'
    );
    return;
  }

  const bytes = new TextEncoder().encode(cmd);
  let writeOk = false;

  if (appState.connType === 'ble' && appState.bleCtrlChar) {
    try {
      if (typeof appState.bleCtrlChar.writeValueWithoutResponse === 'function') {
        await appState.bleCtrlChar.writeValueWithoutResponse(bytes);
      } else if (typeof appState.bleCtrlChar.writeValueWithResponse === 'function') {
        await appState.bleCtrlChar.writeValueWithResponse(bytes);
      } else {
        await appState.bleCtrlChar.writeValue(bytes);
      }
      writeOk = true;
    } catch {
      try {
        if (typeof appState.bleCtrlChar.writeValueWithResponse === 'function') {
          await appState.bleCtrlChar.writeValueWithResponse(bytes);
        } else {
          await appState.bleCtrlChar.writeValue(bytes);
        }
        writeOk = true;
      } catch (err) {
        console.warn('BLE command write failed:', err);
        showStatusToast(`BLE write failed for "${cmd}".`, 'danger');
      }
    }
  } else if (appState.connType === 'serial' && appState.serialWriter) {
    try {
      await appState.serialWriter.write(new TextEncoder().encode(cmd + '\n'));
      writeOk = true;
    } catch (err) {
      console.warn('Serial command write failed:', err);
      showStatusToast(`USB Serial write failed for "${cmd}".`, 'danger');
    }
  } else {
    showStatusToast('Watch control channel not ready.', 'warn');
  }

  if (!writeOk) return;

  if (cmd === 'U') {
    el.btnExPull.classList.add('active');
    el.btnExPush.classList.remove('active');
  } else if (cmd === 'P') {
    el.btnExPush.classList.add('active');
    el.btnExPull.classList.remove('active');
  } else if (cmd === 'T') {
    resetSetTaggingState(appState.tagState);
    persistBaselines();
    appState.userEditedRest = false;
    updateSetTagHint();
    showStatusToast('Session reset (T) sent to watch.', 'info');
  }
}

// ============================================================================
// WEB BLUETOOTH CONNECTION (iPhone Bluefy + Windows Chrome)
// ============================================================================
async function disconnectBle() {
  if (appState.bleDevice) {
    try { appState.bleDevice.gatt.disconnect(); } catch {}
  }
  appState.bleDevice = null;
  appState.bleTelemChar = null;
  appState.bleCtrlChar = null;
  if (appState.connType === 'ble') {
    setConnStatus('none', 'DISCONNECTED');
  }
}

async function disconnectSerial() {
  appState.serialKeepReading = false;
  try { if (appState.serialReader) await appState.serialReader.cancel(); } catch {}
  try { if (appState.serialWriter) appState.serialWriter.releaseLock(); } catch {}
  try { if (appState.serialPort) await appState.serialPort.close(); } catch {}
  appState.serialPort = null;
  appState.serialReader = null;
  appState.serialWriter = null;
  if (appState.connType === 'serial') {
    setConnStatus('none', 'DISCONNECTED');
  }
}

async function toggleBle() {
  if (appState.bleConnecting) return;
  if (appState.connType === 'ble' && appState.bleDevice) {
    await disconnectBle();
    return;
  }

  if (!navigator.bluetooth) {
    showStatusToast('Web Bluetooth is not available in this browser. Use Chrome on Windows/Android or Bluefy on iPhone (over HTTPS).', 'warn', 4500);
    return;
  }

  appState.bleConnecting = true;
  el.btnBleConnect.disabled = true;
  let device = null;

  try {
    stopReplay();
    await disconnectSerial();
    setConnStatus('none', 'SCANNING...');
    device = await navigator.bluetooth.requestDevice({
      filters: [{ name: BLE_CONFIG.deviceName }, { services: [BLE_CONFIG.serviceUuid] }],
      optionalServices: [BLE_CONFIG.serviceUuid],
    });

    device.addEventListener('gattserverdisconnected', () => {
      if (appState.bleDevice !== device) return;
      appState.bleDevice = null;
      appState.bleTelemChar = null;
      appState.bleCtrlChar = null;
      if (appState.connType === 'ble') {
        setConnStatus('none', 'BLE DROPPED');
        showStatusToast('BLE connection dropped.', 'warn');
      }
    });

    const server = await device.gatt.connect();
    const service = await server.getPrimaryService(BLE_CONFIG.serviceUuid);
    const telemChar = await service.getCharacteristic(BLE_CONFIG.telemetryUuid);
    const ctrlChar = await service.getCharacteristic(BLE_CONFIG.controlUuid);

    await telemChar.startNotifications();
    // The 'gattserverdisconnected' handler ignores events until bleDevice is committed below,
    // so re-check the link here instead of reporting a dead connection as connected.
    if (!device.gatt.connected) {
      throw new Error('BLE link dropped during GATT setup');
    }
    const decoder = new TextDecoder('utf-8');
    telemChar.addEventListener('characteristicvaluechanged', (ev) => {
      const line = decoder.decode(ev.target.value);
      const pkt = parseTelemetryLine(line, Date.now());
      if (pkt) ingestPacket(pkt, 'ble');
    });

    appState.bleDevice = device;
    appState.bleTelemChar = telemChar;
    appState.bleCtrlChar = ctrlChar;
    setConnStatus('ble', `BLE: ${device.name || 'VITALX_Watch'}`);
    showStatusToast(`Connected to ${device.name || 'VITALX_Watch'} via BLE.`, 'good');
  } catch (err) {
    console.warn('BLE connect canceled/failed:', err);
    if (device?.gatt?.connected) {
      try { device.gatt.disconnect(); } catch {}
    }
    appState.bleDevice = null;
    appState.bleTelemChar = null;
    appState.bleCtrlChar = null;
    setConnStatus('none', 'DISCONNECTED');
    showStatusToast('BLE connection canceled or failed.', 'warn');
  } finally {
    appState.bleConnecting = false;
    el.btnBleConnect.disabled = false;
  }
}

// ============================================================================
// WEB SERIAL USB-C FAILSAFE (ESP32-S3 TinyUSB CDC: DTR=true, RTS=false)
// ============================================================================
async function toggleSerial() {
  if (appState.serialConnecting) return;
  if (appState.connType === 'serial') {
    await disconnectSerial();
    return;
  }

  if (!('serial' in navigator)) {
    showStatusToast('Web Serial requires Chrome/Edge on Desktop over HTTPS or localhost.', 'warn', 4500);
    return;
  }

  appState.serialConnecting = true;
  el.btnSerialConnect.disabled = true;
  let port = null;
  let reader = null;
  let readableClosed = null;

  try {
    stopReplay();
    await disconnectBle();
    port = await navigator.serial.requestPort();
    await port.open({ baudRate: 115200 });
    await new Promise((r) => setTimeout(r, 100));
    // Assert DTR=true so ESP32-S3 TinyUSB CDC starts streaming, RTS=false so board never resets!
    try {
      await port.setSignals({ dataTerminalReady: true, requestToSend: false });
    } catch (sigErr) {
      console.warn('setSignals not supported by adapter:', sigErr);
    }

    appState.serialPort = port;
    appState.serialWriter = port.writable ? port.writable.getWriter() : null;
    appState.serialKeepReading = true;
    setConnStatus('serial', 'USB-C SERIAL 115200');
    showStatusToast('Connected to VITALX_Watch via USB Serial.', 'good');

    const textDecoder = new TextDecoderStream();
    readableClosed = port.readable.pipeTo(textDecoder.writable).catch(() => {});
    reader = textDecoder.readable.getReader();
    appState.serialReader = reader;

    let buffer = '';
    while (appState.serialKeepReading) {
      const { value, done } = await reader.read();
      if (done) break;
      if (value) {
        buffer += value;
        const lines = buffer.split(/\r?\n/);
        buffer = lines.pop() || '';
        for (const ln of lines) {
          const pkt = parseTelemetryLine(ln, Date.now());
          if (pkt) ingestPacket(pkt, 'serial');
        }
      }
    }
  } catch (err) {
    console.warn('Web Serial error:', err);
    showStatusToast('USB Serial disconnected or failed.', 'warn');
  } finally {
    appState.serialKeepReading = false;
    try { if (reader) reader.releaseLock(); } catch {}
    try { if (readableClosed) await readableClosed; } catch {}
    try { if (appState.serialWriter) appState.serialWriter.releaseLock(); } catch {}
    try { if (port) await port.close(); } catch {}
    appState.serialPort = null;
    appState.serialReader = null;
    appState.serialWriter = null;
    appState.serialConnecting = false;
    el.btnSerialConnect.disabled = false;
    if (appState.connType === 'serial') {
      setConnStatus('none', 'DISCONNECTED');
    }
  }
}

// ============================================================================
// TELEMETRY INGESTION, CHIMES & ACTIVE RECOVERY TRACKER
// ============================================================================
function ingestPacket(pkt, source, { silent = false } = {}) {
  // Never let a late live BLE/Serial notification leak into an active Replay session
  // (or a stale Replay tick leak into a live session).
  if (appState.connType === 'replay' && source !== 'replay') return;
  if (source === 'replay' && appState.connType !== 'replay') return;

  const fullPkt = { ...pkt, source };
  appState.latest = fullPkt;

  // Replay frames are never recorded into the real telemetry stream
  if (!silent && appState.recording && source !== 'replay') {
    appState.recordedStream.push(fullPkt);
  }

  appState.history.push(fullPkt);
  if (appState.history.length > 180) appState.history.shift();

  const { events, restDisplaySec } = stepSetTagging(appState.tagState, fullPkt);

  if (events.includes('recoStart') && !appState.tagState.lastCompletedReco) {
    appState.userEditedRest = false;
  }
  if (!silent && events.includes('exerciseSwitched')) {
    showStatusToast('Exercise switched — previous unlogged recovery discarded to avoid cross-exercise pairing.', 'warn', 4200);
  }
  if (!silent) {
    for (const evt of events) {
      if (evt === 'exerStart' || evt === 'recoStart' || evt === 'checkpoint' || evt === 'countdown' || evt === 'ready') {
        chime.play(evt);
      }
    }
  }

  if (restDisplaySec !== null && !appState.userEditedRest && document.activeElement !== el.inpRestOverride) {
    el.inpRestOverride.value = String(restDisplaySec);
  }

  updateSetTagHint();
  renderUI(fullPkt);
}

// ============================================================================
// UI RENDERING (KPIs + SIGNAL QUALITY + 240x240 TFT MIRROR + CHARTS)
// ============================================================================
function renderUI(pkt) {
  // Hero card
  el.heroStateBadge.textContent = pkt.state;
  el.heroStateBadge.className = `state-badge ${pkt.state}`;
  if (el.heroCard) {
    el.heroCard.classList.remove('state-REST', 'state-EXER', 'state-RECO', 'state-NONE');
    el.heroCard.classList.add(`state-${pkt.state}`);
  }

  if (pkt.state === 'RECO') {
    el.heroMainVal.textContent = `${pkt.restSec}s`;
    el.heroMainVal.style.color = pkt.restSec <= 10 ? 'var(--emerald-hi)' : 'var(--amber-hi)';
    const mlTag = pkt.mlRest > 0 ? ` · TinyML Target ${pkt.mlRest}s` : ' · Base Checkpoint';
    el.heroSubText.textContent = `${pkt.bpm > 0 ? pkt.bpm : '--'} BPM · Peak ${pkt.cleanPeak || '--'}${mlTag}`;
    if (el.heroProgressFill) {
      const total = Math.max(pkt.mlRest || 90, pkt.restSec, 45);
      const pct = Math.max(0, Math.min(100, (1 - pkt.restSec / total) * 100));
      el.heroProgressFill.style.width = `${pct.toFixed(1)}%`;
      el.heroProgressFill.style.background = pkt.restSec <= 10 ? 'var(--emerald)' : 'var(--amber)';
    }
  } else if (pkt.state === 'EXER') {
    const m = String(Math.floor(pkt.tut / 60)).padStart(2, '0');
    const s = String(pkt.tut % 60).padStart(2, '0');
    el.heroMainVal.textContent = `${m}:${s}`;
    el.heroMainVal.style.color = 'var(--coral-hi)';
    el.heroSubText.textContent = pkt.bpm > 0
      ? `ACTIVE ${pkt.exType} · HR ${pkt.bpm} BPM`
      : `ACTIVE ${pkt.exType} · PPG STANDBY`;
    if (el.heroProgressFill) {
      const pct = Math.max(6, Math.min(100, (pkt.tut / 60) * 100));
      el.heroProgressFill.style.width = `${pct.toFixed(1)}%`;
      el.heroProgressFill.style.background = 'var(--coral)';
    }
  } else {
    el.heroMainVal.textContent = pkt.bpm > 0 ? `${pkt.bpm}` : '--';
    el.heroMainVal.style.color = 'var(--text)';
    el.heroSubText.textContent = pkt.state === 'REST'
      ? `READY · ${pkt.exType} · HRV ${pkt.hrv.toFixed(0)} ms`
      : 'Wear snug on inner forearm (2–3 cm above wrist crease)';
    if (el.heroProgressFill) {
      el.heroProgressFill.style.width = pkt.state === 'REST' ? `${Math.min(100, pkt.sqi)}%` : '0%';
      el.heroProgressFill.style.background = 'var(--emerald)';
    }
  }

  if (pkt.exType === 'PULLUP') {
    el.btnExPull.classList.add('active');
    el.btnExPush.classList.remove('active');
  } else {
    el.btnExPush.classList.add('active');
    el.btnExPull.classList.remove('active');
  }

  // Signal Quality & Wrist Placement Diagnostics
  const diag = diagnoseSignalQuality(pkt);
  el.sqiDiagBox.className = `sqi-diag ${diag.level}`;
  el.sqiBadge.textContent = diag.badge;
  el.sqiNumText.textContent = `SQI ${pkt.sqi}% · PI ${pkt.pi.toFixed(2)}%`;
  el.sqiBarFill.style.width = `${pkt.sqi}%`;
  el.sqiBarFill.style.background =
    diag.level === 'good' ? 'var(--emerald)' : diag.level === 'warn' ? 'var(--amber)' : 'var(--coral)';
  el.sqiHintText.textContent = diag.hint;

  // KPIs
  el.kpiBpm.textContent = pkt.bpm > 0 ? pkt.bpm : '--';
  el.kpiHrv.textContent = pkt.hrv > 0 ? pkt.hrv.toFixed(1) : '--';
  el.kpiSpo2.textContent = pkt.spo2 > 0 ? pkt.spo2.toFixed(1) : '--';
  el.kpiPeak.textContent = pkt.cleanPeak > 0 ? pkt.cleanPeak : '--';
  const hrrTxt = pkt.hrr60 ? `-${pkt.hrr60} @60s` : pkt.hrr30 ? `-${pkt.hrr30} @30s` : 'bpm';
  el.kpiHrrUnit.textContent = hrrTxt;
  el.kpiMlRest.textContent = pkt.mlRest > 0 ? pkt.mlRest : '--';
  el.kpiDrift.textContent = `${pkt.cvDrift >= 0 ? '+' : ''}${pkt.cvDrift.toFixed(1)}`;
  el.kpiTutUnit.textContent = `· ${pkt.tut}s`;

  el.chartHrMeta.textContent = `Peak: ${pkt.cleanPeak || '--'} · HRR30: ${pkt.hrr30 || '--'} · HRR60: ${pkt.hrr60 || '--'}`;
  el.chartSqiMeta.textContent = `SQI: ${pkt.sqi}% · PI: ${pkt.pi.toFixed(2)}%`;
  const demoCount = appState.loggedSets.filter((s) => s.dataOrigin === 'replay_demo').length;
  el.recCountPill.textContent = demoCount > 0
    ? `${appState.recordedStream.length} pkts · ${appState.loggedSets.length} sets (${demoCount} demo)`
    : `${appState.recordedStream.length} pkts · ${appState.loggedSets.length} sets`;

  renderTftMirror(pkt);
  renderCharts();
}

// 240x240 ST7789 Watchface Canvas Mirror
function renderTftMirror(pkt) {
  const ctx = el.tftMirror.getContext('2d');
  if (!ctx) return;
  ctx.fillStyle = '#000';
  ctx.fillRect(0, 0, 240, 240);

  const isNoContact = pkt.state === 'NONE' || (pkt.state !== 'EXER' && pkt.bpm === 0 && pkt.pi < 0.05);
  const stateLbl = isNoContact ? 'WAIT' : pkt.state;
  const stateCol =
    isNoContact ? '#64748b' : pkt.state === 'REST' ? '#10b981' : pkt.state === 'EXER' ? '#f43f5e' : '#f59e0b';

  // Top bar: State | Ex | BLE Clients | SQI
  ctx.fillStyle = stateCol;
  traceRoundRect(ctx, 8, 8, 72, 24, 8); ctx.fill();
  ctx.fillStyle = '#000';
  ctx.font = 'bold 12px monospace';
  ctx.textAlign = 'center';
  ctx.fillText(stateLbl, 44, 24);

  ctx.fillStyle = '#182235';
  traceRoundRect(ctx, 86, 8, 56, 24, 8); ctx.fill();
  ctx.fillStyle = '#fff';
  ctx.fillText(pkt.exType === 'PULLUP' ? 'PULL' : 'PUSH', 114, 24);

  const bleText = appState.connType === 'ble' ? 'B1/2' : 'B0/2';
  const bleCol = appState.connType === 'ble' ? '#3b82f6' : '#64748b';
  ctx.fillStyle = '#0f1623';
  ctx.strokeStyle = bleCol;
  ctx.lineWidth = 1.5;
  traceRoundRect(ctx, 148, 8, 46, 24, 8); ctx.fill(); ctx.stroke();
  ctx.fillStyle = bleCol;
  ctx.fillText(bleText, 171, 24);

  const sqiCol = pkt.sqi >= 70 ? '#10b981' : pkt.sqi >= 45 ? '#f59e0b' : '#f43f5e';
  ctx.fillStyle = '#0f1623';
  ctx.strokeStyle = sqiCol;
  traceRoundRect(ctx, 200, 8, 32, 24, 8); ctx.fill(); ctx.stroke();
  ctx.fillStyle = sqiCol;
  ctx.fillText(`${pkt.sqi}`, 216, 24);

  if (pkt.state === 'RECO') {
    const cx = 120, cy = 122, r = 68;
    const startA = (135 * Math.PI) / 180;
    const spanA = (270 * Math.PI) / 180;
    const total = Math.max(pkt.mlRest || 90, pkt.restSec, 45);
    const frac = Math.max(0, Math.min(1, pkt.restSec / total));

    ctx.lineWidth = 11;
    ctx.lineCap = 'round';
    ctx.strokeStyle = '#1f2937';
    ctx.beginPath(); ctx.arc(cx, cy, r, startA, startA + spanA); ctx.stroke();

    ctx.strokeStyle = pkt.restSec <= 10 ? '#10b981' : '#f59e0b';
    ctx.beginPath(); ctx.arc(cx, cy, r, startA, startA + spanA * frac); ctx.stroke();

    ctx.fillStyle = '#fff';
    ctx.font = 'bold 42px sans-serif';
    ctx.fillText(`${pkt.restSec}s`, cx, 128);

    ctx.fillStyle = '#22d3ee';
    ctx.font = 'bold 16px sans-serif';
    ctx.fillText(`${pkt.bpm > 0 ? pkt.bpm : '--'} BPM`, cx, 154);

    ctx.fillStyle = pkt.mlRest > 0 ? '#c084fc' : '#94a3b8';
    ctx.font = 'bold 12px monospace';
    ctx.fillText(pkt.mlRest > 0 ? `ML-TARGET ${pkt.mlRest}s` : 'BASE COUNTDOWN', cx, 178);
  } else if (pkt.state === 'EXER') {
    ctx.fillStyle = '#f43f5e';
    ctx.font = 'bold 13px monospace';
    ctx.fillText(`ACTIVE ${pkt.exType}`, 120, 62);

    ctx.fillStyle = '#111827';
    ctx.strokeStyle = '#f43f5e';
    ctx.lineWidth = 2;
    traceRoundRect(ctx, 16, 74, 208, 72, 14); ctx.fill(); ctx.stroke();

    const m = String(Math.floor(pkt.tut / 60)).padStart(2, '0');
    const s = String(pkt.tut % 60).padStart(2, '0');
    ctx.fillStyle = '#fff';
    ctx.font = 'bold 44px monospace';
    ctx.fillText(`${m}:${s}`, 120, 124);

    ctx.fillStyle = pkt.bpm > 0 ? '#22d3ee' : '#94a3b8';
    ctx.font = 'bold 14px sans-serif';
    ctx.fillText(pkt.bpm > 0 ? `HR ${pkt.bpm} BPM · SQI ${pkt.sqi}%` : 'PPG STANDBY (SAVE)', 120, 176);
  } else if (isNoContact) {
    // Standby / Wrist-Placement Calibration Screen matching vitalx_ui.h
    ctx.lineWidth = 6;
    ctx.strokeStyle = '#1f2937';
    ctx.beginPath(); ctx.arc(120, 96, 40, 0, Math.PI * 2); ctx.stroke();

    ctx.strokeStyle = pkt.pi >= 0.05 ? '#f59e0b' : '#22d3ee';
    ctx.beginPath();
    ctx.arc(120, 96, 40, -Math.PI / 2, -Math.PI / 2 + (pkt.pi >= 0.05 ? (Math.PI * 4) / 3 : Math.PI / 2));
    ctx.stroke();

    ctx.fillStyle = '#fff';
    ctx.font = 'bold 18px sans-serif';
    ctx.fillText('PPG', 120, 102);

    ctx.fillStyle = '#22d3ee';
    ctx.font = 'bold 18px sans-serif';
    ctx.fillText('PLACE WATCH', 120, 158);

    ctx.fillStyle = '#94a3b8';
    ctx.font = '13px sans-serif';
    ctx.fillText('Inner forearm 2-3cm', 120, 180);

    ctx.fillStyle = '#0f1623';
    ctx.strokeStyle = '#24324a';
    ctx.lineWidth = 1;
    traceRoundRect(ctx, 10, 194, 220, 22, 6); ctx.fill(); ctx.stroke();
    ctx.fillStyle = '#94a3b8';
    ctx.font = '10px monospace';
    ctx.fillText(`PI:${pkt.pi.toFixed(2)}%  SQI:${pkt.sqi}%`, 120, 209);
  } else {
    ctx.fillStyle = '#fff';
    ctx.font = 'bold 54px sans-serif';
    ctx.fillText(pkt.bpm > 0 ? `${pkt.bpm}` : '--', 112, 108);
    ctx.fillStyle = '#22d3ee';
    ctx.font = 'bold 14px sans-serif';
    ctx.fillText('BPM', 186, 106);

    // Mini cards
    const cards = [
      { x: 10, lbl: 'HRV', val: pkt.hrv > 0 ? pkt.hrv.toFixed(0) : '--', col: '#10b981' },
      { x: 85, lbl: 'SpO2', val: pkt.spo2 > 0 ? `${pkt.spo2.toFixed(0)}%` : '--', col: '#22d3ee' },
      { x: 160, lbl: 'PI', val: `${pkt.pi.toFixed(2)}`, col: '#f59e0b' },
    ];
    for (const c of cards) {
      ctx.fillStyle = '#111827';
      traceRoundRect(ctx, c.x, 142, 70, 54, 8); ctx.fill();
      ctx.fillStyle = '#94a3b8';
      ctx.font = '10px monospace';
      ctx.fillText(c.lbl, c.x + 35, 157);
      ctx.fillStyle = c.col;
      ctx.font = 'bold 18px sans-serif';
      ctx.fillText(c.val, c.x + 35, 184);
    }
  }

  // Footer
  ctx.fillStyle = '#94a3b8';
  ctx.font = '10px monospace';
  ctx.fillText(`PK:${pkt.cleanPeak} HRR30:${pkt.hrr30} DRIFT:${pkt.cvDrift.toFixed(1)}`, 120, 224);
}

function renderCharts() {
  drawLineChart(el.chartHr, [
    { key: 'bpm', color: '#f43f5e', fillTop: 'rgba(244, 63, 94, 0.24)', min: 45, max: 195 },
    { key: 'cleanPeak', color: '#f59e0b', min: 45, max: 195, dashed: true },
  ], [60, 100, 140, 180]);
  drawLineChart(el.chartSqi, [
    { key: 'hrv', color: '#10b981', fillTop: 'rgba(16, 185, 129, 0.22)', min: 0, max: 120 },
    { key: 'sqi', color: '#22d3ee', min: 0, max: 100 },
  ], [25, 50, 75, 100]);
}

function drawLineChart(canvas, seriesList, yTicks = []) {
  if (!canvas) return;
  const dpr = window.devicePixelRatio || 1;
  const rect = canvas.getBoundingClientRect();
  if (rect.width < 10) return;
  canvas.width = Math.round(rect.width * dpr);
  canvas.height = Math.round(rect.height * dpr);
  const ctx = canvas.getContext('2d');
  ctx.scale(dpr, dpr);

  const w = rect.width;
  const h = rect.height;
  const padL = 34;
  const padR = 12;
  const padT = 12;
  const padB = 14;
  const plotW = Math.max(20, w - padL - padR);
  const plotH = Math.max(20, h - padT - padB);

  ctx.fillStyle = '#060910';
  ctx.fillRect(0, 0, w, h);

  // Horizontal dashed grid lines + Y-axis labels
  const primary = seriesList[0];
  ctx.font = '600 10px "JetBrains Mono", monospace';
  ctx.textAlign = 'right';
  ctx.textBaseline = 'middle';
  const ticks = yTicks.length ? yTicks : [
    Math.round(primary.min + (primary.max - primary.min) * 0.25),
    Math.round(primary.min + (primary.max - primary.min) * 0.5),
    Math.round(primary.min + (primary.max - primary.min) * 0.75),
  ];

  for (const val of ticks) {
    const norm = (val - primary.min) / (primary.max - primary.min);
    const y = padT + (1 - norm) * plotH;
    ctx.strokeStyle = 'rgba(148, 163, 184, 0.12)';
    ctx.lineWidth = 1;
    ctx.setLineDash([3, 4]);
    ctx.beginPath();
    ctx.moveTo(padL, y);
    ctx.lineTo(w - padR, y);
    ctx.stroke();
    ctx.setLineDash([]);
    ctx.fillStyle = 'rgba(148, 163, 184, 0.65)';
    ctx.fillText(String(val), padL - 6, y);
  }

  const pts = appState.history;
  if (pts.length < 2) {
    ctx.fillStyle = 'rgba(148, 163, 184, 0.55)';
    ctx.font = '500 12px "Barlow", sans-serif';
    ctx.textAlign = 'center';
    ctx.textBaseline = 'middle';
    ctx.fillText('Streaming telemetry buffer — connect watch or launch Demo Replay', w / 2, h / 2);
    return;
  }

  for (const s of seriesList) {
    const coords = [];
    for (let i = 0; i < pts.length; i++) {
      const val = pts[i][s.key];
      if (!val || val <= 0) continue;
      const x = padL + (i / (pts.length - 1)) * plotW;
      const norm = Math.max(0, Math.min(1, (val - s.min) / (s.max - s.min)));
      const y = padT + (1 - norm) * plotH;
      coords.push({ x, y });
    }
    if (coords.length < 2) continue;

    // Subtle OLED gradient area fill for primary curves
    if (s.fillTop) {
      const grad = ctx.createLinearGradient(0, padT, 0, padT + plotH);
      grad.addColorStop(0, s.fillTop);
      grad.addColorStop(1, 'rgba(6, 9, 16, 0)');
      ctx.fillStyle = grad;
      ctx.beginPath();
      ctx.moveTo(coords[0].x, padT + plotH);
      for (const p of coords) ctx.lineTo(p.x, p.y);
      ctx.lineTo(coords[coords.length - 1].x, padT + plotH);
      ctx.closePath();
      ctx.fill();
    }

    // Crisp stroke line
    ctx.strokeStyle = s.color;
    ctx.lineWidth = s.dashed ? 1.75 : 2.25;
    ctx.lineJoin = 'round';
    ctx.lineCap = 'round';
    ctx.setLineDash(s.dashed ? [5, 4] : []);
    ctx.beginPath();
    coords.forEach((p, idx) => {
      if (idx === 0) ctx.moveTo(p.x, p.y);
      else ctx.lineTo(p.x, p.y);
    });
    ctx.stroke();
    ctx.setLineDash([]);

    // Live glowing endpoint beacon on non-dashed curves
    if (!s.dashed) {
      const last = coords[coords.length - 1];
      ctx.fillStyle = s.color;
      ctx.globalAlpha = 0.25;
      ctx.beginPath();
      ctx.arc(last.x, last.y, 6, 0, Math.PI * 2);
      ctx.fill();
      ctx.globalAlpha = 1;
      ctx.beginPath();
      ctx.arc(last.x, last.y, 3, 0, Math.PI * 2);
      ctx.fill();
    }
  }
}

// ============================================================================
// DEVICE STORAGE PERSISTENCE & MOBILE EXPORT BACKUP
// ============================================================================
const STORAGE_KEY_SETS = 'vitalx_v2_saved_sets';
const STORAGE_KEY_BASELINES = 'vitalx_v2_saved_baselines';

function persistRealSets() {
  try {
    const realSets = appState.loggedSets.filter((s) => s.dataOrigin !== 'replay_demo');
    localStorage.setItem(STORAGE_KEY_SETS, JSON.stringify(realSets));
  } catch {}
}

function persistBaselines() {
  try {
    localStorage.setItem(STORAGE_KEY_BASELINES, JSON.stringify(appState.tagState.set1RepsByEx || {}));
  } catch {}
}

function restorePersistedSets() {
  try {
    const rawSets = localStorage.getItem(STORAGE_KEY_SETS);
    if (rawSets) {
      const parsed = JSON.parse(rawSets);
      if (Array.isArray(parsed)) {
        const valid = parsed.filter(
          (s) => s && typeof s === 'object' && Number.isFinite(Number(s.cleanPeak)) && Number.isFinite(Number(s.restGivenSec))
        );
        if (valid.length > 0) {
          appState.loggedSets = valid;
        }
      }
    }
    const rawBase = localStorage.getItem(STORAGE_KEY_BASELINES);
    if (rawBase) {
      const parsedBase = JSON.parse(rawBase);
      if (parsedBase && typeof parsedBase === 'object' && !Array.isArray(parsedBase)) {
        appState.tagState.set1RepsByEx = parsedBase;
      }
    }
  } catch {}
}

function isMobileOrWebView() {
  const ua = (typeof navigator !== 'undefined' && navigator.userAgent) || '';
  const platform = (typeof navigator !== 'undefined' && navigator.platform) || '';
  const maxTouch = (typeof navigator !== 'undefined' && navigator.maxTouchPoints) || 0;
  const hasTouchEvent = typeof window !== 'undefined' && 'ontouchstart' in window;
  const coarsePointer =
    typeof window !== 'undefined' &&
    typeof window.matchMedia === 'function' &&
    window.matchMedia('(pointer: coarse)').matches;
  const forcedMobile = typeof document !== 'undefined' && document.body?.classList?.contains('force-mobile');
  const narrowViewport = typeof window !== 'undefined' && window.innerWidth > 0 && window.innerWidth <= 900;
  return (
    /iPad|iPhone|iPod|Android|Bluefy|WebBLE/i.test(ua) ||
    (platform === 'MacIntel' && maxTouch > 1) ||
    maxTouch > 0 ||
    hasTouchEvent ||
    coarsePointer ||
    forcedMobile ||
    narrowViewport
  );
}

// ============================================================================
// TINYML SET TAGGING & CSV EXPORT
// ============================================================================
function logCurrentSet() {
  if (!appState.latest && !appState.tagState.activeReco && !appState.tagState.lastCompletedReco) {
    showStatusToast('No live or replayed telemetry yet. Connect the watch or run Demo Replay first.', 'warn');
    return;
  }

  const repsDone = Math.max(1, Number(el.inpRepsDone.value) || 10);
  const rpe = Math.max(5, Math.min(10, Number(el.inpRpe.value) || 8));
  const nextSetReady = el.selReady.value === '1';
  const restOverrideSec = appState.userEditedRest ? Math.max(30, Number(el.inpRestOverride.value) || 90) : undefined;
  const dataOrigin = appState.connType === 'replay' ? 'replay_demo' : 'real_user_session';

  const res = commitSetLog(appState.tagState, {
    currentPkt: appState.latest,
    repsDone,
    rpe,
    nextSetReady,
    restOverrideSec,
    dataOrigin,
    sessionDay: formatLocalDate(),
    nextSetIdx: appState.loggedSets.length + 1,
  });

  if (res.kind === 'baseline_saved') {
    persistBaselines();
    appState.userEditedRest = false;
    updateSetTagHint();
    showStatusToast(
      `Saved Set 1 baseline for ${res.exType} (${res.repsSet1} reps). Rest & perform Set 2, then log Set 1 outcome.`,
      'good',
      4200
    );
    return;
  }

  if (res.kind === 'error') {
    showStatusToast(res.reason, 'warn', 4200);
    return;
  }

  appState.loggedSets.push(res.entry);
  persistRealSets();
  appState.userEditedRest = false;
  renderSetsTable();
  updateSetTagHint();
  showStatusToast(
    `Logged Set #${res.entry.setIdx} (${res.entry.exType}, Rest ${res.entry.restGivenSec}s, Ret ${res.entry.repRetentionPct}%).`,
    'good'
  );
}

function renderSetsTable() {
  const demoCount = appState.loggedSets.filter((s) => s.dataOrigin === 'replay_demo').length;
  el.recCountPill.textContent = demoCount > 0
    ? `${appState.recordedStream.length} pkts · ${appState.loggedSets.length} sets (${demoCount} demo)`
    : `${appState.recordedStream.length} pkts · ${appState.loggedSets.length} sets`;
  if (appState.loggedSets.length === 0) {
    el.setsTableBody.innerHTML =
      '<tr><td colspan="12" style="color:var(--muted);text-align:center;">No sets logged yet. Complete Set 1 (E &rarr; R), save Set 1 baseline reps, then log Set k&rsquo;s outcome after Set k+1.</td></tr>';
    return;
  }
  el.setsTableBody.innerHTML = appState.loggedSets
    .map((s) => {
      const originBadge = s.dataOrigin === 'replay_demo'
        ? '<span class="origin-pill demo">DEMO</span>'
        : '<span class="origin-pill live">LIVE</span>';
      return `
      <tr>
        <td>${s.setIdx} ${originBadge}</td>
        <td>${s.exType}</td>
        <td>${s.tut}s</td>
        <td>${s.cleanPeak}</td>
        <td>${s.hrr30}</td>
        <td>${s.hrr60}</td>
        <td>${s.mlRest}s</td>
        <td>${s.restGivenSec}s</td>
        <td>${s.repsDone}</td>
        <td>${s.repRetentionPct}%</td>
        <td>${s.rpe}</td>
        <td>${s.sqiMean}%</td>
      </tr>
    `;
    })
    .join('');
}

function downloadTextFile(filename, content) {
  try {
    const blob = new Blob([content], { type: 'text/csv;charset=utf-8;' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = filename;
    a.style.display = 'none';
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
    // Delay revocation so iOS WebKit / slower mobile browsers do not abort reads before download starts
    setTimeout(() => URL.revokeObjectURL(url), 15000);
  } catch (err) {
    console.warn('Download trigger failed:', err);
  }
}

function openExportModal(filename, content, noteText) {
  if (!el.exportModal) return;
  appState.pendingExport = { filename, content };
  el.exportModalFilename.textContent = filename;
  el.exportModalNote.textContent = noteText;
  if (content.length > 250000) {
    const previewLines = content.split('\n').slice(0, 60).join('\n');
    el.exportModalText.value = `${previewLines}\n\n# ... truncated preview (${content.length} chars total); Share / Copy exports the full CSV.`;
  } else {
    el.exportModalText.value = content;
  }
  if (el.btnExportCopy) el.btnExportCopy.textContent = 'Copy CSV Text';
  el.exportModal.classList.remove('hidden');
}

function closeExportModal() {
  if (!el.exportModal) return;
  el.exportModal.classList.add('hidden');
}

async function copyPendingCsvText() {
  const text = appState.pendingExport?.content || el.exportModalText?.value || '';
  if (!text) return;
  let copied = false;
  if (navigator.clipboard && typeof navigator.clipboard.writeText === 'function') {
    try {
      await navigator.clipboard.writeText(text);
      copied = true;
    } catch {}
  }
  if (!copied) {
    const ta = document.createElement('textarea');
    ta.value = text;
    ta.setAttribute('readonly', '');
    ta.style.position = 'fixed';
    ta.style.top = '0';
    ta.style.left = '-9999px';
    document.body.appendChild(ta);
    ta.focus();
    ta.select();
    ta.setSelectionRange(0, text.length);
    try {
      copied = document.execCommand('copy');
    } catch {}
    document.body.removeChild(ta);
  }
  if (copied) {
    if (el.btnExportCopy) {
      el.btnExportCopy.textContent = 'Copied CSV!';
      setTimeout(() => {
        if (el.btnExportCopy) el.btnExportCopy.textContent = 'Copy CSV Text';
      }, 2500);
    }
    showStatusToast('CSV text copied to clipboard — paste into Notes/Files/GitHub.', 'good', 4500);
  } else {
    if (el.exportModalText) {
      el.exportModalText.focus();
      el.exportModalText.select();
    }
    showStatusToast('Auto-copy blocked — tap & hold inside the box below to Select All & Copy.', 'warn', 5000);
  }
}

async function sharePendingCsv() {
  const pending = appState.pendingExport;
  if (!pending) return;
  if (typeof navigator.share !== 'function') {
    showStatusToast('System Share is unavailable here — tap "Copy CSV Text" instead.', 'warn', 4200);
    return;
  }
  try {
    if (typeof File === 'function') {
      const file = new File([pending.content], pending.filename, { type: 'text/csv' });
      if (typeof navigator.canShare === 'function' && navigator.canShare({ files: [file] })) {
        await navigator.share({ title: pending.filename, files: [file] });
        showStatusToast(`Shared ${pending.filename}.`, 'good');
        return;
      }
    }
    await navigator.share({ title: pending.filename, text: pending.content });
    showStatusToast(`Shared ${pending.filename} text.`, 'good');
  } catch (err) {
    if (err && err.name === 'AbortError') return;
    showStatusToast('Share sheet failed — tap "Copy CSV Text" to save safely.', 'warn', 4500);
  }
}

// ============================================================================
// REPLAY MODE (Built-in Demo Workout OR Uploaded CSV File)
// ============================================================================
async function startReplay(frames) {
  stopReplay();
  if (!frames || frames.length === 0) return;

  // Close live transports first so watch packets can never interleave with Replay frames
  const hadLive = (appState.connType === 'ble' || appState.connType === 'serial');
  await disconnectBle();
  await disconnectSerial();
  if (hadLive) {
    showStatusToast('Live watch link closed for Replay. Real logged sets are kept — export them before reconnecting.', 'info', 4200);
  }
  if (appState.recording) {
    appState.recording = false;
    el.btnRecordToggle.textContent = 'Start Rec';
    el.btnRecordToggle.classList.remove('btn-rec-active');
    el.btnRecordToggle.classList.add('btn-emerald');
  }

  resetSetTaggingState(appState.tagState);
  // Keep unexported REAL sets; only drop previous demo sets
  appState.loggedSets = appState.loggedSets.filter((s) => s.dataOrigin !== 'replay_demo');
  appState.latest = null;
  appState.userEditedRest = false;
  appState.replayFrames = frames;
  appState.replayIdx = 0;
  appState.replayPlaying = true;
  appState.history = [];
  renderSetsTable();
  updateSetTagHint();
  el.replayBar.classList.remove('hidden');
  el.replayScrub.max = String(frames.length - 1);
  el.replayScrub.value = '0';
  el.btnReplayPlayPause.textContent = 'Pause';
  setConnStatus('replay', `REPLAY (${frames.length} frames)`);

  scheduleReplayTick();
}

function scheduleReplayTick() {
  if (appState.replayTimer) clearInterval(appState.replayTimer);
  const intervalMs = Math.max(40, Math.round(500 / appState.replaySpeed));
  appState.replayTimer = setInterval(() => {
    if (!appState.replayPlaying) return;
    if (appState.replayIdx >= appState.replayFrames.length) {
      appState.replayPlaying = false;
      el.btnReplayPlayPause.textContent = 'Replay';
      return;
    }
    const frame = appState.replayFrames[appState.replayIdx];
    ingestPacket(frame, 'replay');
    el.replayScrub.value = String(appState.replayIdx);
    el.replayTimeLbl.textContent = `${appState.replayIdx + 1} / ${appState.replayFrames.length}`;
    appState.replayIdx += 1;
  }, intervalMs);
}

function stopReplay() {
  if (appState.replayTimer) clearInterval(appState.replayTimer);
  appState.replayTimer = null;
  appState.replayPlaying = false;
  el.replayBar.classList.add('hidden');
  if (appState.connType === 'replay') {
    setConnStatus('none', 'DISCONNECTED');
  }
}

// ============================================================================
// EVENT LISTENERS
// ============================================================================
async function handleAudioUnlock() {
  const ok = await chime.unlock();
  if (ok) {
    el.audioBanner.classList.add('hidden');
    el.btnAudioToggle.textContent = chime.muted ? 'Audio: Muted' : 'Audio: On';
    chime.play('checkpoint');
  }
}

el.btnUnlockAudioBanner.addEventListener('click', handleAudioUnlock);
el.btnAudioToggle.addEventListener('click', async () => {
  if (!chime.unlocked) {
    await handleAudioUnlock();
  } else {
    chime.muted = !chime.muted;
    el.btnAudioToggle.textContent = chime.muted ? 'Audio: Muted' : 'Audio: On';
  }
});

el.btnBleConnect.addEventListener('click', toggleBle);
el.btnSerialConnect.addEventListener('click', toggleSerial);

el.btnDemoReplay.addEventListener('click', async () => {
  if (!chime.unlocked) await handleAudioUnlock();
  await startReplay(generateDemoReplaySession());
});

el.csvReplayInput.addEventListener('change', async (ev) => {
  const file = ev.target.files?.[0];
  if (!file) return;
  const text = await file.text();
  const frames = parseCsvReplayText(text);
  if (frames.length === 0) {
    showStatusToast('No valid VitalX telemetry rows found in CSV.', 'warn');
    return;
  }
  await startReplay(frames);
  ev.target.value = '';
});

el.btnReplayPlayPause.addEventListener('click', () => {
  if (appState.replayIdx >= appState.replayFrames.length) {
    // Restart from frame 0 with a clean tagging/chart state (Set 1 baselines are kept)
    appState.replayIdx = 0;
    resetSetTaggingState(appState.tagState, { keepSet1Baselines: true });
    appState.history = [];
    appState.userEditedRest = false;
  }
  appState.replayPlaying = !appState.replayPlaying;
  el.btnReplayPlayPause.textContent = appState.replayPlaying ? 'Pause' : 'Play';
});

el.selReplaySpeed.addEventListener('change', () => {
  appState.replaySpeed = Number(el.selReplaySpeed.value) || 5;
  scheduleReplayTick();
});

el.replayScrub.addEventListener('input', () => {
  if (!appState.replayFrames.length) return;
  const idx = Math.max(0, Math.min(appState.replayFrames.length - 1, Number(el.replayScrub.value) || 0));
  // Rebuild tagging state up to idx, but keep the user's saved Set 1 rep baselines
  resetSetTaggingState(appState.tagState, { keepSet1Baselines: true });
  for (let i = 0; i < idx; i++) {
    stepSetTagging(appState.tagState, appState.replayFrames[i]);
  }
  const start = Math.max(0, idx - 179);
  appState.history = appState.replayFrames.slice(start, idx).map((f) => ({ ...f, source: 'replay' }));
  const frame = appState.replayFrames[idx];
  if (frame) ingestPacket(frame, 'replay', { silent: true });
  appState.replayIdx = idx + 1;
  el.replayTimeLbl.textContent = `${idx + 1} / ${appState.replayFrames.length}`;
});

el.inpRestOverride.addEventListener('input', () => {
  appState.userEditedRest = true;
});

el.btnReplayClose.addEventListener('click', stopReplay);

el.btnRecordToggle.addEventListener('click', () => {
  appState.recording = !appState.recording;
  el.btnRecordToggle.textContent = appState.recording ? 'Stop Rec' : 'Start Rec';
  el.btnRecordToggle.classList.toggle('btn-rec-active', appState.recording);
  el.btnRecordToggle.classList.toggle('btn-emerald', !appState.recording);
});

el.btnModeToggle.addEventListener('click', () => {
  const order = ['auto', 'mobile', 'desktop'];
  const next = order[(order.indexOf(appState.layoutMode) + 1) % order.length];
  appState.layoutMode = next;
  document.body.classList.remove('force-mobile', 'force-desktop');
  if (next === 'mobile') document.body.classList.add('force-mobile');
  if (next === 'desktop') document.body.classList.add('force-desktop');
  el.btnModeToggle.textContent = `Layout: ${next[0].toUpperCase() + next.slice(1)}`;
  if (appState.latest) renderCharts();
});

window.addEventListener('resize', () => {
  if (appState.latest) renderCharts();
});

// Wire all 1-char control command buttons (U, P, E, R, S, T)
document.querySelectorAll('[data-cmd]').forEach((btn) => {
  btn.addEventListener('click', () => sendWatchCommand(btn.getAttribute('data-cmd')));
});

el.btnSaveSetTag.addEventListener('click', logCurrentSet);

function makeLocalFilenameStamp(date = new Date()) {
  const hh = String(date.getHours()).padStart(2, '0');
  const mm = String(date.getMinutes()).padStart(2, '0');
  const ss = String(date.getSeconds()).padStart(2, '0');
  return `${formatLocalDate(date)}_${hh}-${mm}-${ss}`;
}

function buildSetsExportPayload() {
  const realSets = appState.loggedSets.filter((s) => s.dataOrigin !== 'replay_demo');
  const demoSets = appState.loggedSets.filter((s) => s.dataOrigin === 'replay_demo');
  const stamp = makeLocalFilenameStamp();
  if (realSets.length > 0) {
    return {
      filename: `vitalx_sets_${stamp}.csv`,
      content: buildSetsCsv(realSets),
      count: realSets.length,
      isDemoOnly: false,
      excludedDemoCount: demoSets.length,
    };
  }
  return {
    filename: `vitalx_demo_sets_${stamp}.csv`,
    content: buildSetsCsv(demoSets),
    count: demoSets.length,
    isDemoOnly: true,
    excludedDemoCount: 0,
  };
}

el.btnExportSets.addEventListener('click', () => {
  if (appState.loggedSets.length === 0) {
    showStatusToast('Log at least one set first using the Set Tagger.', 'warn');
    return;
  }
  const payload = buildSetsExportPayload();

  if (isMobileOrWebView()) {
    const mobileNote = payload.isDemoOnly
      ? `iPhone Bluefy / mobile WebView often ignores automatic .csv downloads. Tap "Share / Save to Files" or "Copy CSV Text" below (demo-only file: do NOT place in ml/data/real/).`
      : `iPhone Bluefy / mobile WebView often ignores automatic .csv downloads. Tap "Share / Save to Files" (choose Save to Files) or "Copy CSV Text" below. Your ${payload.count} set(s) are also auto-saved on this device.`;
    openExportModal(payload.filename, payload.content, mobileNote);
    showStatusToast('Mobile CSV ready — tap Share / Save to Files or Copy CSV (auto-saved on this device).', 'good', 5000);
    return;
  }

  downloadTextFile(payload.filename, payload.content);

  if (!payload.isDemoOnly) {
    if (payload.excludedDemoCount > 0) {
      showStatusToast(
        `Exported ${payload.count} real set(s) to ${payload.filename}; excluded ${payload.excludedDemoCount} Demo Replay set(s).`,
        'warn',
        4500
      );
    } else {
      showStatusToast(`Exported ${payload.count} real set(s) to ${payload.filename}.`, 'good');
    }
    return;
  }

  showStatusToast(
    `Exported demo-only CSV (${payload.filename}, data_origin=replay_demo) — do NOT place in ml/data/real/.`,
    'warn',
    5500
  );
});

el.btnCopySets.addEventListener('click', () => {
  if (appState.loggedSets.length === 0) {
    showStatusToast('Log at least one set first using the Set Tagger.', 'warn');
    return;
  }
  const payload = buildSetsExportPayload();
  const note = payload.isDemoOnly
    ? `Demo-only CSV preview (${payload.count} set(s), data_origin=replay_demo). Do NOT place in ml/data/real/.`
    : `Ready to save ${payload.count} real set(s) safely on iPhone/Desktop via Share / Save to Files or Copy CSV Text.`;
  openExportModal(payload.filename, payload.content, note);
});

el.btnExportTelemetry.addEventListener('click', () => {
  const data = appState.recordedStream.length > 0 ? appState.recordedStream : appState.history;
  if (data.length === 0) {
    showStatusToast('No telemetry packets recorded yet.', 'warn');
    return;
  }
  const stamp = makeLocalFilenameStamp();
  const filename = `vitalx_telemetry_${stamp}.csv`;
  const csv = buildTelemetryCsv(data);
  if (isMobileOrWebView()) {
    openExportModal(
      filename,
      csv,
      `iPhone Bluefy / mobile WebView often ignores automatic .csv downloads. Tap "Share / Save to Files" or "Copy CSV Text" to save ${data.length} packet(s).`
    );
    showStatusToast('Mobile stream CSV ready — use Share / Save to Files or Copy CSV below.', 'good', 4800);
    return;
  }
  downloadTextFile(filename, csv);
  showStatusToast(`Exported ${data.length} telemetry packet(s) to ${filename}.`, 'good');
});

el.btnClearSets.addEventListener('click', () => {
  if (appState.loggedSets.length === 0 && Object.keys(appState.tagState.set1RepsByEx || {}).length === 0) {
    showStatusToast('No saved sets to clear.', 'info');
    return;
  }
  if (!el.btnClearSets.classList.contains('btn-coral')) {
    el.btnClearSets.classList.add('btn-coral');
    el.btnClearSets.textContent = 'Confirm Clear?';
    if (appState.clearSetsArmTimer) clearTimeout(appState.clearSetsArmTimer);
    appState.clearSetsArmTimer = setTimeout(() => {
      el.btnClearSets.classList.remove('btn-coral');
      el.btnClearSets.textContent = 'Clear Sets';
    }, 4000);
    return;
  }
  if (appState.clearSetsArmTimer) clearTimeout(appState.clearSetsArmTimer);
  el.btnClearSets.classList.remove('btn-coral');
  el.btnClearSets.textContent = 'Clear Sets';
  appState.loggedSets = [];
  resetSetTaggingState(appState.tagState);
  persistRealSets();
  persistBaselines();
  renderSetsTable();
  updateSetTagHint();
  showStatusToast('Cleared saved sets and Set 1 baselines from this device.', 'info');
});

el.btnExportShare.addEventListener('click', sharePendingCsv);
el.btnExportCopy.addEventListener('click', copyPendingCsvText);
el.btnExportDirectDl.addEventListener('click', () => {
  if (!appState.pendingExport) return;
  downloadTextFile(appState.pendingExport.filename, appState.pendingExport.content);
  showStatusToast(`Triggered browser download for ${appState.pendingExport.filename}.`, 'info');
});
el.btnExportModalClose.addEventListener('click', closeExportModal);
el.exportModal.addEventListener('click', (ev) => {
  if (ev.target === el.exportModal) closeExportModal();
});
window.addEventListener('keydown', (ev) => {
  if (ev.key === 'Escape' && el.exportModal && !el.exportModal.classList.contains('hidden')) {
    closeExportModal();
  }
});

// Restore persisted real workout sets on startup, then render initial UI
restorePersistedSets();
renderSetsTable();
updateSetTagHint();
if (appState.loggedSets.length > 0) {
  showStatusToast(`Restored ${appState.loggedSets.length} saved set(s) from device storage.`, 'info', 4200);
}
renderTftMirror({
  bpm: 0, hrv: 0, spo2: 0, pi: 0, state: 'NONE', restSec: 0,
  exType: 'PULLUP', tut: 0, cleanPeak: 0, hrr30: 0, hrr60: 0, cvDrift: 0, sqi: 0, mlRest: 0,
});
renderCharts();

// Optional instant live demo preview when opened with ?demo=1
if (new URLSearchParams(window.location.search).get('demo') === '1') {
  appState.replaySpeed = 2;
  if (el.selReplaySpeed) el.selReplaySpeed.value = '2';
  startReplay(generateDemoReplaySession()).then(() => {
    // Pre-roll to recovery curve onset so charts & watchface look alive immediately
    const preIdx = Math.min(155, Math.max(0, appState.replayFrames.length - 1));
    if (preIdx > 0) {
      resetSetTaggingState(appState.tagState, { keepSet1Baselines: true });
      for (let i = 0; i < preIdx; i++) {
        stepSetTagging(appState.tagState, appState.replayFrames[i]);
      }
      appState.history = appState.replayFrames.slice(0, preIdx).map((f) => ({ ...f, source: 'replay' }));
      ingestPacket(appState.replayFrames[preIdx], 'replay', { silent: true });
      appState.replayIdx = preIdx + 1;
      el.replayScrub.value = String(preIdx);
      el.replayTimeLbl.textContent = `${preIdx + 1} / ${appState.replayFrames.length}`;
    }
  });
}
