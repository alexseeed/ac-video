import { test } from 'node:test';
import assert from 'node:assert/strict';
import { createServer } from 'node:http';
import { readFile, rm } from 'node:fs/promises';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { Screenshotter, mediaCommand } from '../src/render.js';
import { allowPrivateWebsites, requireEnv, testDir } from './helpers.js';
allowPrivateWebsites();

const captureDir = path.join(path.dirname(fileURLToPath(import.meta.url)), 'fixtures', 'capture');

async function grayPixels(file: string, points: [number, number][], output: string): Promise<number[]> {
  const graph = points.length === 1 ? `[0:v]format=gray,crop=1:1:${points[0][0]}:${points[0][1]}[pixels]` : [`[0:v]format=gray,split=${points.length}${points.map((_point, index) => `[p${index}]`).join('')}`,
    ...points.map(([px, py], index) => `[p${index}]crop=1:1:${px}:${py}[s${index}]`),
    `${points.map((_point, index) => `[s${index}]`).join('')}hstack=inputs=${points.length}[pixels]`].join(';');
  await mediaCommand(['-hide_banner', '-nostdin', '-y', '-loglevel', 'error', '-i', file, '-filter_complex', graph, '-map', '[pixels]', '-frames:v', '1', '-update', '1', output]);
  const bytes = await readFile(output), pixels = bytes.subarray(bytes.indexOf(Buffer.from('\n255\n')) + 5);
  assert.equal(pixels.length, points.length);
  return [...pixels];
}

async function withServer(run: (base: string, pings: Map<string, number>) => Promise<void>): Promise<void> {
  const pings = new Map<string, number>();
  const server = createServer(async (request, response) => {
    const url = request.url ?? '/';
    if (url.startsWith('/__ping?')) {
      pings.set(new URL(url, 'http://localhost').searchParams.get('name') ?? '?', Date.now());
      response.end('ok');
      return;
    }
    try {
      response.setHeader('content-type', 'text/html');
      response.end(await readFile(path.join(captureDir, path.basename(url.split('?')[0])), 'utf8'));
    } catch { response.statusCode = 404; response.end('missing'); }
  });
  await new Promise<void>(resolve => server.listen(0, '127.0.0.1', resolve));
  try {
    await run(`http://127.0.0.1:${(server.address() as { port: number }).port}`, pings);
  } finally {
    await new Promise<void>(resolve => server.close(() => resolve()));
  }
}

test('C2 timer: giftbox popup inserted after marking is hidden', async t => {
  if (!requireEnv(t, 'ffmpeg', 'chromium')) return;
  await withServer(async (base, pings) => {
    const dir = testDir('c2-timer');
    const screenshotter = new Screenshotter(dir, 1, 120_000);
    try {
      const started = Date.now();
      const capture = await screenshotter.capture(`${base}/late-popup-timer.html`, path.join(dir, 'page.png'));
      const elapsed = Date.now() - started;
      t.diagnostic(`late timer popup capture took ${elapsed} ms`);
      const pinged = pings.get('late-popup-timer.html');
      assert.ok(pinged && pinged < started + elapsed, 'popup was inserted before the capture finished');
      assert.equal(capture.headerHeight, 80);
      const pixels = await grayPixels(capture.path, [[950, 550], [100, 900], [750, 450]], path.join(dir, 'page.pgm'));
      assert.ok(pixels[0] < 10, `content tile stays visible (${pixels[0]})`);
      assert.ok(pixels[1] > 245, `veil zone shows page background (${pixels[1]})`);
      assert.ok(pixels[2] > 245, `gift card zone shows page background (${pixels[2]})`);
    } finally { await screenshotter.close(); await rm(dir, { recursive: true, force: true }); }
  });
});

test('C2 scroll: newsletter modal after scroll plus timer is hidden', async t => {
  if (!requireEnv(t, 'ffmpeg', 'chromium')) return;
  await withServer(async (base, pings) => {
    const dir = testDir('c2-scroll');
    const screenshotter = new Screenshotter(dir, 1, 120_000);
    try {
      const started = Date.now();
      const capture = await screenshotter.capture(`${base}/late-popup-scroll.html`, path.join(dir, 'page.png'));
      const elapsed = Date.now() - started;
      t.diagnostic(`late scroll modal capture took ${elapsed} ms`);
      const pinged = pings.get('late-popup-scroll.html');
      assert.ok(pinged && pinged < started + elapsed, 'modal was inserted before the capture finished');
      assert.equal(capture.headerHeight, 80);
      const pixels = await grayPixels(capture.path, [[950, 550], [100, 900], [750, 450]], path.join(dir, 'page.pgm'));
      assert.ok(pixels[0] < 10, `content tile stays visible (${pixels[0]})`);
      assert.ok(pixels[1] > 245, `veil zone shows page background (${pixels[1]})`);
      assert.ok(pixels[2] > 245, `modal zone shows page background (${pixels[2]})`);
    } finally { await screenshotter.close(); await rm(dir, { recursive: true, force: true }); }
  });
});

test('C2 negative: centered hero card with button stays visible', async t => {
  if (!requireEnv(t, 'ffmpeg', 'chromium')) return;
  await withServer(async (base, pings) => {
    const dir = testDir('c2-hero');
    const screenshotter = new Screenshotter(dir, 1, 120_000);
    try {
      const started = Date.now();
      const capture = await screenshotter.capture(`${base}/hero-cta.html`, path.join(dir, 'page.png'));
      const elapsed = Date.now() - started;
      t.diagnostic(`hero card capture took ${elapsed} ms`);
      assert.ok(pings.get('hero-cta.html'), 'page was rendered before the capture finished');
      assert.equal(capture.headerHeight, 80);
      const pixels = await grayPixels(capture.path, [[650, 330], [1050, 562], [100, 900]], path.join(dir, 'page.pgm'));
      assert.ok(pixels[0] < 10, `hero card stays visible (${pixels[0]})`);
      assert.ok(pixels[1] > 245, `hero button stays visible (${pixels[1]})`);
      assert.ok(pixels[2] > 245, `background stays clean (${pixels[2]})`);
    } finally { await screenshotter.close(); await rm(dir, { recursive: true, force: true }); }
  });
});

test('C2 negative: sticky top nav is preserved via the header capture', async t => {
  if (!requireEnv(t, 'ffmpeg', 'chromium')) return;
  await withServer(async (base, pings) => {
    const dir = testDir('c2-nav');
    const screenshotter = new Screenshotter(dir, 1, 120_000);
    try {
      const started = Date.now();
      const capture = await screenshotter.capture(`${base}/sticky-nav.html`, path.join(dir, 'page.png'));
      const elapsed = Date.now() - started;
      t.diagnostic(`sticky nav capture took ${elapsed} ms`);
      assert.ok(pings.get('sticky-nav.html'), 'page was rendered before the capture finished');
      assert.equal(capture.headerHeight, 48);
      assert.ok(capture.headerPath);
      const header = await grayPixels(capture.headerPath!, [[50, 20]], path.join(dir, 'header.pgm'));
      assert.ok(header[0] < 60, 'separate header capture contains the blue nav');
      const pixels = await grayPixels(capture.path, [[950, 550], [100, 900]], path.join(dir, 'page.pgm'));
      assert.ok(pixels[0] < 10, `content tile stays visible (${pixels[0]})`);
      assert.ok(pixels[1] > 245, `background stays clean (${pixels[1]})`);
    } finally { await screenshotter.close(); await rm(dir, { recursive: true, force: true }); }
  });
});
