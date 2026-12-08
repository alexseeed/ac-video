import { test } from 'node:test';
import assert from 'node:assert/strict';
import { createServer } from 'node:http';
import { readFile, rm } from 'node:fs/promises';
import path from 'node:path';
import type { Browser } from 'playwright';
import { brandTokens, hasParkingMarker, matchesBrandToken, RenderError, Screenshotter } from '../src/render.js';
import { allowPrivateWebsites, requireEnv, testDir } from './helpers.js';
allowPrivateWebsites();

test('brand tokens drop TLD, subdomains, short and generic parts, normalize umlauts and add the glued spelling', () => {
  const cases: [string, string[]][] = [
    ['www.muster-bau.de', ['muster', 'musterbau']],
    ['muster-bau.example', ['muster', 'musterbau']],
    ['shop.muster-bau.de', ['muster', 'musterbau']],
    ['WWW.MUSTER-BAU.DE', ['muster', 'musterbau']],
    ['muster-bau.example:8443', ['muster', 'musterbau']],
    ['online-shop.example', []],
    ['team-web.digital', []],
    ['agentur-musterfrau.de', ['musterfrau']],
    ['müller-bau.de', ['mueller', 'muellerbau']],
    ['grüezi-service123.ch', ['grueezi']],
    ['haus-und-hof-24.de', []],
    ['mueller-werbedesign.example', ['mueller', 'muellerwerbedesign']],
    ['xn--mller-werbedesign-22b.example', ['mueller', 'muellerwerbedesign']],
    ['ayla-grafik.example', ['ayla', 'aylagrafik']],
    ['paul-muster.example', ['paul', 'muster', 'paulmuster']],
    ['werbedesign-marketing.example', []],
    ['berlin-werbung.example', []],
    ['koeln.example', []],
    ['muenchen-immobilien.example', []],
    ['zuerich.example', []],
    ['musterhaus-berlin.example', ['musterhaus', 'musterhausberlin']],
    ['a.de', []],
    ['127.0.0.1', []],
  ];
  for (const [host, expected] of cases) assert.deepEqual(brandTokens(host), expected, host);
});

test('parking markers match whole words and phrases only', () => {
  const cases: [string, string, boolean][] = [
    ['Muster Bau GmbH', 'Willkommen bei Muster Bau. Wir bauen Häuser.', false],
    ['muster-bau.example', 'Diese Domain kann gekauft werden.', true],
    ['This domain is for sale', 'Make an offer today.', true],
    ['Muster Bau', 'Unsere Website coming soon.', true],
    ['Baustelle', 'Hier entsteht die neue Website.', true],
    ['Fremde Firma', 'This domain is parked with Sedo.', true],
    ['Muster Bau', 'Payment via Dan.com escrow.', true],
    ['Muster Bau', 'DNS by Bodis.', true],
    ['Muster Bau', 'Monetized by ParkingCrew.', true],
    ['Muster Bau', 'Domain kaufen Sie hier günstig.', true],
    ['Muster Bau', 'Under construction since 2024.', true],
    ['Muster Bau', 'Ansprechpartner: Jordan Berger.', false],
    ['Sedona Reisen', 'Ihr Reisebüro in der Stadt.', false],
    ['Muster Bau', 'Wir parken Ihre Möbel fachgerecht ein.', false],
    ['Muster Bau', 'Bautenstand: termingerecht fertig.', false],
  ];
  for (const [title, text, expected] of cases) assert.equal(hasParkingMarker(title, text), expected, `${title} / ${text}`);
});

test('brand match accepts host, title or imprint text as whole words and rejects empty tokens', () => {
  const cases: [string[], string, string, string | undefined, boolean][] = [
    [['muster'], 'muster-bau-neu.example', 'Neu', '', true],
    [['muster'], 'fremde-firma.example', 'Muster Bau – Neu', '', true],
    [['muster'], 'fremde-firma.example', 'Fremde Firma', 'Impressum: Muster Bau GmbH', true],
    [['muster'], 'fremde-firma.example', 'Fremde Firma', 'Impressum: Fremde Firma AG', false],
    [['muster'], 'fremde-firma.example', 'Fremde Firma', undefined, false],
    [[], 'muster-bau.example', 'Muster Bau', undefined, false],
    [['mueller'], 'fremde-firma.example', 'Müller Bau GmbH', undefined, true],
    [['grueezi'], 'grueezi.example', 'Firma', undefined, true],
    [['bau'], 'fremde-firma.example', 'Muster Bau GmbH', '', false],
    [['muster'], 'mustermann.example', 'Mustermann Immobilien', 'Impressum der Mustermann Immobilien GmbH', false],
    [['muster', 'musterbau'], 'mustermann.example', 'Mustermann Immobilien', '', false],
    [['muster'], 'musterbau.example', 'Musterbau GmbH', '', false],
    [['muster', 'bau'], 'musterbau.example', 'Musterbau GmbH', '', true],
    [['muster', 'musterbau'], 'musterbau.example', 'Musterbau GmbH', '', true],
    [['mueller', 'muellerwerbedesign'], 'schmidt-werbedesign.example', 'Schmidt Werbedesign', 'Impressum der Schmidt Werbedesign GbR', false],
    [['mueller', 'muellerwerbedesign'], 'xn--mller-werbedesign-22b.example', 'Firma', '', true],
    [['werbedesign'], 'schmidt-werbedesign.example', 'Schmidt Werbedesign', '', false],
    [['berlin'], 'berlin-xyz.example', 'Berlin XYZ', '', false],
    [['berlin'], 'fremde-firma.example', 'Fremde Firma', 'Impressum: Sitz in Berlin', false],
    [['paul', 'muster', 'paulmuster'], 'fremde-firma.example', 'Fremde Firma', 'Impressum: Paul Beispiel', false],
    [['paul', 'muster', 'paulmuster'], 'fremde-firma.example', 'Fremde Firma', 'Impressum: Paul Muster', true],
    [['paul', 'zauder', 'paulzauder'], 'fremde-firma.example', 'Fremde Firma', 'Impressum: Paul Zauder', true],
    [['ayla', 'paul', 'aylapaul'], 'fremde-firma.example', 'Fremde Firma', 'Impressum: Ayla Paul', true],
  ];
  for (const [tokens, host, title, imprint, expected] of cases) {
    assert.equal(matchesBrandToken(tokens, host, title, imprint), expected, `${tokens} / ${host} / ${title} / ${imprint}`);
  }
});

test('place and genre words never match alone, IDN hosts decode, short tokens need a second hit', () => {
  const cases: [string, string, string, string, boolean][] = [
    ['mueller-werbedesign.example', 'schmidt-werbedesign.example', 'Schmidt Werbedesign', 'Impressum der Schmidt Werbedesign GbR', false],
    ['mueller-werbedesign.example', 'xn--mller-werbedesign-22b.example', 'Firma', '', true],
    ['paul-muster.example', 'fremde-firma.example', 'Fremde Firma', 'Impressum: Paul Beispiel', false],
    ['paul-muster.example', 'fremde-firma.example', 'Fremde Firma', 'Impressum: Paul Muster', true],
    ['berlin-werbung.example', 'fremde-firma.example', 'Fremde Firma', 'Impressum: Fremde Firma AG, Beispielstraße 1, 10115 Berlin', false],
    ['berlin-werbung.example', 'berlin-xyz.example', 'Berlin XYZ', '', false],
    ['musterhaus-berlin.example', 'musterhaus.example', 'Musterhaus GmbH', '', true],
  ];
  for (const [oldHost, targetHost, title, imprint, expected] of cases) {
    assert.equal(matchesBrandToken(brandTokens(oldHost), targetHost, title, imprint), expected, `${oldHost} -> ${targetHost} / ${title} / ${imprint}`);
  }
});

function mockBrowser(screenshots: Screenshotter, goto: (url: string) => Promise<{ status: () => number } | null>) {
  const gotos: string[] = [];
  let current = 'about:blank';
  const page = {
    async goto(url: string) { gotos.push(url); current = url; return await goto(url); },
    url: () => current,
    async addStyleTag() {}, async evaluate() { return 0; },
    async waitForTimeout() {}, async waitForLoadState() {}, async screenshot() { return Buffer.alloc(0); },
    viewportSize: () => ({ width: 1920, height: 1080 }), mouse: { async move() {} },
  };
  const browser = { async newContext() { return { async newPage() { return page; }, async close() {} }; }, async close() {} };
  // Exercise the fallback trigger without browser startup; the mock never reaches rendering.
  (screenshots as unknown as { browser: Promise<Browser> }).browser = Promise.resolve(browser as unknown as Browser);
  return gotos;
}

test('only an https SSL failure retries over http; other failures keep one navigation', async t => {
  const fail = (message: string) => async (url: string): Promise<{ status: () => number } | null> => { throw new Error(`${message} at ${url}`); };
  const cases = [
    { name: 'DNS failure', url: 'https://muster-bau.example/', goto: fail('page.goto: net::ERR_NAME_NOT_RESOLVED'), reason: 'website_unreachable', gotos: 1 },
    { name: 'connection failure', url: 'https://muster-bau.example/', goto: fail('page.goto: net::ERR_CONNECTION_REFUSED'), reason: 'website_unreachable', gotos: 1 },
    { name: 'navigation timeout', url: 'https://muster-bau.example/', goto: fail('page.goto: Timeout 45000ms exceeded'), reason: 'render_failed', gotos: 1 },
    { name: 'HTTP 404', url: 'https://muster-bau.example/', goto: async () => ({ status: () => 404 }), reason: 'website_unreachable', gotos: 1 },
    { name: 'SSL failure on plain http', url: 'http://muster-bau.example/', goto: fail('page.goto: net::ERR_SSL_PROTOCOL_ERROR'), reason: 'website_unreachable', gotos: 1 },
    { name: 'SSL failure retries over http', url: 'https://muster-bau.example/', goto: fail('page.goto: net::ERR_SSL_PROTOCOL_ERROR'), reason: 'website_unreachable', gotos: 2 },
    { name: 'certificate failure retries over http', url: 'https://muster-bau.example/', goto: fail('page.goto: net::ERR_CERT_AUTHORITY_INVALID'), reason: 'website_unreachable', gotos: 2 },
  ];
  for (const fixture of cases) await t.test(fixture.name, async () => {
    const dir = testDir('ssl-fallback-trigger'), screenshots = new Screenshotter(dir);
    // The second navigation (where one happens) fails too, so the verdict stays unreachable.
    let calls = 0;
    const gotos = mockBrowser(screenshots, async url => { calls++; return await fixture.goto(url); });
    try {
      await assert.rejects(screenshots.capture(fixture.url, path.join(dir, 'capture.png')),
        (error: unknown) => error instanceof RenderError && error.reason === fixture.reason);
      assert.equal(gotos.length, fixture.gotos);
      assert.equal(calls, fixture.gotos);
      if (fixture.gotos === 2) assert.equal(gotos[1], 'http://muster-bau.example/');
    } finally { await screenshots.close(); await rm(dir, { recursive: true, force: true }); }
  });
});

test('a working https capture makes exactly one navigation and reports no fallback', async () => {
  const dir = testDir('ssl-fallback-no-extra-fetch'), screenshots = new Screenshotter(dir);
  const gotos = mockBrowser(screenshots, async () => ({ status: () => 200 }));
  try {
    const capture = await screenshots.capture('https://muster-bau.example/', path.join(dir, 'capture.png'));
    assert.equal(gotos.length, 1);
    assert.equal(capture.fallback, undefined);
    assert.equal(capture.fallbackHost, undefined);
  } finally { await screenshots.close(); await rm(dir, { recursive: true, force: true }); }
});

const RESOLVER_RULES = ['muster-bau.example', 'muster-bau-neu.example', 'mustermann.example', 'musterbau.example', 'fremde-firma.example', 'online-shop.example'].map(host => `MAP ${host} 127.0.0.1`).join(', ');
function useResolverRules(t: { after: (fn: () => void) => void }) {
  const before = process.env.CHROMIUM_HOST_RESOLVER_RULES;
  process.env.CHROMIUM_HOST_RESOLVER_RULES = RESOLVER_RULES;
  t.after(() => { if (before === undefined) delete process.env.CHROMIUM_HOST_RESOLVER_RULES; else process.env.CHROMIUM_HOST_RESOLVER_RULES = before; });
}
function companyPage(title: string, body: string): string {
  return `<!doctype html><title>${title}</title><style>body{margin:0;background:#fff;color:#000}</style><h1>${title}</h1><div>${body}</div><div style="width:100px;height:100px;background:#000"></div><div style="width:400px;height:200px;background:#888"></div>`;
}

test('an https TLS failure captures the same host over http and logs both hosts', async t => {
  if (!requireEnv(t, 'ffmpeg', 'chromium')) return;
  useResolverRules(t);
  const dir = testDir('ssl-fallback-same-host');
  const server = createServer((_request, response) => {
    response.setHeader('content-type', 'text/html');
    response.end(companyPage('Muster Bau GmbH', 'Willkommen bei der Muster Bau GmbH.'));
  });
  await new Promise<void>(resolve => server.listen(0, '127.0.0.1', resolve));
  const logs: string[] = [];
  t.mock.method(console, 'log', (...args: any[]) => { logs.push(String(args[0])); });
  const screenshotter = new Screenshotter(dir, 1, 60_000);
  try {
    const capture = await screenshotter.capture(`https://muster-bau.example:${(server.address() as { port: number }).port}/`, path.join(dir, 'page.png'));
    assert.equal(capture.fallback, 'http');
    assert.equal(capture.fallbackHost, 'muster-bau.example');
    assert.deepEqual(JSON.parse(await readFile(capture.path + '.capture.json', 'utf8')),
      { recordedAt: capture.recordedAt, fallback: 'http', fallbackHost: 'muster-bau.example' });
    const fallback = logs.map(line => { try { return JSON.parse(line); } catch { return null; } }).find(entry => entry?.event === 'website_fallback_http');
    assert.deepEqual(fallback, { event: 'website_fallback_http', fromHost: 'muster-bau.example', toHost: 'muster-bau.example' });
  } finally { await screenshotter.close(); await new Promise<void>(resolve => server.close(() => resolve())); await rm(dir, { recursive: true, force: true }); }
});

test('an https TLS failure follows an http redirect to a renamed brand host', async t => {
  if (!requireEnv(t, 'ffmpeg', 'chromium')) return;
  useResolverRules(t);
  const dir = testDir('ssl-fallback-redirect');
  const hits: string[] = [];
  const server = createServer((request, response) => {
    hits.push(`${request.headers.host}${request.url}`);
    const port = (server.address() as { port: number }).port;
    if ((request.headers.host ?? '').startsWith('muster-bau.example')) {
      response.writeHead(302, { location: `http://muster-bau-neu.example:${port}/` });
      response.end();
      return;
    }
    response.setHeader('content-type', 'text/html');
    response.end(companyPage('Muster Bau – Neu', 'Willkommen bei Muster Bau am neuen Standort.'));
  });
  await new Promise<void>(resolve => server.listen(0, '127.0.0.1', resolve));
  const screenshotter = new Screenshotter(dir, 1, 60_000);
  try {
    const capture = await screenshotter.capture(`https://muster-bau.example:${(server.address() as { port: number }).port}/`, path.join(dir, 'page.png'));
    assert.equal(capture.fallback, 'http');
    assert.equal(capture.fallbackHost, 'muster-bau-neu.example');
    assert.ok(hits.some(hit => hit.startsWith('muster-bau-neu.example')), 'the redirect target was captured');
  } finally { await screenshotter.close(); await new Promise<void>(resolve => server.close(() => resolve())); await rm(dir, { recursive: true, force: true }); }
});

test('an http redirect to a foreign brand is rejected after checking its imprint', async t => {
  if (!requireEnv(t, 'ffmpeg', 'chromium')) return;
  useResolverRules(t);
  const dir = testDir('ssl-fallback-foreign');
  const hits: string[] = [];
  const server = createServer((request, response) => {
    hits.push(`${request.headers.host}${request.url}`);
    const port = (server.address() as { port: number }).port;
    response.setHeader('content-type', 'text/html');
    if ((request.headers.host ?? '').startsWith('muster-bau.example')) {
      response.writeHead(302, { location: `http://fremde-firma.example:${port}/` });
      response.end();
      return;
    }
    if (request.url === '/impressum') { response.end(companyPage('Impressum', 'Impressum der Fremden Firma AG, Beispielstraße 1, 10115 Berlin.')); return; }
    response.end(companyPage('Fremde Firma AG', 'Willkommen bei der Fremden Firma AG. <a href="/impressum">Impressum</a>'));
  });
  await new Promise<void>(resolve => server.listen(0, '127.0.0.1', resolve));
  const screenshotter = new Screenshotter(dir, 1, 30_000);
  try {
    await assert.rejects(screenshotter.capture(`https://muster-bau.example:${(server.address() as { port: number }).port}/`, path.join(dir, 'page.png')),
      (error: unknown) => error instanceof RenderError && error.reason === 'website_unreachable');
    assert.ok(hits.some(hit => hit.endsWith('/impressum')), 'the foreign imprint was checked before rejecting');
  } finally { await screenshotter.close(); await new Promise<void>(resolve => server.close(() => resolve())); await rm(dir, { recursive: true, force: true }); }
});

test('a foreign redirect is accepted when its imprint names the old brand', async t => {
  if (!requireEnv(t, 'ffmpeg', 'chromium')) return;
  useResolverRules(t);
  const dir = testDir('ssl-fallback-imprint');
  const server = createServer((request, response) => {
    const port = (server.address() as { port: number }).port;
    response.setHeader('content-type', 'text/html');
    if ((request.headers.host ?? '').startsWith('muster-bau.example')) {
      response.writeHead(302, { location: `http://fremde-firma.example:${port}/` });
      response.end();
      return;
    }
    if (request.url === '/impressum') { response.end(companyPage('Impressum', 'Impressum: Muster Bau GmbH, Beispielstraße 1.')); return; }
    response.end(companyPage('Fremde Firma AG', 'Willkommen bei der Fremden Firma AG. <a href="/impressum">Impressum</a>'));
  });
  await new Promise<void>(resolve => server.listen(0, '127.0.0.1', resolve));
  const screenshotter = new Screenshotter(dir, 1, 60_000);
  try {
    const capture = await screenshotter.capture(`https://muster-bau.example:${(server.address() as { port: number }).port}/`, path.join(dir, 'page.png'));
    assert.equal(capture.fallback, 'http');
    assert.equal(capture.fallbackHost, 'fremde-firma.example');
  } finally { await screenshotter.close(); await new Promise<void>(resolve => server.close(() => resolve())); await rm(dir, { recursive: true, force: true }); }
});

test('an http redirect to a lookalike brand is rejected when only a substring matches', async t => {
  if (!requireEnv(t, 'ffmpeg', 'chromium')) return;
  useResolverRules(t);
  const dir = testDir('ssl-fallback-lookalike');
  const hits: string[] = [];
  const server = createServer((request, response) => {
    hits.push(`${request.headers.host}${request.url}`);
    const port = (server.address() as { port: number }).port;
    response.setHeader('content-type', 'text/html');
    if ((request.headers.host ?? '').startsWith('muster-bau.example')) {
      response.writeHead(302, { location: `http://mustermann.example:${port}/` });
      response.end();
      return;
    }
    if (request.url === '/impressum') { response.end(companyPage('Impressum', 'Impressum der Mustermann Immobilien GmbH, Beispielstraße 1, 10115 Berlin.')); return; }
    response.end(companyPage('Mustermann Immobilien', 'Willkommen bei Mustermann Immobilien. <a href="/impressum">Impressum</a>'));
  });
  await new Promise<void>(resolve => server.listen(0, '127.0.0.1', resolve));
  const screenshotter = new Screenshotter(dir, 1, 30_000);
  try {
    await assert.rejects(screenshotter.capture(`https://muster-bau.example:${(server.address() as { port: number }).port}/`, path.join(dir, 'page.png')),
      (error: unknown) => error instanceof RenderError && error.reason === 'website_unreachable');
    assert.ok(hits.some(hit => hit.endsWith('/impressum')), 'the lookalike imprint was checked before rejecting');
  } finally { await screenshotter.close(); await new Promise<void>(resolve => server.close(() => resolve())); await rm(dir, { recursive: true, force: true }); }
});

test('an http redirect to the glued brand spelling is accepted', async t => {
  if (!requireEnv(t, 'ffmpeg', 'chromium')) return;
  useResolverRules(t);
  const dir = testDir('ssl-fallback-glued');
  const hits: string[] = [];
  const server = createServer((request, response) => {
    hits.push(`${request.headers.host}${request.url}`);
    const port = (server.address() as { port: number }).port;
    if ((request.headers.host ?? '').startsWith('muster-bau.example')) {
      response.writeHead(302, { location: `http://musterbau.example:${port}/` });
      response.end();
      return;
    }
    response.setHeader('content-type', 'text/html');
    response.end(companyPage('Musterbau GmbH', 'Willkommen bei der Musterbau GmbH.'));
  });
  await new Promise<void>(resolve => server.listen(0, '127.0.0.1', resolve));
  const screenshotter = new Screenshotter(dir, 1, 60_000);
  try {
    const capture = await screenshotter.capture(`https://muster-bau.example:${(server.address() as { port: number }).port}/`, path.join(dir, 'page.png'));
    assert.equal(capture.fallback, 'http');
    assert.equal(capture.fallbackHost, 'musterbau.example');
    assert.ok(hits.some(hit => hit.startsWith('musterbau.example')), 'the glued brand host was captured');
  } finally { await screenshotter.close(); await new Promise<void>(resolve => server.close(() => resolve())); await rm(dir, { recursive: true, force: true }); }
});

test('an https TLS failure never captures a parking page', async t => {
  if (!requireEnv(t, 'ffmpeg', 'chromium')) return;
  useResolverRules(t);
  const dir = testDir('ssl-fallback-parked');
  const hits: string[] = [];
  const server = createServer((request, response) => {
    hits.push(`${request.headers.host}${request.url}`);
    response.setHeader('content-type', 'text/html');
    response.end(companyPage('muster-bau.example', 'Diese Domain kann gekauft werden.'));
  });
  await new Promise<void>(resolve => server.listen(0, '127.0.0.1', resolve));
  const screenshotter = new Screenshotter(dir, 1, 30_000);
  try {
    await assert.rejects(screenshotter.capture(`https://muster-bau.example:${(server.address() as { port: number }).port}/`, path.join(dir, 'page.png')),
      (error: unknown) => error instanceof RenderError && error.reason === 'website_unreachable');
    assert.ok(hits.length > 0, 'the http fallback was attempted before rejecting the parking page');
  } finally { await screenshotter.close(); await new Promise<void>(resolve => server.close(() => resolve())); await rm(dir, { recursive: true, force: true }); }
});

test('a brand of only generic words is rejected without a capture', async t => {
  if (!requireEnv(t, 'ffmpeg', 'chromium')) return;
  useResolverRules(t);
  const dir = testDir('ssl-fallback-generic');
  const hits: string[] = [];
  const server = createServer((request, response) => {
    hits.push(`${request.headers.host}${request.url}`);
    response.setHeader('content-type', 'text/html');
    response.end(companyPage('Online Shop Beispiel', 'Willkommen in unserem Online-Shop.'));
  });
  await new Promise<void>(resolve => server.listen(0, '127.0.0.1', resolve));
  const screenshotter = new Screenshotter(dir, 1, 30_000);
  try {
    await assert.rejects(screenshotter.capture(`https://online-shop.example:${(server.address() as { port: number }).port}/`, path.join(dir, 'page.png')),
      (error: unknown) => error instanceof RenderError && error.reason === 'website_unreachable');
    assert.ok(hits.length > 0, 'the http fallback was attempted before rejecting the generic brand');
  } finally { await screenshotter.close(); await new Promise<void>(resolve => server.close(() => resolve())); await rm(dir, { recursive: true, force: true }); }
});

test('https DNS and connection failures stay unreachable without a fallback', async t => {
  if (!requireEnv(t, 'chromium')) return;
  const dir = testDir('ssl-fallback-no-fallback');
  const screenshotter = new Screenshotter(dir, 1, 30_000);
  try {
    await assert.rejects(screenshotter.capture('https://muster-bau-unbekannt-xyz123.example/', path.join(dir, 'dns.png')),
      (error: unknown) => error instanceof RenderError && error.reason === 'website_unreachable');
    const probe = createServer();
    await new Promise<void>(resolve => probe.listen(0, '127.0.0.1', resolve));
    const closedPort = (probe.address() as { port: number }).port;
    await new Promise<void>(resolve => probe.close(() => resolve()));
    await assert.rejects(screenshotter.capture(`https://127.0.0.1:${closedPort}/`, path.join(dir, 'refused.png')),
      (error: unknown) => error instanceof RenderError && error.reason === 'website_unreachable');
  } finally { await screenshotter.close(); await rm(dir, { recursive: true, force: true }); }
});
