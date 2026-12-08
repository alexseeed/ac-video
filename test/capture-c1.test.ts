import { test } from 'node:test';
import assert from 'node:assert/strict';
import { createServer, type ServerResponse } from 'node:http';
import { readFile, rm } from 'node:fs/promises';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { RenderError, Screenshotter, mainColorShare, mediaCommand } from '../src/render.js';
import { allowPrivateWebsites, requireEnv, testDir } from './helpers.js';
allowPrivateWebsites();

const captureDir = path.join(path.dirname(fileURLToPath(import.meta.url)), 'fixtures', 'capture');
const BLACK_PNG = Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAACXBIWXMAAAABAAAAAQBPJcTWAAAADElEQVR4nGNkYGAAAAAIAAI76MGHAAAAAElFTkSuQmCC', 'base64');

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
  const hanging: ServerResponse[] = [];
  const server = createServer(async (request, response) => {
    const url = request.url ?? '/';
    if (url.startsWith('/__ping?')) {
      pings.set(new URL(url, 'http://localhost').searchParams.get('name') ?? '?', Date.now());
      response.end('ok');
      return;
    }
    if (url === '/hang') {
      response.writeHead(200, { 'content-type': 'image/png' });
      hanging.push(response);
      return;
    }
    const slowPng = /^\/png-slow-(\d+)$/.exec(url);
    if (slowPng) {
      setTimeout(() => { response.setHeader('content-type', 'image/png'); response.end(BLACK_PNG); }, Number(slowPng[1]));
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
    for (const response of hanging) response.destroy();
    await new Promise<void>(resolve => server.close(() => resolve()));
  }
}

test('C1 settle: late hero image requested after load is captured', async t => {
  if (!requireEnv(t, 'ffmpeg', 'chromium')) return;
  await withServer(async (base, pings) => {
    const dir = testDir('c1-hero');
    const screenshotter = new Screenshotter(dir, 1, 120_000);
    try {
      const started = Date.now();
      const capture = await screenshotter.capture(`${base}/late-hero.html`, path.join(dir, 'page.png'));
      const elapsed = Date.now() - started;
      t.diagnostic(`late hero capture took ${elapsed} ms`);
      const pinged = pings.get('late-hero.html');
      assert.ok(pinged && pinged < started + elapsed, 'hero image arrived before the capture finished');
      assert.equal(capture.headerHeight, 80);
      const pixels = await grayPixels(capture.path, [[950, 550], [100, 900]], path.join(dir, 'page.pgm'));
      assert.ok(pixels[0] < 10, `late hero paints (${pixels[0]})`);
      assert.ok(pixels[1] > 245, `background stays clean (${pixels[1]})`);
    } finally { await screenshotter.close(); await rm(dir, { recursive: true, force: true }); }
  });
});

test('C1 settle: timer-removed loader veil is waited out before the shot', async t => {
  if (!requireEnv(t, 'ffmpeg', 'chromium')) return;
  await withServer(async (base, pings) => {
    const dir = testDir('c1-spinner');
    const screenshotter = new Screenshotter(dir, 1, 120_000);
    try {
      const started = Date.now();
      const capture = await screenshotter.capture(`${base}/spinner.html`, path.join(dir, 'page.png'));
      const elapsed = Date.now() - started;
      t.diagnostic(`spinner capture took ${elapsed} ms`);
      const pinged = pings.get('spinner.html');
      assert.ok(pinged && pinged < started + elapsed, 'loader veil was removed before the capture finished');
      assert.equal(capture.headerHeight, 80);
      const pixels = await grayPixels(capture.path, [[950, 550], [100, 900]], path.join(dir, 'page.pgm'));
      assert.ok(pixels[0] < 10, `hero shows through the removed veil (${pixels[0]})`);
      assert.ok(pixels[1] > 245, `background stays clean (${pixels[1]})`);
    } finally { await screenshotter.close(); await rm(dir, { recursive: true, force: true }); }
  });
});

test('C1 retry: single-color first screen gets a second attempt and keeps the painted shot', async t => {
  if (!requireEnv(t, 'ffmpeg', 'chromium')) return;
  await withServer(async (base, pings) => {
    const dir = testDir('c1-single-retry');
    const screenshotter = new Screenshotter(dir, 1, 120_000);
    try {
      const started = Date.now();
      const capture = await screenshotter.capture(`${base}/single-retry.html`, path.join(dir, 'page.png'));
      const elapsed = Date.now() - started;
      t.diagnostic(`single-color retry capture took ${elapsed} ms`);
      const pinged = pings.get('single-retry.html');
      assert.ok(pinged && pinged < started + elapsed, 'hero painted before the capture finished');
      assert.ok(capture.recordedAt);
      const pixels = await grayPixels(capture.path, [[960, 350], [960, 900]], path.join(dir, 'page.pgm'));
      assert.ok(pixels[0] < 10, `retried shot shows the painted hero (${pixels[0]})`);
      assert.ok(pixels[1] > 245, `background stays clean (${pixels[1]})`);
    } finally { await screenshotter.close(); await rm(dir, { recursive: true, force: true }); }
  });
});

test('C1 retry: a worse second shot does not replace the first', async t => {
  if (!requireEnv(t, 'ffmpeg', 'chromium')) return;
  await withServer(async (base, pings) => {
    const dir = testDir('c1-retry-better');
    const screenshotter = new Screenshotter(dir, 1, 120_000);
    try {
      const started = Date.now();
      await assert.rejects(screenshotter.capture(`${base}/retry-keeps-better.html`, path.join(dir, 'page.png')), (error: unknown) => {
        assert.ok(error instanceof RenderError);
        assert.equal(error.reason, 'website_blank');
        assert.equal(error.detail, 'near_empty');
        return true;
      });
      assert.ok(pings.get('retry-keeps-better.html'), 'mark was removed between the first and second shot');
      assert.ok(Date.now() - started >= 2500, 'the failing capture waited out the grace period before the recheck');
    } finally { await screenshotter.close(); await rm(dir, { recursive: true, force: true }); }
  });
});

test('C1 budget: a hanging hero image costs at most 4 s of settle waits', async t => {
  if (!requireEnv(t, 'ffmpeg', 'chromium')) return;
  await withServer(async base => {
    const dir = testDir('c1-budget');
    const screenshotter = new Screenshotter(dir, 1, 120_000);
    try {
      await screenshotter.capture(`${base}/sparse.html`, path.join(dir, 'warmup.png'));
      const started = Date.now();
      const capture = await screenshotter.capture(`${base}/hanging-hero.html`, path.join(dir, 'page.png'));
      const elapsed = Date.now() - started;
      t.diagnostic(`hanging hero capture took ${elapsed} ms`);
      assert.ok(capture.recordedAt);
      assert.ok(elapsed < 8500, `settle waits stay within budget (${elapsed} ms)`);
      const pixels = await grayPixels(capture.path, [[960, 350]], path.join(dir, 'page.pgm'));
      assert.ok(pixels[0] < 10, `painted hero is captured despite the hanging image (${pixels[0]})`);
    } finally { await screenshotter.close(); await rm(dir, { recursive: true, force: true }); }
  });
});

test('C1 negative: a sparse layout captures fast without a blank failure', async t => {
  if (!requireEnv(t, 'ffmpeg', 'chromium')) return;
  await withServer(async (base, pings) => {
    const dir = testDir('c1-sparse');
    const screenshotter = new Screenshotter(dir, 1, 120_000);
    try {
      const started = Date.now();
      const capture = await screenshotter.capture(`${base}/sparse.html`, path.join(dir, 'page.png'));
      const elapsed = Date.now() - started;
      t.diagnostic(`sparse capture took ${elapsed} ms`);
      assert.ok(pings.get('sparse.html'), 'page was rendered before the capture finished');
      assert.ok(capture.recordedAt);
      assert.ok(elapsed < 8000, `sparse layout is not delayed (${elapsed} ms)`);
      assert.ok((await mainColorShare(capture.path))! < 0.97, 'sparse layout stays below the near-empty share');
      const pixels = await grayPixels(capture.path, [[170, 480], [1500, 900]], path.join(dir, 'page.pgm'));
      assert.ok(pixels[0] < 10, `logo block paints (${pixels[0]})`);
      assert.ok(pixels[1] > 245, `whitespace stays clean (${pixels[1]})`);
    } finally { await screenshotter.close(); await rm(dir, { recursive: true, force: true }); }
  });
});
