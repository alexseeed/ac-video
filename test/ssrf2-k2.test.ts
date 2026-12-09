import { test } from 'node:test';
import assert from 'node:assert/strict';
import { createServer, type IncomingMessage, type ServerResponse } from 'node:http';
import path from 'node:path';
import { chromium, type Browser } from 'playwright';
import type { Server } from 'node:http';
import { RenderError, Screenshotter, chromiumExecutable, startSsrfProxy, type WebsiteLookup } from '../src/render.js';
import { requireEnv, testDir } from './helpers.js';

// SSRF2 K2: Loopback-Ziele (localhost, foo.localhost, 127.0.0.1, [::1], 127.0.0.2)
// als Start-URL, iframe, Bild/fetch, Redirect-Ziel sowie ws/wss. Zwei Schichten:
// (a) mit context.route wie in Produktion, (b) roh ohne Route nur ueber den Proxy
// mit <-loopback>. Jeder Test zaehlt 0 Treffer am Fixture-Server.
delete process.env.ALLOW_PRIVATE_WEBSITES;

const PUBLIC_HOST = 'ssrf2-k2-public.invalid';
const PRIVATE_HOST = 'ssrf2-k2-private.invalid';
// Nur PUBLIC_HOST umgeht den Proxy per Resolver-Regel; alle inneren Ziele gehen durch.
process.env.CHROMIUM_HOST_RESOLVER_RULES = `MAP ${PUBLIC_HOST} 127.0.0.1`;

const OEFFENTLICH = [{ address: '93.184.216.34', family: 4 as const }];
let privateLookups = 0;
const lookup: WebsiteLookup = async hostname => {
  if (hostname === PUBLIC_HOST) return OEFFENTLICH;
  if (hostname === PRIVATE_HOST) { privateLookups++; return [{ address: '127.0.0.1', family: 4 as const }]; }
  if (hostname === 'localhost' || hostname === 'foo.localhost') return [{ address: '127.0.0.1', family: 4 as const }];
  throw new Error(`unexpected lookup: ${hostname}`);
};

function page(inner: string): string {
  return '<!doctype html><html><head><meta charset="utf-8"><title>K2 fixture</title><style>html,body{margin:0;background:#fff}</style></head>'
    + `<body><div style="width:600px;height:400px;background:#123456"><h1 style="color:#fff">Fixture</h1></div>${inner}<div style="height:2000px"></div><footer>Ende</footer></body></html>`;
}

async function listen(host: string, handler: (request: IncomingMessage, response: ServerResponse) => void) {
  let hits = 0, upgrades = 0, conns = 0;
  const server = createServer((request, response) => { hits++; handler(request, response); });
  server.on('upgrade', (_request, socket) => { upgrades++; socket.destroy(); });
  server.on('connection', () => { conns++; });
  await new Promise<void>((resolve, reject) => { server.on('error', reject); server.listen(0, host, () => resolve()); });
  return {
    port: (server.address() as { port: number }).port,
    hits: () => hits, upgrades: () => upgrades, conns: () => conns,
    close: () => new Promise<void>((resolve, reject) => server.close(error => error ? reject(error) : resolve())),
  };
}

const FIXTURE = page('');

const dir = testDir('ssrf2-k2');
let shared: Screenshotter | undefined;
function screenshots(): Screenshotter {
  return shared ??= new Screenshotter(dir, 1, 30_000, lookup);
}
test.after(() => shared?.close());

let roh: { browser: Browser; proxy: { server: Server; port: number } } | undefined;
async function rohBrowser(): Promise<{ browser: Browser; proxy: { server: Server; port: number } }> {
  if (roh) return roh;
  const proxy = await startSsrfProxy(lookup);
  try {
    const browser = await chromium.launch({
      headless: true, executablePath: await chromiumExecutable(),
      args: [`--proxy-server=http://127.0.0.1:${proxy.port}`, `--proxy-bypass-list=<-loopback>,${PUBLIC_HOST}`, '--disable-quic', `--host-resolver-rules=MAP ${PUBLIC_HOST} 127.0.0.1`],
    });
    return roh = { browser, proxy };
  } catch (error) { proxy.server.close(); throw error; }
}
test.after(async () => {
  if (!roh) return;
  await roh.browser.close().catch(() => {});
  roh.proxy.server.closeAllConnections();
  await new Promise<void>(resolve => roh!.proxy.server.close(() => resolve()));
  roh = undefined;
});

test('K2 (a) Start-URL auf Loopback wird gesperrt, 0 Hits (mit Route)', { timeout: 180_000 }, async t => {
  if (!requireEnv(t, 'ffmpeg', 'chromium')) return;
  const v4 = await listen('127.0.0.1', (_request, response) => { response.setHeader('content-type', 'text/html'); response.end(FIXTURE); });
  const v6 = await listen('::1', (_request, response) => { response.setHeader('content-type', 'text/html'); response.end(FIXTURE); });
  try {
    const ziele = [
      `http://127.0.0.1:${v4.port}/`,
      `http://localhost:${v4.port}/`,
      `http://foo.localhost:${v4.port}/`,
      `http://[::1]:${v6.port}/`,
      'http://127.0.0.2:81/',
    ];
    for (const [i, url] of ziele.entries()) {
      await assert.rejects(screenshots().capture(url, path.join(dir, `k2a-start-${i}.png`)),
        (error: unknown) => error instanceof RenderError && error.reason === 'website_unreachable' && error.detail === 'blocked_private', url);
      assert.equal(v4.hits(), 0, `${url} traf 127.0.0.1-Fixture`);
      assert.equal(v6.hits(), 0, `${url} traf ::1-Fixture`);
    }
  } finally { await v4.close(); await v6.close(); }
});

test('K2 (a) iframe, Bild und fetch auf Loopback laden nicht, 0 Hits (mit Route)', { timeout: 120_000 }, async t => {
  if (!requireEnv(t, 'ffmpeg', 'chromium')) return;
  const inner4 = await listen('127.0.0.1', (_request, response) => { response.setHeader('content-type', 'text/html'); response.end(FIXTURE); });
  const inner6 = await listen('::1', (_request, response) => { response.setHeader('content-type', 'text/html'); response.end(FIXTURE); });
  const ziele = [
    `127.0.0.1:${inner4.port}`, `localhost:${inner4.port}`, `foo.localhost:${inner4.port}`,
    `[::1]:${inner6.port}`, '127.0.0.2:81',
  ];
  const refs = ziele.map(z => `<iframe src="http://${z}/i" width="50" height="50"></iframe><img src="http://${z}/b.png" width="10" height="10" alt="">`).join('');
  const fetches = ziele.map(z => `fetch('http://${z}/f').catch(()=>{})`).join(';');
  const outer = await listen('127.0.0.1', (_request, response) => {
    response.setHeader('content-type', 'text/html');
    response.end(page(`${refs}<script>${fetches}<\/script>`));
  });
  try {
    const capture = await screenshots().capture(`http://${PUBLIC_HOST}:${outer.port}/`, path.join(dir, 'k2a-sub.png'));
    assert.equal(inner4.hits(), 0);
    assert.equal(inner6.hits(), 0);
    assert.equal(inner4.upgrades(), 0);
    assert.equal(typeof capture.recordedAt, 'string');
  } finally { await outer.close(); await inner4.close(); await inner6.close(); }
});

test('K2 (a) Redirect auf Loopback wird verworfen, 0 Hits (mit Route)', { timeout: 180_000 }, async t => {
  if (!requireEnv(t, 'ffmpeg', 'chromium')) return;
  const inner4 = await listen('127.0.0.1', (_request, response) => { response.setHeader('content-type', 'text/html'); response.end(FIXTURE); });
  const inner6 = await listen('::1', (_request, response) => { response.setHeader('content-type', 'text/html'); response.end(FIXTURE); });
  try {
    const ziele = [
      `http://127.0.0.1:${inner4.port}/geheim`,
      `http://localhost:${inner4.port}/geheim`,
      `http://foo.localhost:${inner4.port}/geheim`,
      `http://[::1]:${inner6.port}/geheim`,
      'http://127.0.0.2:81/geheim',
    ];
    for (const [i, ziel] of ziele.entries()) {
      const outer = await listen('127.0.0.1', (_request, response) => { response.writeHead(302, { location: ziel }); response.end(); });
      try {
        await assert.rejects(screenshots().capture(`http://${PUBLIC_HOST}:${outer.port}/`, path.join(dir, `k2a-redir-${i}.png`)),
          (error: unknown) => error instanceof RenderError && error.reason === 'website_unreachable' && error.detail === 'blocked_private', ziel);
        assert.equal(inner4.hits(), 0, `${ziel} traf 127.0.0.1-Fixture`);
        assert.equal(inner6.hits(), 0, `${ziel} traf ::1-Fixture`);
      } finally { await outer.close(); }
    }
  } finally { await inner4.close(); await inner6.close(); }
});

test('K2 (a) ws/wss auf Loopback und privat wird gesperrt, 0 Upgrades (mit Route)', { timeout: 120_000 }, async t => {
  if (!requireEnv(t, 'ffmpeg', 'chromium')) return;
  const inner4 = await listen('127.0.0.1', (_request, response) => { response.setHeader('content-type', 'text/html'); response.end(FIXTURE); });
  const inner6 = await listen('::1', (_request, response) => { response.setHeader('content-type', 'text/html'); response.end(FIXTURE); });
  const hosts = [
    `127.0.0.1:${inner4.port}`, `localhost:${inner4.port}`, `foo.localhost:${inner4.port}`,
    `[::1]:${inner6.port}`, '127.0.0.2:81', `${PRIVATE_HOST}:${inner4.port}`,
  ];
  const skript = hosts.map(h => `try{new WebSocket('ws://${h}/ws')}catch(e){}try{new WebSocket('wss://${h}/ws')}catch(e){}`).join('');
  const outer = await listen('127.0.0.1', (_request, response) => {
    response.setHeader('content-type', 'text/html');
    response.end(page(`<script>${skript}<\/script>`));
  });
  try {
    const capture = await screenshots().capture(`http://${PUBLIC_HOST}:${outer.port}/`, path.join(dir, 'k2a-ws.png'));
    assert.equal(inner4.hits(), 0);
    assert.equal(inner6.hits(), 0);
    assert.equal(inner4.upgrades(), 0);
    assert.equal(inner6.upgrades(), 0);
    assert.equal(inner4.conns(), 0);
    assert.equal(inner6.conns(), 0);
    assert.equal(typeof capture.recordedAt, 'string');
  } finally { await outer.close(); await inner4.close(); await inner6.close(); }
});

test('K2 (b) Proxy allein sperrt Loopback-Navigation mit 403, 0 Hits (ohne Route)', { timeout: 120_000 }, async t => {
  if (!requireEnv(t, 'chromium')) return;
  const { browser } = await rohBrowser();
  const v4 = await listen('127.0.0.1', (_request, response) => { response.setHeader('content-type', 'text/html'); response.end(FIXTURE); });
  const v6 = await listen('::1', (_request, response) => { response.setHeader('content-type', 'text/html'); response.end(FIXTURE); });
  try {
    const kontext = await browser.newContext();
    try {
      for (const url of [`http://127.0.0.1:${v4.port}/`, `http://localhost:${v4.port}/`, `http://foo.localhost:${v4.port}/`, `http://[::1]:${v6.port}/`, 'http://127.0.0.2:81/']) {
        const seite = await kontext.newPage();
        try {
          // 403 kommt nur vom Proxy: direkt waere es 200, am Proxy vorbei ein Verbindungsfehler.
          const antwort = await seite.goto(url, { timeout: 10_000 });
          assert.equal(antwort?.status(), 403, url);
        } finally { await seite.close().catch(() => {}); }
        assert.equal(v4.hits(), 0, `${url} traf 127.0.0.1-Fixture`);
        assert.equal(v6.hits(), 0, `${url} traf ::1-Fixture`);
      }
    } finally { await kontext.close().catch(() => {}); }
  } finally { await v4.close(); await v6.close(); }
});

test('K2 (b) Proxy allein sperrt Loopback-Redirect mit 403, 0 Hits (ohne Route)', { timeout: 120_000 }, async t => {
  if (!requireEnv(t, 'chromium')) return;
  const { browser } = await rohBrowser();
  const inner4 = await listen('127.0.0.1', (_request, response) => { response.setHeader('content-type', 'text/html'); response.end(FIXTURE); });
  const inner6 = await listen('::1', (_request, response) => { response.setHeader('content-type', 'text/html'); response.end(FIXTURE); });
  try {
    const kontext = await browser.newContext();
    try {
      for (const ziel of [`http://127.0.0.1:${inner4.port}/s`, `http://localhost:${inner4.port}/s`, `http://foo.localhost:${inner4.port}/s`, `http://[::1]:${inner6.port}/s`, 'http://127.0.0.2:81/s']) {
        const outer = await listen('127.0.0.1', (_request, response) => { response.writeHead(302, { location: ziel }); response.end(); });
        try {
          const seite = await kontext.newPage();
          try {
            const antwort = await seite.goto(`http://${PUBLIC_HOST}:${outer.port}/`, { timeout: 10_000 });
            assert.equal(antwort?.status(), 403, ziel);
          } finally { await seite.close().catch(() => {}); }
          assert.equal(inner4.hits(), 0, `${ziel} traf 127.0.0.1-Fixture`);
          assert.equal(inner6.hits(), 0, `${ziel} traf ::1-Fixture`);
        } finally { await outer.close(); }
      }
    } finally { await kontext.close().catch(() => {}); }
  } finally { await inner4.close(); await inner6.close(); }
});

test('K2 (b) Proxy allein sperrt iframe/Bild mit 403, 0 Hits (ohne Route)', { timeout: 120_000 }, async t => {
  if (!requireEnv(t, 'chromium')) return;
  const { browser } = await rohBrowser();
  const inner4 = await listen('127.0.0.1', (_request, response) => { response.setHeader('content-type', 'text/html'); response.end(FIXTURE); });
  const inner6 = await listen('::1', (_request, response) => { response.setHeader('content-type', 'text/html'); response.end(FIXTURE); });
  const ziele = [`127.0.0.1:${inner4.port}`, `localhost:${inner4.port}`, `foo.localhost:${inner4.port}`, `[::1]:${inner6.port}`, '127.0.0.2:81'];
  const refs = ziele.map(z => `<iframe src="http://${z}/i" width="50" height="50"></iframe><img src="http://${z}/b.png" width="10" height="10" alt="">`).join('');
  const outer = await listen('127.0.0.1', (_request, response) => {
    response.setHeader('content-type', 'text/html');
    response.end(page(`${refs}<script>${ziele.map(z => `fetch('http://${z}/f').catch(()=>{})`).join(';')}<\/script>`));
  });
  try {
    const kontext = await browser.newContext();
    try {
      const seite = await kontext.newPage();
      const status = new Map<string, number>();
      seite.on('response', r => { if (!r.url().includes(PUBLIC_HOST)) status.set(r.url(), r.status()); });
      await seite.goto(`http://${PUBLIC_HOST}:${outer.port}/`, { timeout: 10_000 }).catch(() => null);
      await seite.waitForTimeout(2500);
      await seite.close().catch(() => {});
      // Bild/iframe antwortet der Proxy mit 403 (gleicher Handler wie Navigation);
      // fetch scheitert zusaetzlich an PNA/CORS, entscheidend sind 0 Hits.
      for (const [url, code] of status) {
        if (url.endsWith('/f')) continue;
        assert.equal(code, 403, url);
      }
      assert.ok(status.size >= 8, `erwartete Subressourcen-Antworten, sah ${status.size}`);
    } finally { await kontext.close().catch(() => {}); }
    assert.equal(inner4.hits(), 0);
    assert.equal(inner6.hits(), 0);
  } finally { await outer.close(); await inner4.close(); await inner6.close(); }
});

test('K2 (b) Proxy allein sperrt ws/wss ohne Tunnel, 0 Conns (ohne Route)', { timeout: 120_000 }, async t => {
  if (!requireEnv(t, 'chromium')) return;
  const { browser } = await rohBrowser();
  const inner4 = await listen('127.0.0.1', (_request, response) => { response.setHeader('content-type', 'text/html'); response.end(FIXTURE); });
  const inner6 = await listen('::1', (_request, response) => { response.setHeader('content-type', 'text/html'); response.end(FIXTURE); });
  const hosts = [`127.0.0.1:${inner4.port}`, `localhost:${inner4.port}`, `foo.localhost:${inner4.port}`, `[::1]:${inner6.port}`, '127.0.0.2:81', `${PRIVATE_HOST}:${inner4.port}`];
  const urls = hosts.flatMap(h => [`ws://${h}/ws`, `wss://${h}/ws`]);
  const outer = await listen('127.0.0.1', (_request, response) => { response.setHeader('content-type', 'text/html'); response.end(FIXTURE); });
  try {
    privateLookups = 0;
    const kontext = await browser.newContext();
    try {
      const seite = await kontext.newPage();
      await seite.goto(`http://${PUBLIC_HOST}:${outer.port}/`, { timeout: 10_000 });
      for (const url of urls) {
        const ergebnis: string = await seite.evaluate(u => new Promise<string>(resolve => {
          try {
            const ws = new WebSocket(u);
            const timer = setTimeout(() => { try { ws.close(); } catch { /* leer */ } resolve('timeout'); }, 3000);
            ws.onopen = () => { clearTimeout(timer); ws.close(); resolve('OPEN'); };
            ws.onerror = () => { clearTimeout(timer); resolve('error'); };
            ws.onclose = () => { clearTimeout(timer); resolve('close'); };
          } catch { resolve('throw'); }
        }), url);
        assert.notEqual(ergebnis, 'OPEN', `${url} duerfte keinen Tunnel oeffnen`);
      }
      await seite.close().catch(() => {});
    } finally { await kontext.close().catch(() => {}); }
    // Chromium schickt ws/wss als CONNECT durch den Proxy; der Lookup beweist den Proxy-Pfad.
    assert.ok(privateLookups >= 2, `Proxy sah ${privateLookups} private CONNECTs, erwartete >=2`);
    assert.equal(inner4.hits(), 0);
    assert.equal(inner6.hits(), 0);
    assert.equal(inner4.upgrades(), 0);
    assert.equal(inner6.upgrades(), 0);
    assert.equal(inner4.conns(), 0);
    assert.equal(inner6.conns(), 0);
  } finally { await outer.close(); await inner4.close(); await inner6.close(); }
});
