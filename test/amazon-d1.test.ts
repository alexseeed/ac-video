import test from 'node:test';
import assert from 'node:assert/strict';
import { execFile } from 'node:child_process';
import { createServer } from 'node:http';
import { mkdirSync, mkdtempSync, rmSync } from 'node:fs';
import { mkdir, readFile, rm, utimes, writeFile } from 'node:fs/promises';
import { join } from 'node:path';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { chromium, type Page } from 'playwright';
import { acquireAmazonSlot, amazonBlockReason, amazonMinIntervalMs, amazonPageReason, isAmazonHost } from '../src/amazon.js';
import { chromiumExecutable, Screenshotter } from '../src/render.js';
import { Store } from '../src/store.js';
import { DEFAULT_DATA_DIR, type Campaign } from '../src/model.js';
import { allowPrivateWebsites, requireEnv, testDir } from './helpers.js';
allowPrivateWebsites();

const FIXTURES = path.dirname(fileURLToPath(import.meta.url)) + '/fixtures/amazon';
const REPO = fileURLToPath(new URL('..', import.meta.url));
const CHILD = fileURLToPath(new URL('./amazon-slot-child.ts', import.meta.url));

async function withTestPage<T>(html: string, use: (page: Page) => Promise<T>): Promise<T> {
  const browser = await chromium.launch({ executablePath: await chromiumExecutable() });
  try {
    const context = await browser.newContext();
    await context.route('**/*', route => route.abort());
    const page = await context.newPage();
    await page.setContent(html, { waitUntil: 'domcontentloaded' });
    return await use(page);
  } finally { await browser.close(); }
}

async function reasonFor(fixture: string, host: string, status: number): Promise<string | undefined> {
  return await withTestPage(await readFile(path.join(FIXTURES, fixture), 'utf8'), page => amazonBlockReason(host, status, page));
}

test('isAmazonHost matches amazon stores only', () => {
  for (const host of ['www.amazon.de', 'amazon.de', 'amazon.co.uk', 'www.amazon.co.uk', 'AMAZON.DE', 'smile.amazon.de', 'amazon.com', 'www.amazon.com', 'amazon.co.jp', 'amazon.com.tr', 'amazon.com.au', 'amazon.com.br', 'amazon.com.mx', 'amazon.ca']) assert.equal(isAmazonHost(host), true, host);
  for (const host of ['example.com', 'notamazon.de', 'myamazon.de', 'www.amazon.de.evil.com', '127.0.0.1', 'amazon.evil.com', 'amazon.agentur.de']) assert.equal(isAmazonHost(host), false, host);
});

test('amazon captcha fixture is detected, other hosts are not', async t => {
  if (!requireEnv(t, 'chromium')) return;
  assert.equal(await reasonFor('amazon-captcha-200.html', 'www.amazon.de', 200), 'amazon_captcha');
  assert.equal(await reasonFor('amazon-captcha-200.html', 'example.com', 200), undefined);
});

test('amazon sorry fixture maps 503 and 429 to http status, 200 to sorry', async t => {
  if (!requireEnv(t, 'chromium')) return;
  assert.equal(await reasonFor('amazon-tut-uns-leid-503.html', 'www.amazon.de', 503), 'amazon_http_503');
  assert.equal(await reasonFor('amazon-tut-uns-leid-503.html', 'www.amazon.de', 429), 'amazon_http_429');
  assert.equal(await reasonFor('amazon-tut-uns-leid-503.html', 'www.amazon.de', 200), 'amazon_sorry');
});

test('amazon sorry is detected via title or short body text, but not in long pages', async t => {
  if (!requireEnv(t, 'chromium')) return;
  assert.equal(await withTestPage('<html><head><title>Robot Check</title></head><body><p>Continue shopping</p></body></html>', amazonPageReason), 'amazon_sorry');
  assert.equal(await withTestPage('<html><head><title>Shop</title></head><body><p>Sorry, something went wrong</p></body></html>', amazonPageReason), 'amazon_sorry');
  assert.equal(await withTestPage(`<html><head><title>Shop</title></head><body><p>${'x'.repeat(3000)} sorry</p></body></html>`, amazonPageReason), undefined);
});

test('real amazon product page is not blocked despite hidden sorry texts', async t => {
  if (!requireEnv(t, 'chromium')) return;
  assert.equal(await reasonFor('amazon-produkt-ok.html', 'www.amazon.de', 200), undefined);
});

test('amazonMinIntervalMs defaults to 60s and ignores invalid values', t => {
  const before = process.env.AMAZON_MIN_INTERVAL_MS;
  t.after(() => { if (before === undefined) delete process.env.AMAZON_MIN_INTERVAL_MS; else process.env.AMAZON_MIN_INTERVAL_MS = before; });
  delete process.env.AMAZON_MIN_INTERVAL_MS;
  assert.equal(amazonMinIntervalMs(), 60_000);
  process.env.AMAZON_MIN_INTERVAL_MS = '300';
  assert.equal(amazonMinIntervalMs(), 300);
  for (const raw of ['abc', '-5', '1.5']) {
    process.env.AMAZON_MIN_INTERVAL_MS = raw;
    assert.equal(amazonMinIntervalMs(), 60_000, raw);
  }
});

// amazon.ca is not on Chromium's HSTS preload list (www.amazon.de is), so plain http reaches the test server;
// everything outside localhost stays offline so fixture assets never hit the real network.
const TEST_RESOLVER_RULES = 'MAP amazon.ca 127.0.0.1, MAP * ~NOTFOUND, EXCLUDE localhost, EXCLUDE 127.0.0.1';

async function amazonServer(t: any, handler: (url: string | undefined) => { status: number; body: string }): Promise<{ port: number; requests: { at: number; url: string }[] }> {
  const requests: { at: number; url: string }[] = [];
  const server = createServer((_request, response) => {
    requests.push({ at: Date.now(), url: _request.url ?? '' });
    const { status, body } = handler(_request.url);
    response.writeHead(status, { 'content-type': 'text/html' });
    response.end(body);
  });
  await new Promise<void>(resolve => server.listen(0, '127.0.0.1', resolve));
  t.after(() => server.close());
  const before = process.env.CHROMIUM_HOST_RESOLVER_RULES;
  process.env.CHROMIUM_HOST_RESOLVER_RULES = TEST_RESOLVER_RULES;
  t.after(() => { if (before === undefined) delete process.env.CHROMIUM_HOST_RESOLVER_RULES; else process.env.CHROMIUM_HOST_RESOLVER_RULES = before; });
  return { port: (server.address() as { port: number }).port, requests };
}

test('capture with amazon host and status 503 fails blocked, not unreachable', async t => {
  if (!requireEnv(t, 'chromium')) return;
  const dir = testDir('amazon-503');
  const sorry = await readFile(path.join(FIXTURES, 'amazon-tut-uns-leid-503.html'), 'utf8');
  const plain = createServer((_request, response) => { response.writeHead(503, { 'content-type': 'text/html' }); response.end(sorry); });
  await new Promise<void>(resolve => plain.listen(0, '127.0.0.1', resolve));
  t.after(() => plain.close());
  const blocked = createServer((_request, response) => { response.writeHead(503, { 'content-type': 'text/html' }); response.end(sorry); });
  await new Promise<void>(resolve => blocked.listen(0, '127.0.0.1', resolve));
  t.after(() => blocked.close());
  const before = process.env.CHROMIUM_HOST_RESOLVER_RULES;
  process.env.CHROMIUM_HOST_RESOLVER_RULES = TEST_RESOLVER_RULES;
  t.after(() => { if (before === undefined) delete process.env.CHROMIUM_HOST_RESOLVER_RULES; else process.env.CHROMIUM_HOST_RESOLVER_RULES = before; });
  const screenshotter = new Screenshotter(dir, 1, 30_000);
  t.after(() => screenshotter.close());
  // Shut the browser down before deleting its profile directory.
  t.after(() => rm(dir, { recursive: true, force: true }));
  const plainPort = (plain.address() as { port: number }).port, blockedPort = (blocked.address() as { port: number }).port;
  await assert.rejects(screenshotter.capture(`http://127.0.0.1:${plainPort}`, path.join(dir, 'plain.png')), (error: any) => error.reason === 'website_unreachable');
  await assert.rejects(screenshotter.capture(`http://amazon.ca:${blockedPort}`, path.join(dir, 'blocked.png')),
    (error: any) => error.reason === 'website_blocked' && error.detail === 'amazon_http_503');
});

test('capture with amazon host and captcha page fails blocked', async t => {
  if (!requireEnv(t, 'chromium')) return;
  const dir = testDir('amazon-captcha');
  const captcha = await readFile(path.join(FIXTURES, 'amazon-captcha-200.html'), 'utf8');
  const { port } = await amazonServer(t, () => ({ status: 200, body: captcha }));
  const screenshotter = new Screenshotter(dir, 1, 30_000);
  t.after(() => screenshotter.close());
  // Shut the browser down before deleting its profile directory.
  t.after(() => rm(dir, { recursive: true, force: true }));
  await assert.rejects(screenshotter.capture(`http://amazon.ca:${port}`, path.join(dir, 'captcha.png')),
    (error: any) => error.reason === 'website_blocked' && error.detail === 'amazon_captcha');
});

test('two amazon captures stay an interval apart, measured at the server', async t => {
  if (!requireEnv(t, 'chromium')) return;
  const before = process.env.AMAZON_MIN_INTERVAL_MS;
  process.env.AMAZON_MIN_INTERVAL_MS = '300';
  t.after(() => { if (before === undefined) delete process.env.AMAZON_MIN_INTERVAL_MS; else process.env.AMAZON_MIN_INTERVAL_MS = before; });
  const dir = testDir('amazon-throttle');
  const sorry = await readFile(path.join(FIXTURES, 'amazon-tut-uns-leid-503.html'), 'utf8');
  const { port, requests } = await amazonServer(t, () => ({ status: 503, body: sorry }));
  const screenshotter = new Screenshotter(dir, 1, 30_000);
  t.after(() => screenshotter.close());
  // Shut the browser down before deleting its profile directory.
  t.after(() => rm(dir, { recursive: true, force: true }));
  // A cold browser reaches the server ~150-250 ms after its slot; warm it up so the gap measures slots, not startup.
  await assert.rejects(screenshotter.capture(`http://127.0.0.1:${port}/warmup`, path.join(dir, 'warmup.png')), (error: any) => error.reason === 'website_unreachable');
  await assert.rejects(screenshotter.capture(`http://amazon.ca:${port}/a`, path.join(dir, 'a.png')), (error: any) => error.reason === 'website_blocked');
  await assert.rejects(screenshotter.capture(`http://amazon.ca:${port}/b`, path.join(dir, 'b.png')), (error: any) => error.reason === 'website_blocked');
  const first = requests.find(entry => entry.url === '/a')!.at, second = requests.find(entry => entry.url === '/b')!.at;
  // Slots are exactly 300 ms apart; arrivals add navigation jitter, larger when the machine renders videos.
  assert.ok(second - first >= 250, `gap ${second - first}ms is below the 300ms interval`);
});

test('non-amazon capture ignores a fresh amazon stamp', async t => {
  if (!requireEnv(t, 'ffmpeg', 'ffprobe', 'chromium')) return;
  const before = process.env.AMAZON_MIN_INTERVAL_MS;
  process.env.AMAZON_MIN_INTERVAL_MS = '60000';
  t.after(() => { if (before === undefined) delete process.env.AMAZON_MIN_INTERVAL_MS; else process.env.AMAZON_MIN_INTERVAL_MS = before; });
  const dir = testDir('amazon-nonthrottled');
  await mkdir(path.join(dir, 'locks'), { recursive: true });
  await writeFile(path.join(dir, 'locks', 'amazon-last-navigation'), String(Date.now()));
  const server = createServer((_request, response) => {
    response.setHeader('content-type', 'text/html');
    response.end('<!doctype html><style>body{margin:0;height:1200px;background:#fff}.tile{position:absolute;width:400px;height:300px;background:#333}#b{left:800px;background:#888}#c{left:1400px;top:400px;background:#000}</style><div class="tile"></div><div class="tile" id="b"></div><div class="tile" id="c"></div><p>Hello world, this is a test page with some text content.</p>');
  });
  await new Promise<void>(resolve => server.listen(0, '127.0.0.1', resolve));
  t.after(() => server.close());
  const screenshotter = new Screenshotter(dir, 1, 120_000);
  t.after(() => screenshotter.close());
  // Shut the browser down before deleting its profile directory.
  t.after(() => rm(dir, { recursive: true, force: true }));
  const started = Date.now();
  await screenshotter.capture(`http://127.0.0.1:${(server.address() as { port: number }).port}`, path.join(dir, 'page.png'));
  assert.ok(Date.now() - started < 60_000, 'a non-amazon capture must not wait for the amazon interval');
});

test('a non-amazon capture does not wait for a throttled amazon slot', async t => {
  if (!requireEnv(t, 'chromium')) return;
  const before = process.env.AMAZON_MIN_INTERVAL_MS;
  process.env.AMAZON_MIN_INTERVAL_MS = '10000';
  t.after(() => { if (before === undefined) delete process.env.AMAZON_MIN_INTERVAL_MS; else process.env.AMAZON_MIN_INTERVAL_MS = before; });
  const dir = testDir('amazon-parallel');
  const sorry = await readFile(path.join(FIXTURES, 'amazon-tut-uns-leid-503.html'), 'utf8');
  const { port } = await amazonServer(t, () => ({ status: 503, body: sorry }));
  const screenshotter = new Screenshotter(dir, 1, 30_000);
  t.after(() => screenshotter.close());
  // Shut the browser down before deleting its profile directory.
  t.after(() => rm(dir, { recursive: true, force: true }));
  // Warm up the browser so the non-amazon capture finishes well within the amazon wait.
  await assert.rejects(screenshotter.capture(`http://127.0.0.1:${port}/warmup`, path.join(dir, 'warmup.png')), (error: any) => error.reason === 'website_unreachable');
  await mkdir(path.join(dir, 'locks'), { recursive: true });
  await writeFile(path.join(dir, 'locks', 'amazon-last-navigation'), String(Date.now()));
  const finished: string[] = [];
  const amazonStart = Date.now();
  const amazon = screenshotter.capture(`http://amazon.ca:${port}/a`, path.join(dir, 'a.png')).then(() => finished.push('amazon'), () => finished.push('amazon'));
  await assert.rejects(screenshotter.capture(`http://127.0.0.1:${port}/plain`, path.join(dir, 'plain.png')), (error: any) => error.reason === 'website_unreachable');
  assert.deepEqual(finished, [], 'the throttled amazon capture finished before the non-amazon capture');
  await amazon;
  assert.ok(Date.now() - amazonStart >= 9000, 'the amazon capture was not throttled, the test proves nothing');
});

const START = '2026-11-28T10:00:00.000Z';
function campaign(id: string): Campaign {
  return { id, name: `Campaign ${id}`, baseVideo: 'base.mp4',
    output: { width: 1920, height: 1080, fps: 30 }, bubble: { corner: 'bottom-right', diameterPct: 30, marginPct: 4 },
    pages: [{ type: 'website', variable: 'website_0', start: 0, end: 1 }], leadSchemaMapping: { website: 'capture_url' },
    landing: { title: 'Video', text: '', ctaLabel: 'Termin', ctaUrl: 'https://example.invalid/book', brandColor: '#123456', imprintUrl: '', privacyUrl: '' } };
}
function setup(t: any) {
  const directory = join(DEFAULT_DATA_DIR, 'phase3', 'tests'); mkdirSync(directory, { recursive: true });
  const dataDir = mkdtempSync(join(directory, 'blocked-')); let now = Date.parse(START);
  const store = new Store({ dataDir, publicBaseUrl: 'http://localhost:4321', now: () => now });
  store.campaignPut(campaign('blocked'), 1);
  t.after(() => { store.close(); rmSync(dataDir, { recursive: true, force: true }); });
  return { store, at: () => now, advance(ms: number) { now += ms; } };
}

test('website_blocked backs off like unreachable but never reports unrenderable', t => {
  const state = setup(t);
  const video = state.store.upsertVideo('blocked', { variables: { capture_url: 'https://www.amazon.de/dp/B0B123/', originalUid: 'blocked-1' } });
  let job = state.store.claim(1)[0];
  assert.equal(state.store.fail(job.id, 'website_blocked', job.leaseToken).status, 'queued');
  assert.equal(state.store.video(video.id).retryAt, new Date(state.at() + 15 * 60_000).toISOString());
  assert.deepEqual(state.store.claim(1), []);
  state.advance(15 * 60_000);
  job = state.store.claim(1)[0];
  assert.equal(state.store.fail(job.id, 'website_blocked', job.leaseToken).status, 'queued');
  assert.equal(state.store.video(video.id).retryAt, new Date(state.at() + 2 * 3_600_000).toISOString());
  state.advance(2 * 3_600_000);
  job = state.store.claim(1)[0];
  assert.equal(state.store.fail(job.id, 'website_blocked', job.leaseToken).status, 'failed');
  assert.equal(state.store.video(video.id).failureReason, 'render_failed');
  assert.equal((state.store.db.prepare("SELECT count(*) n FROM events WHERE video_id=? AND trigger='VIDEO_UNRENDERABLE'").get(video.id) as any).n, 0);
});

test('website_unreachable keeps its reason and event (counter-check)', t => {
  const state = setup(t);
  const video = state.store.upsertVideo('blocked', { variables: { capture_url: 'https://example.invalid/', originalUid: 'plain-1' } });
  let job = state.store.claim(1)[0];
  state.store.fail(job.id, 'website_unreachable', job.leaseToken);
  assert.equal(state.store.video(video.id).failureReason, 'website_unreachable');
  state.advance(15 * 60_000);
  job = state.store.claim(1)[0];
  state.store.fail(job.id, 'website_unreachable', job.leaseToken);
  state.advance(2 * 3_600_000);
  job = state.store.claim(1)[0];
  assert.equal(state.store.fail(job.id, 'website_unreachable', job.leaseToken).status, 'failed');
  assert.equal((state.store.db.prepare("SELECT count(*) n FROM events WHERE video_id=? AND trigger='VIDEO_UNRENDERABLE'").get(video.id) as any).n, 1);
});

test('website_blocked defers in deferred campaigns', t => {
  const before = process.env.DEFERRED_RETRY_CAMPAIGNS;
  process.env.DEFERRED_RETRY_CAMPAIGNS = 'blocked';
  t.after(() => { if (before === undefined) delete process.env.DEFERRED_RETRY_CAMPAIGNS; else process.env.DEFERRED_RETRY_CAMPAIGNS = before; });
  const state = setup(t);
  const video = state.store.upsertVideo('blocked', { variables: { capture_url: 'https://www.amazon.de/dp/B0B123/', originalUid: 'blocked-2' } });
  for (let attempt = 1; attempt <= 3; attempt++) {
    const job = state.store.claim(1)[0];
    assert.equal(job.id, video.id);
    state.store.fail(job.id, 'website_blocked', job.leaseToken);
    state.advance(attempt === 1 ? 15 * 60_000 : 2 * 3_600_000);
  }
  assert.equal(state.store.video(video.id).status, 'deferred');
  assert.equal((state.store.db.prepare("SELECT count(*) n FROM events WHERE video_id=? AND trigger='VIDEO_UNRENDERABLE'").get(video.id) as any).n, 0);
});

test('in-process slots stay an interval apart', async t => {
  const dir = testDir('amazon-slots');
  try {
    const times: number[] = [];
    for (let i = 0; i < 3; i++) { await acquireAmazonSlot(dir, 300); times.push(Date.now()); }
    // Slots are exactly 300 ms apart; returns add timer jitter, larger when the machine renders videos.
    assert.ok(times[1] - times[0] >= 250 && times[2] - times[1] >= 250, `slots ${times} are too close`);
  } finally { await rm(dir, { recursive: true, force: true }); }
});

test('two processes share amazon slots without collision', async t => {
  const dir = testDir('amazon-slots-mp');
  try {
    const run = () => new Promise<number[]>((resolve, reject) => {
      execFile(process.execPath, ['--import', 'tsx', CHILD, dir, '300', '3'], { cwd: REPO, timeout: 60_000 }, (error, stdout) => error ? reject(error) : resolve(JSON.parse(stdout)));
    });
    const [first, second] = await Promise.all([run(), run()]);
    const times = [...first, ...second].sort((a, b) => a - b);
    assert.equal(times.length, 6);
    // Slots are exactly 300 ms apart; returns add timer jitter, larger when the machine renders videos.
    for (let i = 1; i < times.length; i++) assert.ok(times[i] - times[i - 1] >= 250, `slots ${times} collide`);
  } finally { await rm(dir, { recursive: true, force: true }); }
});

test('a stale lock does not block amazon slots', async t => {
  const dir = testDir('amazon-stale');
  try {
    const lock = path.join(dir, 'locks', 'amazon-navigation.lock');
    await mkdir(lock, { recursive: true });
    await utimes(lock, new Date(Date.now() - 60_000), new Date(Date.now() - 60_000));
    const started = Date.now();
    await acquireAmazonSlot(dir, 0);
    assert.ok(Date.now() - started < 10_000, 'stale lock blocked the slot');
  } finally { await rm(dir, { recursive: true, force: true }); }
});
