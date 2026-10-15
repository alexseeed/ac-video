import { test } from 'node:test';
import assert from 'node:assert/strict';
import { createServer } from 'node:http';
import { readFile, rm } from 'node:fs/promises';
import path from 'node:path';
import { Screenshotter, bubbleMaskFilter, mediaCommand, probe, scrollExpression, segmentArguments } from '../src/render.js';
import { campaignFixture, testDir } from './helpers.js';

test('lazy images are activated by scrolling, and fixed headers have a reusable separate capture', async () => {
  const dir = testDir('lazy-screenshot');
  let imageFinishedAt = 0;
  const server = createServer((request, response) => {
    if (request.url === '/lazy.svg') {
      setTimeout(() => { response.setHeader('content-type', 'image/svg+xml'); response.end('<svg xmlns="http://www.w3.org/2000/svg" width="100" height="100"><rect width="100" height="100" fill="red"/></svg>'); imageFinishedAt = Date.now(); }, 60);
      return;
    }
    response.setHeader('content-type', 'text/html');
    response.end('<!doctype html><style>html{scroll-behavior:smooth}body{margin:0;height:4000px}header{position:fixed;top:0;width:100%;height:80px;background:blue}img{position:absolute;top:2300px}</style><header>Fixed</header><img id="lazy" width="100" height="100"><script>new IntersectionObserver(([entry],observer)=>{if(entry.isIntersecting){entry.target.src="/lazy.svg";observer.disconnect()}}).observe(document.querySelector("#lazy"))</script>');
  });
  await new Promise<void>(resolve => server.listen(0, '127.0.0.1', resolve));
  const screenshotter = new Screenshotter(dir, 1);
  try {
    const capture = await screenshotter.capture(`http://127.0.0.1:${(server.address() as {port:number}).port}`, path.join(dir, 'page.png'));
    assert.ok(imageFinishedAt > 0 && imageFinishedAt <= Date.now(), 'IntersectionObserver image finished before screenshot');
    assert.equal(capture.headerHeight, 80); assert.ok(capture.headerPath);
    assert.equal((await probe(capture.path)).streams[0].height, 4000);
    assert.equal((await probe(capture.headerPath!)).streams[0].height, 80);
    assert.deepEqual(JSON.parse(await readFile(capture.path + '.capture.json', 'utf8')), { headerHeight: 80 });
    const samples = path.join(dir, 'pixels.pgm');
    await mediaCommand(['-hide_banner', '-nostdin', '-y', '-loglevel', 'error', '-i', capture.path, '-i', capture.headerPath!, '-filter_complex',
      '[0:v]format=gray,split[top][lazy];[top]crop=1:1:50:50[a];[lazy]crop=1:1:50:2350[b];[1:v]format=gray,crop=1:1:50:20[c];[a][b][c]hstack=inputs=3[pixels]',
      '-map', '[pixels]', '-frames:v', '1', '-update', '1', samples]);
    const bytes = await readFile(samples), pixels = bytes.subarray(bytes.indexOf(Buffer.from('\n255\n')) + 5);
    assert.equal(pixels.length, 3);
    assert.ok(pixels[0] > 220, 'full-page background has no blue fixed header');
    assert.ok(pixels[1] >= 60 && pixels[1] < 110, 'lazy red image is painted in the saved full-page capture');
    assert.ok(pixels[2] < 60, 'separate header capture contains the blue header');
  } finally { await screenshotter.close(); await new Promise<void>(resolve => server.close(() => resolve())); await rm(dir, { recursive: true, force: true }); }
});

test('explicit scroll preserves pauses and signed eased moves; omitted scroll retains phase1 behavior', () => {
  const campaign = campaignFixture(), page = campaign.pages[0];
  assert.equal(scrollExpression(page, 4), '(ih-oh)*min(t/4,1)');
  page.scroll = []; assert.equal(scrollExpression(page, 4), 'max(0,min(ih-oh,0))');
  page.scroll = [[0, 1, 800], [2, 3, -200]];
  const expression = scrollExpression(page, 4);
  // Evaluate the same ffmpeg expression at movement starts, midpoint, pauses and page end.
  const evaluate = new Function('t', 'ih', 'oh', `const min=Math.min,max=Math.max;return ${expression};`) as (t:number, ih:number, oh:number)=>number;
  assert.deepEqual([0, .5, 1, 1.5, 2, 2.5, 3, 4].map(t => evaluate(t, 4000, 1080)), [0,400,800,800,800,700,600,600]);
  const args = segmentArguments(campaign, 0, 'bg.png', 'base.webm', 'mask.png', 'out.mp4', {path:'bg.png',headerPath:'header.png',headerHeight:80});
  assert.ok(args.includes('header.png')); assert.match(args[args.indexOf('-filter_complex') + 1], /\[background\]\[header\]overlay=0:0/);
});

test('bubble alpha has intermediate coverage within a two-pixel circumference', async () => {
  const dir = testDir('soft-mask'), mask = path.join(dir, 'mask.pgm');
  try {
    await mediaCommand(['-hide_banner','-nostdin','-y','-loglevel','error','-f','lavfi','-i',bubbleMaskFilter(100),'-frames:v','1','-update','1',mask]);
    const bytes = await readFile(mask), header = bytes.indexOf(Buffer.from('\n255\n')) + 5;
    const pixels = bytes.subarray(header);
    assert.equal(pixels.length, 10000); assert.equal(pixels[50 * 100 + 50], 255); assert.equal(pixels[0], 0);
    assert.ok(pixels.some(value => value > 0 && value < 255));
  } finally { await rm(dir, { recursive: true, force: true }); }
});
