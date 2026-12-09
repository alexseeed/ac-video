import { test } from 'node:test';
import assert from 'node:assert/strict';
import { createServer, type IncomingMessage, type ServerResponse } from 'node:http';
import path from 'node:path';
import { RenderError, Screenshotter, type WebsiteLookup } from '../src/render.js';
import { requireEnv, testDir } from './helpers.js';

// SSRF2-Integration: Rebinding, Unterressourcen-Redirect, NAT64-Literal, NXDOMAIN-Diagnose.
// Ohne Test-Ausnahme; Fixtures ueber Host-Resolver-Regeln wie in ssrf-capture.test.ts.
delete process.env.ALLOW_PRIVATE_WEBSITES;

const PUBLIC_HOST = 'ssrf2-public.invalid';
const FLIP_HOST = 'ssrf2-flip.invalid';
const NX_HOST = 'ssrf2-nx.invalid';
// Nur PUBLIC_HOST umgeht den Proxy per Resolver-Regel; FLIP_HOST geht durch den Proxy,
// damit dessen eigene Auflösung (privat ab dem zweiten Aufruf) greift.
process.env.CHROMIUM_HOST_RESOLVER_RULES = `MAP ${PUBLIC_HOST} 127.0.0.1`;

const OEFFENTLICH = [{ address: '93.184.216.34', family: 4 as const }];
let flipAufrufe = 0;
const lookup: WebsiteLookup = async hostname => {
  if (hostname === PUBLIC_HOST) return OEFFENTLICH;
  // Rebinding: erste Antwort oeffentlich, danach privat.
  if (hostname === FLIP_HOST) return ++flipAufrufe === 1 ? OEFFENTLICH : [{ address: '127.0.0.1', family: 4 as const }];
  if (hostname === NX_HOST) throw Object.assign(new Error(`getaddrinfo ENOTFOUND ${hostname}`), { code: 'ENOTFOUND' });
  throw new Error(`unexpected lookup: ${hostname}`);
};

const FIXTURE = '<!doctype html><html><head><meta charset="utf-8"><title>SSRF2 fixture</title><style>html,body{margin:0;background:#fff}</style></head>'
  + '<body><div style="width:600px;height:400px;background:#123456"><h1 style="color:#fff">Fixture</h1></div>'
  + '<div style="height:2000px"></div><footer>Ende</footer></body></html>';

function page(inner: string): string {
  return '<!doctype html><html><head><meta charset="utf-8"><title>SSRF2 fixture</title><style>html,body{margin:0;background:#fff}</style></head>'
    + `<body><div style="width:600px;height:400px;background:#123456"><h1 style="color:#fff">Fixture</h1></div>${inner}<div style="height:2000px"></div><footer>Ende</footer></body></html>`;
}

async function listen(handler: (request: IncomingMessage, response: ServerResponse) => void) {
  let hits = 0;
  const server = createServer((request, response) => { hits++; handler(request, response); });
  await new Promise<void>(resolve => server.listen(0, '127.0.0.1', resolve));
  return {
    port: (server.address() as { port: number }).port, hits: () => hits,
    close: () => new Promise<void>((resolve, reject) => server.close(error => error ? reject(error) : resolve())),
  };
}

const dir = testDir('ssrf2-capture');
let shared: Screenshotter | undefined;
function screenshots(): Screenshotter {
  return shared ??= new Screenshotter(dir, 1, 30_000, lookup);
}
test.after(() => shared?.close());

test('Rebinding wird gesperrt und erreicht privat nie (SSRF2)', { timeout: 120_000 }, async t => {
  if (!requireEnv(t, 'ffmpeg', 'chromium')) return;
  flipAufrufe = 0;
  const server = await listen((_request, response) => { response.setHeader('content-type', 'text/html'); response.end(FIXTURE); });
  try {
    await assert.rejects(screenshots().capture(`http://${FLIP_HOST}:${server.port}/`, path.join(dir, 'rebinding.png')),
      (error: unknown) => error instanceof RenderError && error.reason === 'website_unreachable' && error.detail === 'blocked_private');
    assert.equal(server.hits(), 0);
  } finally { await server.close(); }
});

test('Unterressource mit 302 auf privat laedt nicht, Seite schon (SSRF2)', { timeout: 120_000 }, async t => {
  if (!requireEnv(t, 'ffmpeg', 'chromium')) return;
  const inner = await listen((_request, response) => { response.setHeader('content-type', 'image/png'); response.end(Buffer.from([])); });
  const outer = await listen((request, response) => {
    if (request.url === '/umleitung') {
      response.writeHead(302, { location: `http://127.0.0.1:${inner.port}/geheim.png` }); response.end(); return;
    }
    response.setHeader('content-type', 'text/html');
    response.end(page(`<img src="/umleitung" width="10" height="10" alt="">`));
  });
  try {
    const capture = await screenshots().capture(`http://${PUBLIC_HOST}:${outer.port}/`, path.join(dir, 'sub302.png'));
    assert.equal(inner.hits(), 0);
    assert.equal(typeof capture.recordedAt, 'string');
  } finally { await outer.close(); await inner.close(); }
});

test('NAT64-Literal mit privater IPv4 wird gesperrt (SSRF2)', { timeout: 120_000 }, async t => {
  if (!requireEnv(t, 'ffmpeg', 'chromium')) return;
  await assert.rejects(screenshots().capture('http://[64:ff9b::7f00:1]/', path.join(dir, 'nat64.png')),
    (error: unknown) => error instanceof RenderError && error.reason === 'website_unreachable' && error.detail === 'blocked_private');
});

test('NXDOMAIN meldet name_not_resolved statt blocked_private (SSRF2)', { timeout: 120_000 }, async t => {
  if (!requireEnv(t, 'ffmpeg', 'chromium')) return;
  await assert.rejects(screenshots().capture(`http://${NX_HOST}/`, path.join(dir, 'nxdomain.png')),
    (error: unknown) => error instanceof RenderError && error.reason === 'website_unreachable' && error.detail === 'name_not_resolved');
});
