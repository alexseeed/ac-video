import { spawn } from 'node:child_process';
import { createHash } from 'node:crypto';
import { createReadStream } from 'node:fs';
import { readFile, readdir, realpath, rename, rm, stat, writeFile } from 'node:fs/promises';
import os from 'node:os';
import path from 'node:path';
import { chromium, type Browser } from 'playwright';
import { type Campaign, ensureDataDirectory, safeHttpUrl, validateCampaign } from './model.js';

const DEFAULT_DATA = path.resolve(import.meta.dirname, '../../data');
const FFMPEG = ['-hide_banner', '-nostdin', '-y', '-loglevel', 'warning'];
export class RenderError extends Error {
  constructor(public reason: string) { super(reason); }
}

export class Semaphore {
  private active = 0;
  private waiting: (() => void)[] = [];
  constructor(public readonly limit: number) {
    if (!Number.isSafeInteger(limit) || limit < 1) throw new Error('Parallelism must be a positive integer');
  }
  async run<T>(task: () => Promise<T>): Promise<T> {
    if (this.active >= this.limit) await new Promise<void>(resolve => this.waiting.push(resolve));
    else this.active++;
    try { return await task(); }
    finally { const next = this.waiting.shift(); if (next) next(); else this.active--; }
  }
}

export async function dataDirectory(value = process.env.DATA_DIR || DEFAULT_DATA): Promise<string> {
  return ensureDataDirectory(value);
}

export async function mediaCommand(args: string[], binary = 'ffmpeg'): Promise<string> {
  const dataDir = await dataDirectory();
  const temp = path.join(dataDir, 'tmp');
  ensureDataDirectory(temp);
  return await new Promise<string>((resolve, reject) => {
    const process = spawn(binary, args, { stdio: ['ignore', 'pipe', 'pipe'], env: { ...globalThis.process.env, TMPDIR: temp } });
    let out = '', error = '';
    const timer = setTimeout(() => { process.kill('SIGKILL'); reject(new RenderError('media_timeout')); }, 20 * 60_000);
    process.stdout.on('data', chunk => { out += chunk; });
    process.stderr.on('data', chunk => { error = (error + chunk).slice(-10_000); });
    process.on('error', cause => { clearTimeout(timer); reject(cause); });
    process.on('close', code => { clearTimeout(timer); code === 0 ? resolve(out) : reject(new Error(`${binary} failed (${code}): ${error}`)); });
  });
}

export async function probe(file: string): Promise<any> {
  return JSON.parse(await mediaCommand(['-v', 'error', '-show_streams', '-show_format', '-of', 'json', file], 'ffprobe'));
}

export async function localAsset(dir: string, relative: string): Promise<string> {
  if (typeof relative !== 'string' || !relative || path.isAbsolute(relative) || /(^|[\/])\.env/i.test(relative)) throw new Error('Assets must be relative local files');
  const root = await realpath(dir), asset = await realpath(path.resolve(root, relative));
  if (!asset.startsWith(root + path.sep) || !(await stat(asset)).isFile()) throw new Error('Asset escapes campaign directory');
  return asset;
}

export async function loadCampaign(dir: string): Promise<{ campaign: Campaign; durationSec: number; dir: string }> {
  const actual = await realpath(dir);
  const candidate = JSON.parse(await readFile(path.join(actual, 'campaign.json'), 'utf8'));
  const base = await localAsset(actual, candidate.baseVideo);
  const info = await probe(base);
  const durationSec = Number(info.format.duration);
  if (!Number.isFinite(durationSec) || durationSec <= 0 || info.streams.filter((s: any) => s.codec_type === 'video').length !== 1 || info.streams.filter((s: any) => s.codec_type === 'audio').length !== 1) throw new Error('Base video needs one video and one audio stream');
  validateCampaign(candidate, durationSec);
  for (const page of candidate.pages) if (page.type === 'image') await localAsset(actual, page.src);
  return { campaign: candidate, durationSec, dir: actual };
}

async function fileHash(file: string): Promise<string> {
  const digest = createHash('sha256');
  for await (const bytes of createReadStream(file)) digest.update(bytes);
  return digest.digest('hex');
}

export async function campaignCacheKey(campaign: Campaign, dir: string): Promise<string> {
  const digest = createHash('sha256').update('ac-video-render-v1\n').update(JSON.stringify(campaign));
  for (const relative of [campaign.baseVideo, ...campaign.pages.flatMap(page => page.type === 'image' ? [page.src] : [])]) digest.update(relative).update(await fileHash(await localAsset(dir, relative)));
  return digest.digest('hex');
}

// These selectors only hide known consent layers; no consent is granted and no button is clicked.
export const CMP_CSS = `#usercentrics-root,#usercentrics-cmp-ui,#CybotCookiebotDialog,#CybotCookiebotDialogBodyUnderlay,#BorlabsCookieBox,.borlabs-cookie,#onetrust-consent-sdk,#onetrust-banner-sdk,.onetrust-pc-dark-filter,.cmplz-cookiebanner,.cmplz-popup-overlay,.rcb-banner,.rcb-consent,.cky-consent-container,.cky-overlay,#cookie-law-info-bar,.cli-modal-backdrop,[data-cookiebanner],#CookiebotWidget{display:none!important;visibility:hidden!important}html,body{overflow:auto!important}`;

export async function chromiumExecutable(): Promise<string | undefined> {
  if (process.env.CHROMIUM_EXECUTABLE) return process.env.CHROMIUM_EXECUTABLE;
  try { await stat(chromium.executablePath()); return undefined; } catch {}
  if (process.platform === 'darwin') {
    const cache = path.join(os.homedir(), 'Library/Caches/ms-playwright');
    const versions = (await readdir(cache)).filter(name => /^chromium_headless_shell-\d+$/.test(name)).sort((a, b) => Number(b.split('-').at(-1)) - Number(a.split('-').at(-1)));
    for (const version of versions) {
      const executable = path.join(cache, version, `chrome-headless-shell-mac-${process.arch === 'arm64' ? 'arm64' : 'x64'}`, 'chrome-headless-shell');
      try { await stat(executable); return executable; } catch {}
    }
  }
  return undefined;
}

export class Screenshotter {
  private browser?: Promise<Browser>;
  private queue: Semaphore;
  constructor(private dataDir: string, parallel = 3, private timeoutMs = 20_000) { this.dataDir = ensureDataDirectory(dataDir); this.queue = new Semaphore(parallel); }
  private async getBrowser(): Promise<Browser> {
    this.browser ??= (async () => {
      const temp = path.join(this.dataDir, 'tmp');
      ensureDataDirectory(temp);
      // Playwright itself creates its profile and artifacts with os.tmpdir().
      process.env.TMPDIR = temp;
      return await chromium.launch({ headless: true, timeout: 20_000, executablePath: await chromiumExecutable(), downloadsPath: temp, artifactsDir: temp, args: [`--disk-cache-dir=${path.join(temp, 'chromium-cache')}`], env: { ...process.env, TMPDIR: temp } });
    })();
    return this.browser;
  }
  async capture(url: string, output: string): Promise<void> {
    if (!safeHttpUrl(url)) throw new RenderError('website_unreachable');
    await this.queue.run(async () => {
      const browser = await this.getBrowser();
      const context = await browser.newContext({ viewport: { width: 1920, height: 1080 }, deviceScaleFactor: 1, serviceWorkers: 'block' });
      const deadline = Date.now() + this.timeoutMs;
      const remaining = () => { const ms = deadline - Date.now(); if (ms <= 0) throw new RenderError('website_unreachable'); return ms; };
      let timer: ReturnType<typeof setTimeout>;
      const expired = new Promise<never>((_resolve, reject) => { timer = setTimeout(() => { reject(new RenderError('website_unreachable')); void context.close().catch(() => {}); }, this.timeoutMs); });
      try {
        await Promise.race([(async () => {
        const page = await context.newPage();
        const response = await page.goto(url, { waitUntil: 'load', timeout: remaining() });
        if (!response || response.status() >= 400) throw new RenderError('website_unreachable');
        await page.addStyleTag({ content: CMP_CSS });
        await page.evaluate(timeout => Promise.race([document.fonts.ready, new Promise(resolve => setTimeout(resolve, timeout))]), Math.min(1500, remaining()));
        const height = await page.evaluate(() => Math.max(1080, Math.min(8000, Math.max(document.documentElement.scrollHeight, document.body.scrollHeight))));
        await page.screenshot({ path: output, fullPage: true, clip: { x: 0, y: 0, width: 1920, height }, timeout: remaining() });
        })(), expired]);
      } catch { throw new RenderError('website_unreachable'); }
      finally { clearTimeout(timer!); await context.close(); }
    });
  }
  async close(): Promise<void> { if (this.browser) await (await this.browser).close(); }
}

export function segmentFrames(start: number, end: number, fps: number): number { return Math.round(end * fps) - Math.round(start * fps); }

async function settle(tasks: Promise<unknown>[]): Promise<void> {
  const results = await Promise.allSettled(tasks), failure = results.find(result => result.status === 'rejected');
  if (failure?.status === 'rejected') throw failure.reason;
}

export function segmentArguments(campaign: Campaign, pageIndex: number, background: string, base: string, mask: string, output: string): string[] {
  const page = campaign.pages[pageIndex], { width, height, fps } = campaign.output;
  const frames = segmentFrames(page.start, page.end, fps), duration = frames / fps;
  const diameter = Math.max(2, 2 * Math.round(width * campaign.bubble.diameterPct / 200));
  const margin = Math.round(width * campaign.bubble.marginPct / 100);
  const left = campaign.bubble.corner.endsWith('left'), top = campaign.bubble.corner.startsWith('top');
  const graph = `[0:v]scale=${width}:-2,pad=${width}:max(ih\\,${height}):0:0:color=white,format=yuv420p,loop=loop=-1:size=1:start=0,setpts=N/(${fps}*TB),crop=${width}:${height}:0:'(ih-oh)*min(t/${duration},1)'[bg];[1:v]setpts=PTS-STARTPTS,scale=${diameter}:${diameter}:force_original_aspect_ratio=increase,crop=${diameter}:${diameter}[small];[small][2:v]alphamerge,format=yuva420p[cam];[bg][cam]overlay=x=${left ? margin : `W-w-${margin}`}:y=${top ? margin : `H-h-${margin}`}:format=yuv420:shortest=1[v]`;
  return [...FFMPEG, '-threads', '2', '-framerate', String(fps), '-i', background, '-ss', String(page.start), '-threads', '2', '-i', base, '-i', mask, '-filter_complex_threads', '2', '-filter_complex', graph, '-map', '[v]', '-an', '-frames:v', String(frames), '-r', String(fps), '-fps_mode', 'cfr', '-c:v', 'h264_videotoolbox', '-allow_sw', '0', '-b:v', '4500k', '-pix_fmt', 'yuv420p', '-profile:v', 'high', '-level:v', '4.1', '-g', String(fps * 2), '-bf', '0', '-force_key_frames', '0', '-video_track_timescale', '90000', '-movflags', '+faststart', output];
}

export async function validateRender(file: string, campaign: Campaign, durationSec: number): Promise<any> {
  const info = await probe(file), video = info.streams.filter((s: any) => s.codec_type === 'video'), audio = info.streams.filter((s: any) => s.codec_type === 'audio');
  const expected = Math.round(durationSec * campaign.output.fps);
  if (video.length !== 1 || audio.length !== 1 || video[0].codec_name !== 'h264' || audio[0].codec_name !== 'aac' || video[0].width !== campaign.output.width || video[0].height !== campaign.output.height || Number(video[0].nb_frames) !== expected || video[0].r_frame_rate !== `${campaign.output.fps}/1` || Math.abs(Number(info.format.duration) - durationSec) > 0.1 || Math.abs(Number(audio[0].duration) - durationSec) > 0.1) throw new RenderError('render_validation_failed');
  const packets = JSON.parse(await mediaCommand(['-v', 'error', '-select_streams', 'v:0', '-show_packets', '-show_entries', 'packet=pts_time,flags', '-of', 'json', file], 'ffprobe')).packets;
  const times = packets.map((packet: any) => Number(packet.pts_time)).sort((a: number, b: number) => a - b);
  if (times.length !== expected || times.some((value: number, index: number) => Math.abs(value - index / campaign.output.fps) > 0.001)) throw new RenderError('render_frame_gap');
  for (const page of campaign.pages) {
    const start = Math.round(page.start * campaign.output.fps) / campaign.output.fps;
    if (!packets.some((packet: any) => Math.abs(Number(packet.pts_time) - start) < 0.001 && packet.flags.includes('K'))) throw new RenderError('segment_missing_idr');
  }
  const audioPackets = JSON.parse(await mediaCommand(['-v', 'error', '-select_streams', 'a:0', '-show_packets', '-show_entries', 'packet=pts_time,duration_time', '-of', 'json', file], 'ffprobe')).packets;
  if (audioPackets.some((packet: any, index: number) => index > 0 && Math.abs(Number(packet.pts_time) - Number(audioPackets[index - 1].pts_time) - Number(audioPackets[index - 1].duration_time)) > 0.001)) throw new RenderError('render_audio_gap');
  return info;
}

export interface RenderResult { path: string; durationSec: number; elapsedSec: number; cacheKey: string }
export class LocalRenderer {
  readonly screenshots: Screenshotter;
  private encoders: Semaphore;
  private preparing = new Map<string, Promise<string>>();
  constructor(readonly dataDir: string, renderParallel = 2, screenshotParallel = 3) {
    this.dataDir = ensureDataDirectory(dataDir);
    this.encoders = new Semaphore(renderParallel); this.screenshots = new Screenshotter(dataDir, screenshotParallel);
  }
  private async prepare(campaign: Campaign, dir: string, key: string): Promise<string> {
    if (this.preparing.has(key)) return this.preparing.get(key)!;
    const preparing = (async () => {
      const cache = path.join(this.dataDir, 'render-cache', key);
      ensureDataDirectory(cache);
      try { await stat(path.join(cache, 'ready.json')); return cache; } catch {}
      const base = await localAsset(dir, campaign.baseVideo);
      const diameter = Math.max(2, 2 * Math.round(campaign.output.width * campaign.bubble.diameterPct / 200));
      await mediaCommand([...FFMPEG, '-f', 'lavfi', '-i', `nullsrc=size=${diameter}x${diameter},format=gray,geq=lum='if(lte((X-(W-1)/2)^2+(Y-(H-1)/2)^2,(${diameter}/2-1)^2),255,0)'`, '-frames:v', '1', '-update', '1', path.join(cache, 'mask.png')]);
      await mediaCommand([...FFMPEG, '-i', base, '-vn', '-c:a', 'aac', '-b:a', '128k', path.join(cache, 'audio.m4a')]);
      const captures = new Map<string, Promise<string>>();
      await settle(campaign.pages.map(async (page, index) => {
        if (page.type === 'website') return;
        let background: string;
        if (page.type === 'image') background = await localAsset(dir, page.src);
        else {
          if (!captures.has(page.url)) captures.set(page.url, (async () => {
            const screenshot = path.join(cache, `fixed-${index}.png`); await this.screenshots.capture(page.url, screenshot); return screenshot;
          })());
          background = await captures.get(page.url)!;
        }
        await this.encoders.run(() => mediaCommand(segmentArguments(campaign, index, background, base, path.join(cache, 'mask.png'), path.join(cache, `segment-${index}.mp4`))));
      }));
      await writeFile(path.join(cache, 'ready.json'), JSON.stringify({ key }));
      return cache;
    })();
    this.preparing.set(key, preparing);
    try { return await preparing; } catch (error) { this.preparing.delete(key); throw error; }
  }
  async render(options: { campaignDir: string; variables: Record<string, unknown>; outputPath?: string }): Promise<RenderResult> {
    const started = performance.now(), { campaign, durationSec, dir } = await loadCampaign(options.campaignDir);
    const key = await campaignCacheKey(campaign, dir), cache = await this.prepare(campaign, dir, key);
    const runDir = path.join(this.dataDir, 'renders', `${Date.now()}-${createHash('sha256').update(JSON.stringify(options.variables)).update(String(Math.random())).digest('hex').slice(0, 12)}`);
    ensureDataDirectory(runDir);
    const output = options.outputPath ? path.resolve(options.outputPath) : path.join(runDir, 'video.mp4');
    if (!output.startsWith(this.dataDir + path.sep)) throw new Error('Render output must be inside DATA_DIR');
    ensureDataDirectory(path.dirname(output));
    let completed = false;
    try {
    const captures = new Map<string, Promise<string>>(), segments: string[] = [];
    await settle(campaign.pages.map(async (page, index) => {
      if (page.type !== 'website') { segments[index] = path.join(cache, `segment-${index}.mp4`); return; }
      const url = options.variables[page.variable];
      if (typeof url !== 'string' || !safeHttpUrl(url)) throw new RenderError('website_unreachable');
      if (!captures.has(url)) captures.set(url, (async () => {
        const screenshot = path.join(runDir, `website-${index}.png`); await this.screenshots.capture(url, screenshot); return screenshot;
      })());
      const background = await captures.get(url)!;
      segments[index] = path.join(runDir, `segment-${index}.mp4`);
      const base = await localAsset(dir, campaign.baseVideo);
      await this.encoders.run(() => mediaCommand(segmentArguments(campaign, index, background, base, path.join(cache, 'mask.png'), segments[index])));
    }));
    const list = path.join(runDir, 'concat.txt');
    await writeFile(list, segments.map(segment => `file '${segment.replaceAll("'", "'\\''")}'`).join('\n'));
    const partial = output + '.partial.mp4';
    await mediaCommand([...FFMPEG, '-f', 'concat', '-safe', '0', '-i', list, '-i', path.join(cache, 'audio.m4a'), '-map', '0:v:0', '-map', '1:a:0', '-c', 'copy', '-t', String(durationSec), '-movflags', '+faststart', partial]);
    await validateRender(partial, campaign, durationSec);
    await rename(partial, output);
    completed = true;
    return { path: output, durationSec, elapsedSec: (performance.now() - started) / 1000, cacheKey: key };
    } finally {
      // Retain only the final bounded upload buffer; screenshots and intermediate segments are transient.
      await rm(output + '.partial.mp4', { force: true });
      for (const entry of await readdir(runDir)) {
        const file = path.join(runDir, entry);
        if (!(completed && file === output)) await rm(file, { recursive: true, force: true });
      }
      if (!output.startsWith(runDir + path.sep) || !completed) await rm(runDir, { recursive: true, force: true });
    }
  }
  async close(): Promise<void> { await this.screenshots.close(); }
}

export async function renderCampaign(options: { campaignDir: string; variables: Record<string, unknown>; dataDir?: string; outputPath?: string }): Promise<RenderResult> {
  const renderer = new LocalRenderer(await dataDirectory(options.dataDir));
  try { return await renderer.render(options); } finally { await renderer.close(); }
}
