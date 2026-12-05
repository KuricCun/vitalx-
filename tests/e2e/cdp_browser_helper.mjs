import { spawn, execFileSync } from 'node:child_process';
import fs from 'node:fs';
import http from 'node:http';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const REPO_ROOT = path.resolve(__dirname, '..', '..');
const WEBAPP_DIR = path.join(REPO_ROOT, 'webapp');

const MIME_TYPES = {
  '.html': 'text/html; charset=utf-8',
  '.css': 'text/css; charset=utf-8',
  '.js': 'application/javascript; charset=utf-8',
  '.mjs': 'application/javascript; charset=utf-8',
  '.json': 'application/json; charset=utf-8',
  '.svg': 'image/svg+xml',
  '.png': 'image/png',
};

export function findBrowserExecutable() {
  const candidates = [
    process.env.VITALX_E2E_BROWSER,
    'C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe',
    'C:\\Program Files (x86)\\Google\\Chrome\\Application\\chrome.exe',
    'C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe',
    'C:\\Program Files\\Microsoft\\Edge\\Application\\msedge.exe',
    '/usr/bin/google-chrome',
    '/usr/bin/chromium',
    '/usr/bin/chromium-browser',
  ].filter(Boolean);

  for (const p of candidates) {
    if (fs.existsSync(p)) return p;
  }
  return null;
}

export function shouldSkipBrowserTests() {
  return process.env.VITALX_E2E_SKIP_BROWSER === '1';
}

function readWebappAsset(reqUrl) {
  const cleanUrl = (reqUrl || '/').split('?')[0];
  let relPath = cleanUrl;
  try {
    const parsed = new URL(cleanUrl);
    relPath = parsed.pathname;
  } catch {}
  relPath = relPath === '/' ? 'index.html' : relPath.replace(/^\/+/, '');
  const safePath = path.normalize(relPath).replace(/^(\.\.[/\\])+/, '');
  const fullPath = path.join(WEBAPP_DIR, safePath);
  if (!fullPath.startsWith(WEBAPP_DIR) || !fs.existsSync(fullPath) || fs.statSync(fullPath).isDirectory()) {
    return null;
  }
  const ext = path.extname(fullPath).toLowerCase();
  return {
    contentType: MIME_TYPES[ext] || 'application/octet-stream',
    body: fs.readFileSync(fullPath),
  };
}

export async function startWebappServer() {
  const server = http.createServer((req, res) => {
    const asset = readWebappAsset(req.url || '/');
    if (!asset) {
      res.writeHead(404, { 'Content-Type': 'text/plain; charset=utf-8' });
      res.end('Not Found');
      return;
    }
    res.writeHead(200, {
      'Content-Type': asset.contentType,
      'Cache-Control': 'no-store',
    });
    res.end(asset.body);
  });

  await new Promise((resolve, reject) => {
    server.once('error', reject);
    server.listen(0, '127.0.0.1', () => resolve());
  });
  const addr = server.address();
  return {
    server,
    baseUrl: `http://127.0.0.1:${addr.port}`,
    async close() {
      await new Promise((resolve) => server.close(() => resolve()));
    },
  };
}

function buildInitMockScript() {
  return `(() => {
    const encoder = new TextEncoder();
    const state = {
      bleDevices: [],
      bleSentCommands: [],
      bleListeners: [],
      bleGattDisconnectListeners: [],
      bleConnected: false,
      bleFailOnConnect: null,
      bleRequestCount: 0,
      serialPortOpen: false,
      serialSignals: null,
      serialSentCommands: [],
      serialController: null,
      serialWriterLockReleased: false,
      serialPortClosed: false,
      downloads: [],
      dialogs: [],
      confirmResult: true,
      audioUnlockedCalls: 0,
      audioOscStarts: 0,
      audioState: 'suspended',
    };

    const origCreateObjectURL = URL.createObjectURL.bind(URL);
    const blobContents = new Map();
    const OrigBlob = window.Blob;
    window.Blob = class extends OrigBlob {
      constructor(parts = [], options = {}) {
        super(parts, options);
        this.__vitalxText = parts.map((p) => (typeof p === 'string' ? p : String(p))).join('');
      }
    };
    URL.createObjectURL = (blob) => {
      const url = origCreateObjectURL(blob);
      if (blob && typeof blob.__vitalxText === 'string') {
        blobContents.set(url, blob.__vitalxText);
      }
      return url;
    };
    const origAnchorClick = HTMLAnchorElement.prototype.click;
    HTMLAnchorElement.prototype.click = function () {
      if (this.download) {
        state.downloads.push({
          filename: this.download,
          content: blobContents.get(this.href) || '',
        });
      }
      return origAnchorClick.apply(this, arguments);
    };

    window.alert = (msg) => {
      state.dialogs.push({ type: 'alert', message: String(msg) });
    };
    window.confirm = (msg) => {
      state.dialogs.push({ type: 'confirm', message: String(msg) });
      return Boolean(state.confirmResult);
    };

    class MockAudioContext {
      constructor() {
        this.state = state.audioState;
        this.currentTime = 0;
        this.destination = {};
      }
      async resume() {
        this.state = 'running';
        state.audioState = 'running';
        state.audioUnlockedCalls += 1;
      }
      createBuffer() { return {}; }
      createBufferSource() {
        return { buffer: null, connect() {}, start() {} };
      }
      createOscillator() {
        return {
          type: 'sine',
          frequency: { setValueAtTime() {} },
          connect() {},
          start() { state.audioOscStarts += 1; },
          stop() {},
        };
      }
      createGain() {
        return {
          gain: { setValueAtTime() {}, exponentialRampToValueAtTime() {} },
          connect() {},
        };
      }
    }
    window.AudioContext = MockAudioContext;
    window.webkitAudioContext = MockAudioContext;

    const telemChar = {
      uuid: 'beb5483e-36e1-4688-b7f5-ea07361b26a8',
      async startNotifications() { return telemChar; },
      addEventListener(type, fn) {
        if (type === 'characteristicvaluechanged') state.bleListeners.push(fn);
      },
    };
    const ctrlChar = {
      uuid: '1c95d5e3-d8f7-413a-bf3d-7a2e5d7be87e',
      async writeValueWithoutResponse(bytes) {
        const text = new TextDecoder().decode(bytes);
        state.bleSentCommands.push({ method: 'writeValueWithoutResponse', cmd: text, ts: Date.now() });
      },
      async writeValue(bytes) {
        const text = new TextDecoder().decode(bytes);
        state.bleSentCommands.push({ method: 'writeValue', cmd: text, ts: Date.now() });
      },
    };
    const mockService = {
      async getCharacteristic(uuid) {
        if (uuid === telemChar.uuid) return telemChar;
        if (uuid === ctrlChar.uuid) return ctrlChar;
        throw new Error('Unknown characteristic ' + uuid);
      },
    };
    const mockDevice = {
      name: 'VITALX_Watch',
      id: 'vitalx-watch-mock-01',
      addEventListener(type, fn) {
        if (type === 'gattserverdisconnected') state.bleGattDisconnectListeners.push(fn);
      },
      gatt: {
        get connected() { return state.bleConnected; },
        async connect() {
          if (state.bleFailOnConnect) {
            throw new Error(state.bleFailOnConnect);
          }
          state.bleConnected = true;
          return {
            async getPrimaryService(uuid) {
              if (uuid !== '4fafc201-1fb5-459e-8fcc-c5c9c331914b') {
                throw new Error('Unexpected service UUID: ' + uuid);
              }
              return mockService;
            },
          };
        },
        disconnect() {
          state.bleConnected = false;
          for (const fn of state.bleGattDisconnectListeners) {
            try { fn({ target: mockDevice }); } catch {}
          }
        },
      },
    };

    Object.defineProperty(navigator, 'bluetooth', {
      configurable: true,
      value: {
        async requestDevice(opts) {
          state.bleRequestCount += 1;
          state.bleDevices.push(opts);
          if (state.bleRequestDelayMs) {
            await new Promise((r) => setTimeout(r, state.bleRequestDelayMs));
          }
          return mockDevice;
        },
      },
    });

    const mockPort = {
      async open(opts) {
        state.serialOpenOpts = opts;
        state.serialPortOpen = true;
      },
      async setSignals(sig) {
        state.serialSignals = sig;
      },
      get readable() {
        return new ReadableStream({
          start(controller) {
            state.serialController = controller;
          },
        });
      },
      get writable() {
        return {
          getWriter() {
            return {
              async write(bytes) {
                state.serialSentCommands.push(new TextDecoder().decode(bytes));
              },
              releaseLock() {
                state.serialWriterLockReleased = true;
              },
            };
          },
        };
      },
      async close() {
        state.serialPortOpen = false;
        state.serialPortClosed = true;
        try { state.serialController?.close(); } catch {}
      },
    };

    Object.defineProperty(navigator, 'serial', {
      configurable: true,
      value: {
        async requestPort() {
          return mockPort;
        },
      },
    });

    window.__vitalxMock = {
      state,
      pushBleLine(line) {
        const bytes = encoder.encode(line);
        const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
        for (const fn of state.bleListeners) {
          fn({ target: { value: view } });
        }
      },
      pushSerialChunk(text) {
        if (!state.serialController) throw new Error('Serial stream not opened yet');
        state.serialController.enqueue(encoder.encode(text));
      },
      triggerBleDisconnect() {
        mockDevice.gatt.disconnect();
      },
      setConfirmResult(val) {
        state.confirmResult = Boolean(val);
      },
      setBleFail(msg) {
        state.bleFailOnConnect = msg;
      },
      setBleRequestDelay(ms) {
        state.bleRequestDelayMs = ms;
      },
      setAudioSuspended() {
        state.audioState = 'suspended';
      },
      clearDownloads() {
        state.downloads.length = 0;
      },
      clearDialogs() {
        state.dialogs.length = 0;
      },
    };
  })();`;
}

/**
 * CDP client communicating over Chrome `--remote-debugging-pipe` (stdio[3] write, stdio[4] read).
 * Works reliably even in Windows sandboxes that restrict loopback TCP sockets.
 */
class PipeCdpClient {
  constructor(writeStream, readStream) {
    this.writeStream = writeStream;
    this.readStream = readStream;
    this.nextId = 1;
    this.pending = new Map();
    this.events = new Map();
    this.chunks = [];

    this.readStream.on('data', (buf) => {
      let start = 0;
      for (let i = 0; i < buf.length; i++) {
        if (buf[i] === 0) {
          this.chunks.push(buf.subarray(start, i));
          const raw = Buffer.concat(this.chunks).toString('utf-8');
          this.chunks = [];
          start = i + 1;
          if (raw.trim()) {
            this._handleMessage(raw);
          }
        }
      }
      if (start < buf.length) {
        this.chunks.push(buf.subarray(start));
      }
    });
  }

  _handleMessage(raw) {
    const msg = JSON.parse(raw);
    if (msg.id) {
      const entry = this.pending.get(msg.id);
      if (entry) {
        this.pending.delete(msg.id);
        if (msg.error) entry.reject(new Error(`${msg.error.message} (${msg.error.code})`));
        else entry.resolve(msg.result || {});
      }
    } else if (msg.method) {
      const handlers = this.events.get(msg.method) || [];
      for (const h of handlers) h(msg.params || {}, msg.sessionId);
    }
  }

  on(method, fn) {
    if (!this.events.has(method)) this.events.set(method, []);
    this.events.get(method).push(fn);
  }

  send(method, params = {}, sessionId = undefined) {
    const id = this.nextId++;
    const payload = { id, method, params };
    if (sessionId) payload.sessionId = sessionId;
    const p = new Promise((resolve, reject) => {
      this.pending.set(id, { resolve, reject });
    });
    this.writeStream.write(JSON.stringify(payload) + '\0');
    return p;
  }

  async evaluate(expression, sessionId) {
    const res = await this.send('Runtime.evaluate', {
      expression,
      awaitPromise: true,
      returnByValue: true,
    }, sessionId);
    if (res.exceptionDetails) {
      const desc = res.exceptionDetails.exception?.description || res.exceptionDetails.text || 'JS error';
      throw new Error(`Browser evaluate failed: ${desc}`);
    }
    return res.result ? res.result.value : undefined;
  }

  close() {
    for (const [, entry] of this.pending) {
      entry.reject(new Error('CDP pipe closed'));
    }
    this.pending.clear();
  }
}

export async function launchHeadlessBrowserSession() {
  const exe = findBrowserExecutable();
  if (!exe) {
    throw new Error('Neither Chrome nor Edge executable was found for headless CDP E2E tests.');
  }

  const srv = await startWebappServer();
  const userDataDir = fs.mkdtempSync(path.join(os.tmpdir(), 'vitalx_e2e_cdp_'));
  let proc = null;
  let cdp = null;

  try {
    const args = [
      '--headless=new',
      '--no-sandbox',
      '--disable-dev-shm-usage',
      '--disable-gpu',
      '--no-first-run',
      '--no-default-browser-check',
      '--disable-extensions',
      '--disable-background-networking',
      '--remote-debugging-pipe',
      `--user-data-dir=${userDataDir}`,
      '--window-size=1440,1080',
      'about:blank',
    ];
    proc = spawn(exe, args, { stdio: ['ignore', 'pipe', 'pipe', 'pipe', 'pipe'] });

    cdp = new PipeCdpClient(proc.stdio[3], proc.stdio[4]);

    // Find initial page target via browser pipe
    let pageTarget = null;
    for (let i = 0; i < 40; i++) {
      const res = await cdp.send('Target.getTargets');
      pageTarget = (res.targetInfos || []).find((t) => t.type === 'page');
      if (pageTarget) break;
      await new Promise((r) => setTimeout(r, 100));
    }
    if (!pageTarget) {
      throw new Error('No page target created by headless browser');
    }

    const { sessionId } = await cdp.send('Target.attachToTarget', {
      targetId: pageTarget.targetId,
      flatten: true,
    });

    await cdp.send('Page.enable', {}, sessionId);
    await cdp.send('Runtime.enable', {}, sessionId);
    await cdp.send('Fetch.enable', {
      patterns: [{ urlPattern: `${srv.baseUrl}/*` }],
    }, sessionId);

    // Fulfill webapp/ requests directly from disk over CDP Fetch so loopback TCP restrictions never block ESM loading
    cdp.on('Fetch.requestPaused', async (params, sid) => {
      if (sid !== sessionId) return;
      try {
        const asset = readWebappAsset(params.request.url);
        if (asset) {
          await cdp.send('Fetch.fulfillRequest', {
            requestId: params.requestId,
            responseCode: 200,
            responseHeaders: [
              { name: 'Content-Type', value: asset.contentType },
              { name: 'Cache-Control', value: 'no-store' },
            ],
            body: asset.body.toString('base64'),
          }, sessionId);
        } else {
          await cdp.send('Fetch.fulfillRequest', {
            requestId: params.requestId,
            responseCode: 404,
            responseHeaders: [{ name: 'Content-Type', value: 'text/plain; charset=utf-8' }],
            body: Buffer.from('Not Found').toString('base64'),
          }, sessionId);
        }
      } catch {}
    });

    const pageErrors = [];
    const consoleErrors = [];
    cdp.on('Runtime.exceptionThrown', (params, sid) => {
      if (sid === sessionId) {
        pageErrors.push(params.exceptionDetails?.exception?.description || params.exceptionDetails?.text || 'Exception');
      }
    });
    cdp.on('Runtime.consoleAPICalled', (params, sid) => {
      if (sid === sessionId && params.type === 'error') {
        consoleErrors.push(params.args.map((a) => a.value ?? a.description ?? '').join(' '));
      }
    });

    await cdp.send('Page.addScriptToEvaluateOnNewDocument', {
      source: buildInitMockScript(),
    }, sessionId);

    const loaded = new Promise((resolve) => {
      cdp.on('Page.loadEventFired', (_p, sid) => {
        if (sid === sessionId) resolve();
      });
    });
    await cdp.send('Page.navigate', { url: `${srv.baseUrl}/index.html` }, sessionId);
    await loaded;
    await cdp.evaluate('new Promise((r) => setTimeout(r, 150))', sessionId);

    return {
      baseUrl: srv.baseUrl,
      cdp,
      pageErrors,
      consoleErrors,
      async eval(expr) {
        return cdp.evaluate(expr, sessionId);
      },
      async click(selector) {
        await cdp.evaluate(`(() => {
          const el = document.querySelector(${JSON.stringify(selector)});
          if (!el) throw new Error('Missing element: ' + ${JSON.stringify(selector)});
          el.click();
        })()`, sessionId);
      },
      async setInputValue(selector, val) {
        await cdp.evaluate(`(() => {
          const el = document.querySelector(${JSON.stringify(selector)});
          if (!el) throw new Error('Missing input: ' + ${JSON.stringify(selector)});
          el.value = ${JSON.stringify(String(val))};
          el.dispatchEvent(new Event('input', { bubbles: true }));
          el.dispatchEvent(new Event('change', { bubbles: true }));
        })()`, sessionId);
      },
      async uploadCsv(selector, filename, text) {
        await cdp.evaluate(`(() => {
          const input = document.querySelector(${JSON.stringify(selector)});
          if (!input) throw new Error('Missing file input: ' + ${JSON.stringify(selector)});
          const dt = new DataTransfer();
          const file = new File([${JSON.stringify(text)}], ${JSON.stringify(filename)}, { type: 'text/csv' });
          dt.items.add(file);
          input.files = dt.files;
          input.dispatchEvent(new Event('change', { bubbles: true }));
        })()`, sessionId);
      },
      async text(selector) {
        return cdp.evaluate(`document.querySelector(${JSON.stringify(selector)})?.textContent?.trim() ?? ''`, sessionId);
      },
      async close() {
        try { if (cdp) cdp.close(); } catch {}
        if (proc && !proc.killed) {
          try {
            if (process.platform === 'win32' && proc.pid) {
              execFileSync('taskkill', ['/F', '/T', '/PID', String(proc.pid)], { stdio: 'ignore' });
            } else {
              proc.kill('SIGKILL');
            }
          } catch {}
        }
        try { await srv.close(); } catch {}
        for (let attempt = 0; attempt < 8; attempt++) {
          try {
            fs.rmSync(userDataDir, { recursive: true, force: true });
            break;
          } catch {
            await new Promise((r) => setTimeout(r, 120));
          }
        }
      },
    };
  } catch (err) {
    try { if (cdp) cdp.close(); } catch {}
    if (proc && !proc.killed) {
      try {
        if (process.platform === 'win32' && proc.pid) {
          execFileSync('taskkill', ['/F', '/T', '/PID', String(proc.pid)], { stdio: 'ignore' });
        } else {
          proc.kill('SIGKILL');
        }
      } catch {}
    }
    try { await srv.close(); } catch {}
    for (let attempt = 0; attempt < 6; attempt++) {
      try {
        fs.rmSync(userDataDir, { recursive: true, force: true });
        break;
      } catch {
        await new Promise((r) => setTimeout(r, 120));
      }
    }
    throw err;
  }
}
