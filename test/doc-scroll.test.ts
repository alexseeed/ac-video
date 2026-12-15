import { test } from 'node:test';
import assert from 'node:assert/strict';
import { createServer } from 'node:http';
import { readFile, rm } from 'node:fs/promises';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { Screenshotter, bubbleMaskFilter, isGoogleDocsHost, mediaCommand, probe, segmentArguments } from '../src/render.js';
import { allowPrivateWebsites, campaignFixture, requireEnv, testDir } from './helpers.js';
allowPrivateWebsites();

const docDir = path.join(path.dirname(fileURLToPath(import.meta.url)), 'fixtures', 'doc-scroll');

async function withServer(run: (base: string) => Promise<void>): Promise<void> {
  const server = createServer(async (request, response) => {
    try {
      const name = path.basename((request.url ?? '/').split('?')[0]);
      if (name === 'slow-tile.svg') {
        await new Promise(resolve => setTimeout(resolve, 6000));
        response.setHeader('content-type', 'image/svg+xml');
        response.setHeader('cache-control', 'no-store');
        response.end('<svg xmlns="http://www.w3.org/2000/svg" width="736" height="620"><rect width="736" height="620" fill="#e11d1d"/></svg>');
        return;
      }
      response.setHeader('content-type', 'text/html');
      response.end(await readFile(path.join(docDir, name), 'utf8'));
    } catch { response.statusCode = 404; response.end('missing'); }
  });
  await new Promise<void>(resolve => server.listen(0, '127.0.0.1', resolve));
  try {
    await run(`http://127.0.0.1:${(server.address() as { port: number }).port}`);
  } finally {
    await new Promise<void>(resolve => server.close(() => resolve()));
  }
}

// Doc fixtures keep their docs.google.com host via the existing resolver-rules hook;
// the port preserves the mapping to the local fixture server.
async function withDocsServer(run: (base: string) => Promise<void>): Promise<void> {
  await withServer(async base127 => {
    const prev = process.env.CHROMIUM_HOST_RESOLVER_RULES;
    process.env.CHROMIUM_HOST_RESOLVER_RULES = 'MAP docs.google.com 127.0.0.1';
    try {
      await run(`http://docs.google.com:${new URL(base127).port}`);
    } finally {
      if (prev === undefined) delete process.env.CHROMIUM_HOST_RESOLVER_RULES;
      else process.env.CHROMIUM_HOST_RESOLVER_RULES = prev;
    }
  });
}

async function meanFrameDiff(fileA: string, fileB: string, dir: string, name: string): Promise<number> {
  const rawA = path.join(dir, `${name}-a.bin`), rawB = path.join(dir, `${name}-b.bin`);
  try {
    for (const [file, raw] of [[fileA, rawA], [fileB, rawB]] as const) {
      await mediaCommand(['-hide_banner', '-nostdin', '-y', '-loglevel', 'error', '-i', file,
        '-vf', 'scale=160:90:flags=area,format=gray', '-f', 'rawvideo', raw]);
    }
    const a = await readFile(rawA), b = await readFile(rawB);
    assert.equal(a.length, b.length);
    let sum = 0;
    for (let i = 0; i < a.length; i++) sum += Math.abs(a[i] - b[i]);
    return sum / a.length;
  } finally {
    await rm(rawA, { force: true }); await rm(rawB, { force: true });
  }
}

async function centerRGB(file: string, dir: string, name: string, x: number, y: number): Promise<[number, number, number]> {
  const out = path.join(dir, `${name}.ppm`);
  await mediaCommand(['-hide_banner', '-nostdin', '-y', '-loglevel', 'error', '-i', file,
    '-vf', `format=rgb24,crop=1:1:${x}:${y}`, '-frames:v', '1', '-update', '1', out]);
  const bytes = await readFile(out), pixels = bytes.subarray(bytes.indexOf(Buffer.from('\n255\n')) + 5);
  assert.equal(pixels.length, 3);
  await rm(out, { force: true });
  return [pixels[0], pixels[1], pixels[2]];
}

async function captureAndScene(
  t: { diagnostic(msg: string): void },
  base: string, file: string, dir: string, tag: string,
): Promise<{ captureHeight: number; diffs: number[]; rgb2: [number, number, number]; rgb26: [number, number, number] }> {
  const screenshotter = new Screenshotter(dir, 1, 120_000);
  try {
    const capture = await screenshotter.capture(`${base}/${file}`, path.join(dir, `${tag}.png`));
    const captureHeight = (await probe(capture.path)).streams[0].height as number;
    t.diagnostic(`${tag} capture height ${captureHeight}`);
    const campaign = campaignFixture({
      output: { width: 480, height: 270, fps: 10 },
      pages: [{ type: 'website', start: 0, end: 30, variable: 'website_0', scroll: [[4, 8, 260], [20, 24, 260]] }],
    });
    const diameter = Math.max(2, 2 * Math.round(campaign.output.width * campaign.bubble.diameterPct / 200));
    await mediaCommand(['-hide_banner', '-nostdin', '-y', '-loglevel', 'error', '-f', 'lavfi',
      '-i', bubbleMaskFilter(diameter), '-frames:v', '1', '-update', '1', path.join(dir, `${tag}-mask.png`)]);
    await mediaCommand(['-hide_banner', '-nostdin', '-y', '-loglevel', 'error', '-f', 'lavfi',
      '-i', 'color=blue:size=320x240:rate=10', '-t', '30', '-c:v', 'mpeg4', path.join(dir, `${tag}-base.mp4`)]);
    const segment = path.join(dir, `${tag}-segment.mp4`);
    await mediaCommand(segmentArguments(campaign, 0, capture.path, path.join(dir, `${tag}-base.mp4`),
      path.join(dir, `${tag}-mask.png`), segment, capture));
    const frames: string[] = [];
    for (const at of [2, 10, 26]) {
      const frame = path.join(dir, `${tag}-frame-${at}.png`);
      await mediaCommand(['-hide_banner', '-nostdin', '-y', '-loglevel', 'error', '-i', segment,
        '-ss', String(at), '-frames:v', '1', '-update', '1', frame]);
      frames.push(frame);
    }
    const diffs = [
      await meanFrameDiff(frames[0], frames[1], dir, `${tag}-d01`),
      await meanFrameDiff(frames[0], frames[2], dir, `${tag}-d02`),
      await meanFrameDiff(frames[1], frames[2], dir, `${tag}-d12`),
    ];
    t.diagnostic(`${tag} diffs ${diffs.map(d => d.toFixed(2)).join('/')}`);
    const rgb2 = await centerRGB(frames[0], dir, `${tag}-c2`, 240, 135);
    const rgb26 = await centerRGB(frames[2], dir, `${tag}-c26`, 240, 135);
    t.diagnostic(`${tag} center t=2 rgb ${rgb2} t=26 rgb ${rgb26}`);
    return { captureHeight, diffs, rgb2, rgb26 };
  } finally {
    await screenshotter.close();
  }
}

test('doc-scroll A static: inner scroller captures tall and scene scrolls', async t => {
  if (!requireEnv(t, 'ffmpeg', 'ffprobe', 'chromium', 'h264_videotoolbox')) return;
  await withDocsServer(async base => {
    const dir = testDir('doc-scroll-a');
    try {
      const { captureHeight, diffs, rgb2, rgb26 } = await captureAndScene(t, base, 'a-static.html', dir, 'a');
      assert.ok(captureHeight > 3000, `capture holds 4 pages, got height ${captureHeight}`);
      for (const [i, diff] of diffs.entries()) assert.ok(diff > 8, `frames differ pairwise, diff[${i}]=${diff}`);
      assert.ok(rgb2[0] > 120 && rgb2[0] > rgb2[2] + 30, `t=2 shows page 1 red, got ${rgb2}`);
      assert.ok(rgb26[2] > 120 && rgb26[2] > rgb26[0] + 30, `t=26 shows page 3 blue, got ${rgb26}`);
    } finally {
      await rm(dir, { recursive: true, force: true });
    }
  });
});

test('doc-scroll B virtualized: scrolled-into-view content captures and scrolls', async t => {
  if (!requireEnv(t, 'ffmpeg', 'ffprobe', 'chromium', 'h264_videotoolbox')) return;
  await withDocsServer(async base => {
    const dir = testDir('doc-scroll-b');
    try {
      const { captureHeight, diffs, rgb2, rgb26 } = await captureAndScene(t, base, 'b-virtualized.html', dir, 'b');
      assert.ok(captureHeight > 3000, `capture holds 4 pages, got height ${captureHeight}`);
      for (const [i, diff] of diffs.entries()) assert.ok(diff > 8, `frames differ pairwise, diff[${i}]=${diff}`);
      assert.ok(rgb2[0] > 120 && rgb2[0] > rgb2[2] + 30, `t=2 shows page 1 red, got ${rgb2}`);
      assert.ok(rgb26[2] > 120 && rgb26[2] > rgb26[0] + 30, `t=26 shows page 3 blue, got ${rgb26}`);
    } finally {
      await rm(dir, { recursive: true, force: true });
    }
  });
});

test('doc-scroll C single: captures without error like before', async t => {
  if (!requireEnv(t, 'ffmpeg', 'ffprobe', 'chromium')) return;
  await withServer(async base => {
    const dir = testDir('doc-scroll-c');
    const screenshotter = new Screenshotter(dir, 1, 120_000);
    try {
      const capture = await screenshotter.capture(`${base}/c-single.html`, path.join(dir, 'c.png'));
      const height = (await probe(capture.path)).streams[0].height as number;
      t.diagnostic(`c capture height ${height}`);
      assert.equal(height, 1080);
      assert.ok(capture.recordedAt);
    } finally {
      await screenshotter.close();
      await rm(dir, { recursive: true, force: true });
    }
  });
});

test('doc-scroll host gate: only docs.google.com unfolds an inner scroller', () => {
  assert.ok(isGoogleDocsHost('docs.google.com'));
  assert.ok(isGoogleDocsHost('DOCS.GOOGLE.COM.'));
  assert.ok(isGoogleDocsHost('docs.google.com:8080'));
  assert.ok(!isGoogleDocsHost('docs.googleusercontent.com'));
  assert.ok(!isGoogleDocsHost('evil-docs.google.com.evil.com'));
  assert.ok(!isGoogleDocsHost('google.com'));
  assert.ok(!isGoogleDocsHost('127.0.0.1'));
  assert.ok(!isGoogleDocsHost(''));
});

test('doc-scroll E slow image: delayed tile in the Docs scroller is captured painted', async t => {
  if (!requireEnv(t, 'ffmpeg', 'ffprobe', 'chromium')) return;
  await withDocsServer(async base => {
    const dir = testDir('doc-scroll-e');
    const screenshotter = new Screenshotter(dir, 1, 120_000);
    try {
      const capture = await screenshotter.capture(`${base}/e-slow-image.html`, path.join(dir, 'e.png'));
      const height = (await probe(capture.path)).streams[0].height as number;
      t.diagnostic(`e capture height ${height}`);
      assert.ok(height > 3000, `capture holds 4 pages, got height ${height}`);
      const rgb = await centerRGB(capture.path, dir, 'e-tile', 960, 2554);
      t.diagnostic(`e tile rgb ${rgb}`);
      assert.ok(rgb[0] > 120 && rgb[0] > rgb[2] + 30, `slow tile shows red, got ${rgb}`);
    } finally {
      await screenshotter.close();
      await rm(dir, { recursive: true, force: true });
    }
  });
});

test('doc-scroll D website: own inner scroller on other hosts stays a still frame', async t => {
  if (!requireEnv(t, 'ffmpeg', 'ffprobe', 'chromium')) return;
  await withServer(async base => {
    const dir = testDir('doc-scroll-d');
    const screenshotter = new Screenshotter(dir, 1, 120_000);
    try {
      const capture = await screenshotter.capture(`${base}/d-website.html`, path.join(dir, 'd.png'));
      const height = (await probe(capture.path)).streams[0].height as number;
      t.diagnostic(`d capture height ${height}`);
      assert.equal(height, 1080);
      assert.ok(capture.recordedAt);
    } finally {
      await screenshotter.close();
      await rm(dir, { recursive: true, force: true });
    }
  });
});
