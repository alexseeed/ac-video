import { test } from 'node:test';
import assert from 'node:assert/strict';
import { createServer } from 'node:http';
import { readFile, rm, writeFile } from 'node:fs/promises';
import path from 'node:path';
import { deriveSchema, validateCampaign } from '../src/model.js';
import { LocalRenderer, RenderError, Screenshotter, campaignCacheKey, isGoogleHost, mediaCommand, segmentArguments } from '../src/render.js';
import { allowPrivateWebsites, campaignFixture, requireEnv, testDir } from './helpers.js';
allowPrivateWebsites();

test('video sections accept a relative src and reject escapes, absolute paths and scroll', () => {
  const ok = campaignFixture({ pages: [
    { type: 'image', start: 0, end: 4, src: 'page1.png' },
    { type: 'video', start: 4, end: 8, src: 'clip.mp4' },
    { type: 'website', start: 8, end: 12, variable: 'website_4' },
  ] });
  validateCampaign(ok, 12);
  assert.deepEqual(Object.keys(deriveSchema(ok)), ['website_4']);
  for (const mutate of [
    (v: any) => v.pages[1].src = '../x.mp4',
    (v: any) => v.pages[1].src = '/abs/x.mp4',
    (v: any) => v.pages[1].scroll = [],
    (v: any) => v.pages[1].scroll = [[0, 1, 100]],
  ]) { const bad = structuredClone(ok); mutate(bad); assert.throws(() => validateCampaign(bad, 12)); }
});

test('google host detection matches only google hosts', () => {
  for (const host of ['www.google.com', 'google.de', 'consent.google.com', 'maps.google.de']) assert.equal(isGoogleHost(host), true, host);
  for (const host of ['google.example.com', 'notgoogle.com', 'google.com.evil.example', 'googleusercontent.com']) assert.equal(isGoogleHost(host), false, host);
});

const SNAPSHOT_WEBSITE: string[] = ["-hide_banner","-nostdin","-y","-loglevel","warning","-threads","2","-framerate","30","-i","bg.png","-ss","0","-threads","2","-i","base.mp4","-i","mask.png","-filter_complex_threads","2","-filter_complex","[0:v]scale=1920:-2,pad=1920:max(ih\\,1080):0:0:color=white,format=yuv420p,loop=loop=-1:size=1:start=0,setpts=N/(30*TB),crop=1920:1080:0:'(ih-oh)*min(t/4,1)'[background];[background]null[bg];[1:v]setpts=PTS-STARTPTS,scale=576:576:force_original_aspect_ratio=increase,crop=576:576[small];[2:v]null[alpha];[bg]null[canvas];[small][alpha]alphamerge,format=yuva420p[cam];[canvas][cam]overlay=x=W-w-77:y=H-h-77:format=yuv420:shortest=1[v]","-map","[v]","-an","-frames:v","120","-r","30","-fps_mode","cfr","-c:v","h264_videotoolbox","-allow_sw","0","-b:v","4500k","-pix_fmt","yuv420p","-profile:v","high","-level:v","4.1","-g","60","-bf","0","-force_key_frames","0","-video_track_timescale","90000","-movflags","+faststart","out.mp4"];
const SNAPSHOT_IMAGE: string[] = ["-hide_banner","-nostdin","-y","-loglevel","warning","-threads","2","-framerate","30","-i","bg.png","-ss","4","-threads","2","-i","base.mp4","-i","mask.png","-filter_complex_threads","2","-filter_complex","[0:v]scale=1920:-2,pad=1920:max(ih\\,1080):0:0:color=white,format=yuv420p,loop=loop=-1:size=1:start=0,setpts=N/(30*TB),crop=1920:1080:0:'(ih-oh)*min(t/4,1)'[background];[background]null[bg];[1:v]setpts=PTS-STARTPTS,scale=576:576:force_original_aspect_ratio=increase,crop=576:576[small];[2:v]null[alpha];[bg]null[canvas];[small][alpha]alphamerge,format=yuva420p[cam];[canvas][cam]overlay=x=W-w-77:y=H-h-77:format=yuv420:shortest=1[v]","-map","[v]","-an","-frames:v","120","-r","30","-fps_mode","cfr","-c:v","h264_videotoolbox","-allow_sw","0","-b:v","4500k","-pix_fmt","yuv420p","-profile:v","high","-level:v","4.1","-g","60","-bf","0","-force_key_frames","0","-video_track_timescale","90000","-movflags","+faststart","out.mp4"];
const SNAPSHOT_URL: string[] = ["-hide_banner","-nostdin","-y","-loglevel","warning","-threads","2","-framerate","30","-i","bg.png","-ss","8","-threads","2","-i","base.mp4","-i","mask.png","-filter_complex_threads","2","-filter_complex","[0:v]scale=1920:-2,pad=1920:max(ih\\,1080):0:0:color=white,format=yuv420p,loop=loop=-1:size=1:start=0,setpts=N/(30*TB),crop=1920:1080:0:'(ih-oh)*min(t/4,1)'[background];[background]null[bg];[1:v]setpts=PTS-STARTPTS,scale=576:576:force_original_aspect_ratio=increase,crop=576:576[small];[2:v]null[alpha];[bg]null[canvas];[small][alpha]alphamerge,format=yuva420p[cam];[canvas][cam]overlay=x=W-w-77:y=H-h-77:format=yuv420:shortest=1[v]","-map","[v]","-an","-frames:v","120","-r","30","-fps_mode","cfr","-c:v","h264_videotoolbox","-allow_sw","0","-b:v","4500k","-pix_fmt","yuv420p","-profile:v","high","-level:v","4.1","-g","60","-bf","0","-force_key_frames","0","-video_track_timescale","90000","-movflags","+faststart","out.mp4"];
const SNAPSHOT_WEBSITE_HEADER: string[] = ["-hide_banner","-nostdin","-y","-loglevel","warning","-threads","2","-framerate","30","-i","bg.png","-ss","0","-threads","2","-i","base.mp4","-i","mask.png","-i","header.png","-filter_complex_threads","2","-filter_complex","[0:v]scale=1920:-2,pad=1920:max(ih\\,1080):0:0:color=white,format=yuv420p,loop=loop=-1:size=1:start=0,setpts=N/(30*TB),crop=1920:1080:0:'(ih-oh)*min(t/4,1)'[background];[3:v]scale=1920:-1,format=rgba[header];[background][header]overlay=0:0[bg];[1:v]setpts=PTS-STARTPTS,scale=576:576:force_original_aspect_ratio=increase,crop=576:576[small];[2:v]null[alpha];[bg]null[canvas];[small][alpha]alphamerge,format=yuva420p[cam];[canvas][cam]overlay=x=W-w-77:y=H-h-77:format=yuv420:shortest=1[v]","-map","[v]","-an","-frames:v","120","-r","30","-fps_mode","cfr","-c:v","h264_videotoolbox","-allow_sw","0","-b:v","4500k","-pix_fmt","yuv420p","-profile:v","high","-level:v","4.1","-g","60","-bf","0","-force_key_frames","0","-video_track_timescale","90000","-movflags","+faststart","out.mp4"];

test('segment arguments for image, url and website are unchanged', () => {
  const campaign = campaignFixture({ pages: [
    { type: 'website', start: 0, end: 4, variable: 'website_0' },
    { type: 'image', start: 4, end: 8, src: 'page2.png' },
    { type: 'url', start: 8, end: 12, url: 'https://example.invalid' },
  ] });
  assert.deepEqual(segmentArguments(campaign, 0, 'bg.png', 'base.mp4', 'mask.png', 'out.mp4'), SNAPSHOT_WEBSITE);
  assert.deepEqual(segmentArguments(campaign, 1, 'bg.png', 'base.mp4', 'mask.png', 'out.mp4'), SNAPSHOT_IMAGE);
  assert.deepEqual(segmentArguments(campaign, 2, 'bg.png', 'base.mp4', 'mask.png', 'out.mp4'), SNAPSHOT_URL);
  assert.deepEqual(segmentArguments(campaign, 0, 'bg.png', 'base.mp4', 'mask.png', 'out.mp4', { path: 'bg.png', headerPath: 'header.png', headerHeight: 80 }), SNAPSHOT_WEBSITE_HEADER);
});

test('a different clip changes the campaign cache key', async () => {
  const dir = testDir('video-cache-key');
  try {
    const campaign = campaignFixture({ pages: [{ type: 'video', start: 0, end: 1, src: 'clip.mp4' }] });
    await writeFile(path.join(dir, 'campaign.json'), JSON.stringify(campaign));
    await writeFile(path.join(dir, 'base.mp4'), 'base-bytes');
    await writeFile(path.join(dir, 'clip.mp4'), 'clip-a');
    const before = await campaignCacheKey(campaign, dir);
    await writeFile(path.join(dir, 'clip.mp4'), 'clip-b');
    assert.notEqual(await campaignCacheKey(campaign, dir), before);
  } finally { await rm(dir, { recursive: true, force: true }); }
});

async function frameDifference(video: string, n1: number, n2: number): Promise<number> {
  const stats = await mediaCommand(['-hide_banner', '-nostdin', '-y', '-loglevel', 'error',
    '-i', video, '-i', video, '-filter_complex',
    `[0:v]select=eq(n\\,${n1}),setpts=PTS-STARTPTS,crop=32:32:0:0[a];[1:v]select=eq(n\\,${n2}),setpts=PTS-STARTPTS,crop=32:32:0:0[b];[a][b]blend=all_mode=difference,signalstats,metadata=print:file=-`,
    '-frames:v', '1', '-f', 'null', '-']);
  const yavg = Number(/YAVG=([0-9.]+)/.exec(stats)?.[1]);
  assert.ok(Number.isFinite(yavg), `YAVG parsed: ${stats.slice(-200)}`);
  return yavg;
}

test('image-video-image renders; the video section moves, then holds its last clip frame', async t => {
  if (!requireEnv(t, 'ffmpeg', 'ffprobe', 'h264_videotoolbox')) return;
  const dir = testDir('video-section');
  const campaign = campaignFixture({ output: { width: 64, height: 64, fps: 30 }, pages: [
    { type: 'image', start: 0, end: 1, src: 'still.png' },
    { type: 'video', start: 1, end: 2, src: 'clip.mp4' },
    { type: 'image', start: 2, end: 3, src: 'still.png' },
  ] });
  await writeFile(path.join(dir, 'campaign.json'), JSON.stringify(campaign));
  await mediaCommand(['-hide_banner', '-nostdin', '-y', '-loglevel', 'error', '-f', 'lavfi', '-i', 'testsrc2=size=64x64:rate=30', '-f', 'lavfi', '-i', 'sine=frequency=440:sample_rate=48000', '-t', '3', '-c:v', 'h264_videotoolbox', '-c:a', 'aac', path.join(dir, 'base.mp4')]);
  await mediaCommand(['-hide_banner', '-nostdin', '-y', '-loglevel', 'error', '-f', 'lavfi', '-i', 'color=white:size=64x64', '-frames:v', '1', '-update', '1', path.join(dir, 'still.png')]);
  await mediaCommand(['-hide_banner', '-nostdin', '-y', '-loglevel', 'error', '-f', 'lavfi', '-i', 'testsrc2=size=96x64:rate=30', '-f', 'lavfi', '-i', 'sine=frequency=880:sample_rate=48000', '-t', '0.5', '-c:v', 'h264_videotoolbox', '-c:a', 'aac', path.join(dir, 'clip.mp4')]);
  const renderer = new LocalRenderer(dir);
  try {
    const result = await renderer.render({ campaignDir: dir, variables: {} });
    const moving = await frameDifference(result.path, 33, 39);
    assert.ok(moving > 2, `the video section is not constant (YAVG diff ${moving})`);
    const held = await frameDifference(result.path, 57, 59);
    assert.ok(held < 0.5, `the last clip frame holds until the section end (YAVG diff ${held})`);
    const stats = await mediaCommand(['-hide_banner', '-nostdin', '-y', '-loglevel', 'error',
      '-i', path.join(dir, 'clip.mp4'), '-i', result.path, '-filter_complex',
      '[0:v]select=eq(n\\,14),setpts=PTS-STARTPTS,scale=64:64:force_original_aspect_ratio=increase:flags=lanczos,crop=64:64,crop=32:32:0:0[a];[1:v]select=eq(n\\,59),setpts=PTS-STARTPTS,crop=32:32:0:0[b];[a][b]blend=all_mode=difference,signalstats,metadata=print:file=-',
      '-frames:v', '1', '-f', 'null', '-']);
    const lastFrame = Number(/YAVG=([0-9.]+)/.exec(stats)?.[1]);
    assert.ok(Number.isFinite(lastFrame) && lastFrame < 4, `the section ends on the last clip frame (YAVG diff ${lastFrame})`);
  } finally { await renderer.close(); await rm(dir, { recursive: true, force: true }); }
});

const GOOGLE_RESOLVER = 'MAP www.google.com 127.0.0.1, MAP consent.google.com 127.0.0.1';
function useGoogleResolver(t: { after: (fn: () => void) => void }) {
  const before = process.env.CHROMIUM_HOST_RESOLVER_RULES;
  process.env.CHROMIUM_HOST_RESOLVER_RULES = GOOGLE_RESOLVER;
  t.after(() => { if (before === undefined) delete process.env.CHROMIUM_HOST_RESOLVER_RULES; else process.env.CHROMIUM_HOST_RESOLVER_RULES = before; });
}

function consentPage(continueUrl: string, buttons: { name: string; label: string; go: string }[]): string {
  return `<!doctype html><title>Bevor Sie zu Google weitergehen</title><style>body{margin:0;background:#fff;color:#000;font-family:sans-serif}</style><h1>Bevor Sie zu Google weitergehen</h1>${buttons.map(b => `<button data-name="${b.name}" onclick="fetch('/click?name=${b.name}').finally(()=>{location='${b.go}'})">${b.label}</button>`).join('')}`;
}

function mapsTargetPage(): string {
  return '<!doctype html><title>Muster Studio</title><style>body{margin:0;background:#fff;color:#000}</style><h1>Muster Studio</h1><div style="position:absolute;left:100px;top:350px;width:100px;height:100px;background:#000"></div><div style="position:absolute;left:1400px;top:100px;width:400px;height:200px;background:#888"></div>';
}

async function sampleGray(file: string, x: number, y: number, output: string): Promise<number> {
  await mediaCommand(['-hide_banner', '-nostdin', '-y', '-loglevel', 'error', '-i', file, '-vf', `format=gray,crop=1:1:${x}:${y}`, '-frames:v', '1', '-update', '1', output]);
  const bytes = await readFile(output);
  return bytes[bytes.indexOf(Buffer.from('\n255\n')) + 5];
}

async function listen(server: ReturnType<typeof createServer>): Promise<number> {
  await new Promise<void>(resolve => server.listen(0, '127.0.0.1', resolve));
  return (server.address() as { port: number }).port;
}

test('a google maps page is captured after exactly one reject-all click', async t => {
  if (!requireEnv(t, 'ffmpeg', 'chromium')) return;
  useGoogleResolver(t);
  const dir = testDir('google-consent');
  const clicks: string[] = [], hits: string[] = [];
  const server = createServer((request, response) => {
    const host = (request.headers.host ?? '').split(':')[0];
    const url = new URL(request.url ?? '/', 'http://placeholder');
    const port = (server.address() as { port: number }).port;
    hits.push(`${host}${url.pathname}`);
    if (url.pathname === '/click') { clicks.push(url.searchParams.get('name') ?? ''); response.end('ok'); return; }
    response.setHeader('content-type', 'text/html');
    if (host === 'www.google.com' && url.pathname === '/maps/place') {
      response.writeHead(302, { location: `http://consent.google.com:${port}/consent?continue=${encodeURIComponent(`http://www.google.com:${port}/maps/target`)}` });
      response.end(); return;
    }
    if (host === 'www.google.com' && url.pathname === '/maps/target') { response.end(mapsTargetPage()); return; }
    if (host === 'consent.google.com' && url.pathname === '/consent') {
      const cont = url.searchParams.get('continue') ?? '';
      response.end(consentPage(cont, [
        { name: 'accept', label: 'Alle akzeptieren', go: `http://consent.google.com:${port}/oops` },
        { name: 'reject', label: 'Alle ablehnen', go: cont },
        { name: 'options', label: 'Weitere Optionen', go: `http://consent.google.com:${port}/oops` },
      ]));
      return;
    }
    response.statusCode = 404; response.end('nf');
  });
  const port = await listen(server);
  const screenshotter = new Screenshotter(dir, 1, 60_000);
  try {
    const capture = await screenshotter.capture(`http://www.google.com:${port}/maps/place`, path.join(dir, 'page.png'));
    assert.deepEqual(clicks, ['reject']);
    assert.ok(hits.includes('www.google.com/maps/target'));
    assert.ok(await sampleGray(capture.path, 150, 400, path.join(dir, 'px.pgm')) < 10, 'the capture shows the maps target page');
  } finally { await screenshotter.close(); await new Promise<void>(resolve => server.close(() => resolve())); await rm(dir, { recursive: true, force: true }); }
});

test('an english consent page is dismissed with its reject-all button', async t => {
  if (!requireEnv(t, 'ffmpeg', 'chromium')) return;
  useGoogleResolver(t);
  const dir = testDir('google-consent-en');
  const clicks: string[] = [];
  const server = createServer((request, response) => {
    const host = (request.headers.host ?? '').split(':')[0];
    const url = new URL(request.url ?? '/', 'http://placeholder');
    const port = (server.address() as { port: number }).port;
    if (url.pathname === '/click') { clicks.push(url.searchParams.get('name') ?? ''); response.end('ok'); return; }
    response.setHeader('content-type', 'text/html');
    if (host === 'www.google.com' && url.pathname === '/maps/place') {
      response.writeHead(302, { location: `http://consent.google.com:${port}/consent?continue=${encodeURIComponent(`http://www.google.com:${port}/maps/target`)}` });
      response.end(); return;
    }
    if (host === 'www.google.com' && url.pathname === '/maps/target') { response.end(mapsTargetPage()); return; }
    if (host === 'consent.google.com' && url.pathname === '/consent') {
      const cont = url.searchParams.get('continue') ?? '';
      response.end(consentPage(cont, [
        { name: 'accept', label: 'Accept all', go: `http://consent.google.com:${port}/oops` },
        { name: 'reject', label: 'Reject all', go: cont },
      ]));
      return;
    }
    response.statusCode = 404; response.end('nf');
  });
  const port = await listen(server);
  const screenshotter = new Screenshotter(dir, 1, 60_000);
  try {
    await screenshotter.capture(`http://www.google.com:${port}/maps/place`, path.join(dir, 'page.png'));
    assert.deepEqual(clicks, ['reject']);
  } finally { await screenshotter.close(); await new Promise<void>(resolve => server.close(() => resolve())); await rm(dir, { recursive: true, force: true }); }
});

test('a consent page without reject-all fails as google_consent without any click', async t => {
  if (!requireEnv(t, 'ffmpeg', 'chromium')) return;
  useGoogleResolver(t);
  const dir = testDir('google-consent-missing');
  const clicks: string[] = [];
  const server = createServer((request, response) => {
    const host = (request.headers.host ?? '').split(':')[0];
    const url = new URL(request.url ?? '/', 'http://placeholder');
    const port = (server.address() as { port: number }).port;
    if (url.pathname === '/click') { clicks.push(url.searchParams.get('name') ?? ''); response.end('ok'); return; }
    response.setHeader('content-type', 'text/html');
    if (host === 'www.google.com') {
      response.writeHead(302, { location: `http://consent.google.com:${port}/consent` });
      response.end(); return;
    }
    if (host === 'consent.google.com' && url.pathname === '/consent') {
      response.end(consentPage(`http://www.google.com:${port}/`, [
        { name: 'accept', label: 'Alle akzeptieren', go: `http://consent.google.com:${port}/oops` },
        { name: 'options', label: 'Weitere Optionen', go: `http://consent.google.com:${port}/oops` },
      ]));
      return;
    }
    response.statusCode = 404; response.end('nf');
  });
  const port = await listen(server);
  const screenshotter = new Screenshotter(dir, 1, 60_000);
  try {
    await assert.rejects(screenshotter.capture(`http://www.google.com:${port}/maps/place`, path.join(dir, 'page.png')),
      (error: unknown) => error instanceof RenderError && error.reason === 'website_unreachable' && error.stage === 'capture' && error.detail === 'google_consent');
    assert.deepEqual(clicks, []);
  } finally { await screenshotter.close(); await new Promise<void>(resolve => server.close(() => resolve())); await rm(dir, { recursive: true, force: true }); }
});

test('staying on the consent page after the click fails as google_consent', async t => {
  if (!requireEnv(t, 'ffmpeg', 'chromium')) return;
  useGoogleResolver(t);
  const dir = testDir('google-consent-stuck');
  const clicks: string[] = [];
  const server = createServer((request, response) => {
    const host = (request.headers.host ?? '').split(':')[0];
    const url = new URL(request.url ?? '/', 'http://placeholder');
    const port = (server.address() as { port: number }).port;
    if (url.pathname === '/click') { clicks.push(url.searchParams.get('name') ?? ''); response.end('ok'); return; }
    response.setHeader('content-type', 'text/html');
    if (host === 'www.google.com') {
      response.writeHead(302, { location: `http://consent.google.com:${port}/consent` });
      response.end(); return;
    }
    if (host === 'consent.google.com') {
      response.end(consentPage(`http://consent.google.com:${port}/oops`, [{ name: 'reject', label: 'Alle ablehnen', go: `http://consent.google.com:${port}/oops` }]));
      return;
    }
    response.statusCode = 404; response.end('nf');
  });
  const port = await listen(server);
  const screenshotter = new Screenshotter(dir, 1, 8000);
  try {
    await assert.rejects(screenshotter.capture(`http://www.google.com:${port}/maps/place`, path.join(dir, 'page.png')),
      (error: unknown) => error instanceof RenderError && error.reason === 'website_unreachable' && error.stage === 'capture' && error.detail === 'google_consent');
    assert.deepEqual(clicks, ['reject']);
  } finally { await screenshotter.close(); await new Promise<void>(resolve => server.close(() => resolve())); await rm(dir, { recursive: true, force: true }); }
});

test('a google sorry redirect fails as google_captcha', async t => {
  if (!requireEnv(t, 'ffmpeg', 'chromium')) return;
  useGoogleResolver(t);
  const dir = testDir('google-sorry');
  const server = createServer((request, response) => {
    const host = (request.headers.host ?? '').split(':')[0];
    const url = new URL(request.url ?? '/', 'http://placeholder');
    const port = (server.address() as { port: number }).port;
    response.setHeader('content-type', 'text/html');
    if (url.pathname === '/sorry/index') {
      response.end('<!doctype html><title>Sorry</title><h1>Ungewoehnlicher Datenverkehr</h1><iframe src="/recaptcha-mock"></iframe>');
      return;
    }
    if (host === 'www.google.com') {
      response.writeHead(302, { location: `http://www.google.com:${port}/sorry/index` });
      response.end(); return;
    }
    response.statusCode = 404; response.end('nf');
  });
  const port = await listen(server);
  const screenshotter = new Screenshotter(dir, 1, 60_000);
  try {
    await assert.rejects(screenshotter.capture(`http://www.google.com:${port}/maps/place`, path.join(dir, 'page.png')),
      (error: unknown) => error instanceof RenderError && error.reason === 'website_unreachable' && error.stage === 'capture' && error.detail === 'google_captcha');
  } finally { await screenshotter.close(); await new Promise<void>(resolve => server.close(() => resolve())); await rm(dir, { recursive: true, force: true }); }
});

test('a google page showing recaptcha fails as google_captcha', async t => {
  if (!requireEnv(t, 'ffmpeg', 'chromium')) return;
  useGoogleResolver(t);
  const dir = testDir('google-recaptcha');
  const server = createServer((_request, response) => {
    response.setHeader('content-type', 'text/html');
    response.end('<!doctype html><h1>Muster Studio</h1><div class="g-recaptcha"></div><div style="width:100px;height:100px;background:#000"></div>');
  });
  const port = await listen(server);
  const screenshotter = new Screenshotter(dir, 1, 60_000);
  try {
    await assert.rejects(screenshotter.capture(`http://www.google.com:${port}/maps/place`, path.join(dir, 'page.png')),
      (error: unknown) => error instanceof RenderError && error.reason === 'website_unreachable' && error.stage === 'capture' && error.detail === 'google_captcha');
  } finally { await screenshotter.close(); await new Promise<void>(resolve => server.close(() => resolve())); await rm(dir, { recursive: true, force: true }); }
});

test('a consent return after an aborted intermediate download still captures', async t => {
  if (!requireEnv(t, 'ffmpeg', 'chromium')) return;
  useGoogleResolver(t);
  const dir = testDir('google-consent-abort');
  const clicks: string[] = [], hits: string[] = [];
  const server = createServer((request, response) => {
    const host = (request.headers.host ?? '').split(':')[0];
    const url = new URL(request.url ?? '/', 'http://placeholder');
    const port = (server.address() as { port: number }).port;
    if (url.pathname === '/click') { clicks.push(url.searchParams.get('name') ?? ''); response.end('ok'); return; }
    if (host === 'consent.google.com' && url.pathname === '/m') {
      // Field behavior 01.12.: after the click Google hops to a second consent URL whose navigation
      // aborts (ERR_ABORTED) while only the later return lands on Maps. A download aborts the
      // navigation the same way but keeps the consent page (and its return timer) alive.
      hits.push('consent/m');
      response.writeHead(200, { 'content-type': 'application/octet-stream', 'content-disposition': 'attachment; filename="m.bin"' });
      response.end('not-a-page');
      return;
    }
    response.setHeader('content-type', 'text/html');
    if (host === 'www.google.com' && url.pathname === '/maps/place') {
      response.writeHead(302, { location: `http://consent.google.com:${port}/consent?continue=${encodeURIComponent(`http://www.google.com:${port}/maps/target`)}` });
      response.end(); return;
    }
    if (host === 'www.google.com' && url.pathname === '/maps/target') { hits.push('maps/target'); response.end(mapsTargetPage()); return; }
    if (host === 'consent.google.com' && url.pathname === '/consent') {
      response.end(`<!doctype html><title>Bevor Sie zu Google weitergehen</title><h1>Bevor Sie zu Google weitergehen</h1><button onclick="fetch('/click?name=reject').finally(()=>{location='http://consent.google.com:${port}/m';setTimeout(()=>{location='http://www.google.com:${port}/maps/target'},800)})">Alle ablehnen</button>`);
      return;
    }
    response.statusCode = 404; response.end('nf');
  });
  const port = await listen(server);
  const screenshotter = new Screenshotter(dir, 1, 60_000);
  try {
    const capture = await screenshotter.capture(`http://www.google.com:${port}/maps/place`, path.join(dir, 'page.png'));
    assert.deepEqual(clicks, ['reject']);
    assert.deepEqual(hits, ['consent/m', 'maps/target']);
    assert.ok(await sampleGray(capture.path, 150, 400, path.join(dir, 'px.pgm')) < 10, 'the capture shows the maps target page');
  } finally { await screenshotter.close(); await new Promise<void>(resolve => server.close(() => resolve())); await rm(dir, { recursive: true, force: true }); }
});

test('a consent click navigating synchronously still captures', async t => {
  if (!requireEnv(t, 'ffmpeg', 'chromium')) return;
  useGoogleResolver(t);
  const dir = testDir('google-consent-sync-submit');
  const targets: string[] = [];
  const server = createServer((request, response) => {
    const host = (request.headers.host ?? '').split(':')[0];
    const url = new URL(request.url ?? '/', 'http://placeholder');
    const port = (server.address() as { port: number }).port;
    response.setHeader('content-type', 'text/html');
    if (host === 'www.google.com' && url.pathname === '/maps/place') {
      response.writeHead(302, { location: `http://consent.google.com:${port}/consent` });
      response.end(); return;
    }
    if (host === 'www.google.com' && url.pathname === '/maps/target') { targets.push(url.search); response.end(mapsTargetPage()); return; }
    if (host === 'consent.google.com' && url.pathname === '/consent') {
      // A submit navigation can start while the click evaluate is still resolving
      // ("Execution context was destroyed"); that still counts as a performed click.
      response.end(`<!doctype html><title>Bevor Sie zu Google weitergehen</title><h1>Bevor Sie zu Google weitergehen</h1><form action="http://www.google.com:${port}/maps/target" method="get"><input type="hidden" name="from" value="reject"><button type="submit">Alle ablehnen</button></form>`);
      return;
    }
    response.statusCode = 404; response.end('nf');
  });
  const port = await listen(server);
  const screenshotter = new Screenshotter(dir, 1, 60_000);
  try {
    await screenshotter.capture(`http://www.google.com:${port}/maps/place`, path.join(dir, 'page.png'));
    assert.deepEqual(targets, ['?from=reject']);
  } finally { await screenshotter.close(); await new Promise<void>(resolve => server.close(() => resolve())); await rm(dir, { recursive: true, force: true }); }
});

test('a non-google page with a reject-all button gets no click', async t => {
  if (!requireEnv(t, 'ffmpeg', 'chromium')) return;
  const before = process.env.CHROMIUM_HOST_RESOLVER_RULES;
  delete process.env.CHROMIUM_HOST_RESOLVER_RULES;
  t.after(() => { if (before !== undefined) process.env.CHROMIUM_HOST_RESOLVER_RULES = before; });
  const dir = testDir('non-google-no-click');
  const clicks: string[] = [];
  const server = createServer((request, response) => {
    const url = new URL(request.url ?? '/', 'http://placeholder');
    if (url.pathname === '/click') { clicks.push(url.searchParams.get('name') ?? ''); response.end('ok'); return; }
    response.setHeader('content-type', 'text/html');
    response.end('<!doctype html><h1>Muster Studio</h1><button onclick="fetch(\'/click?name=reject\')">Alle ablehnen</button><div style="width:100px;height:100px;background:#000"></div><div style="width:400px;height:200px;background:#888"></div>');
  });
  const port = await listen(server);
  const screenshotter = new Screenshotter(dir, 1, 60_000);
  try {
    const capture = await screenshotter.capture(`http://127.0.0.1:${port}/`, path.join(dir, 'page.png'));
    assert.ok(capture.recordedAt);
    assert.deepEqual(clicks, []);
  } finally { await screenshotter.close(); await new Promise<void>(resolve => server.close(() => resolve())); await rm(dir, { recursive: true, force: true }); }
});
