import { spawn } from 'node:child_process';
import { createHash } from 'node:crypto';
import { promises as dnsPromises, type LookupAddress } from 'node:dns';
import { createServer, request as httpRequest, type Server } from 'node:http';
import { BlockList, connect as netConnect, isIP, type Socket } from 'node:net';
import { createReadStream } from 'node:fs';
import { readFile, readdir, realpath, rename, rm, stat, writeFile } from 'node:fs/promises';
import os from 'node:os';
import path from 'node:path';
import { domainToUnicode, fileURLToPath } from 'node:url';
import { chromium, type Browser, type BrowserContext, type Page, type Response } from 'playwright';
import { acquireAmazonSlot, amazonPageReason, amazonStatusReason, isAmazonHost } from './amazon.js';
import { DEFAULT_DATA_DIR, type Campaign, ensureDataDirectory, safeHttpUrl, validateCampaign } from './model.js';

const FFMPEG = ['-hide_banner', '-nostdin', '-y', '-loglevel', 'warning'];
export type RenderStage = 'capture' | 'encode' | 'validate' | 'gif' | 'upload' | 'fallback';
export class RenderError extends Error {
  public stage?: RenderStage;
  public detail?: string;
  constructor(public reason: string, init?: { stage?: RenderStage; detail?: string }) {
    super(init?.detail ? `${reason}: ${init.detail}` : reason);
    this.stage = init?.stage;
    this.detail = init?.detail;
  }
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

export async function dataDirectory(value = process.env.DATA_DIR || DEFAULT_DATA_DIR): Promise<string> {
  return ensureDataDirectory(value);
}

export async function mediaCommand(args: string[], binary = 'ffmpeg', stage?: RenderStage): Promise<string> {
  const dataDir = await dataDirectory();
  const temp = path.join(dataDir, 'tmp');
  ensureDataDirectory(temp);
  return await new Promise<string>((resolve, reject) => {
    const process = spawn(binary, args, { stdio: ['ignore', 'pipe', 'pipe'], env: { ...globalThis.process.env, TMPDIR: temp } });
    let out = '', error = '';
    const timer = setTimeout(() => { process.kill('SIGKILL'); reject(new RenderError('media_timeout', { stage, detail: 'deadline' })); }, 20 * 60_000);
    process.stdout.on('data', chunk => { out += chunk; });
    process.stderr.on('data', chunk => { error = (error + chunk).slice(-10_000); });
    process.on('error', cause => { clearTimeout(timer); reject(cause); });
    process.on('close', code => {
      clearTimeout(timer);
      if (code === 0) { resolve(out); return; }
      const lastLine = error.split('\n').map(line => line.trim()).filter(Boolean).at(-1) ?? '';
      reject(new RenderError('render_failed', { stage, detail: `${binary} exit ${code}${lastLine ? `: ${lastLine}` : ''}` }));
    });
  });
}

export async function probe(file: string, stage?: RenderStage): Promise<any> {
  return JSON.parse(await mediaCommand(['-v', 'error', '-show_streams', '-show_format', '-of', 'json', file], 'ffprobe', stage));
}

// First-screen main-color shares measured 04.12.2026: real pages 0.105-0.912 (minimal werbeagentur-profil.de 0.925), empty captures 0.985 (davidkrause) and 0.988 (black hero).
// shortcut: white-empty pages (0.944) pass just below the threshold and gray gradients need an edge/detail measure; revisit when samples show it.
export const NEAR_EMPTY_MAIN_COLOR_SHARE = 0.97;

// Share of the top 75 % of the first screen in the most common gray bin (width 6) ± 1 bin; undefined when unreadable.
export async function mainColorShare(file: string): Promise<number | undefined> {
  const rawFile = file + '.share.bin';
  try {
    await mediaCommand([...FFMPEG, '-i', file, '-vf', 'scale=1920:-2,crop=1920:810:0:0,scale=256:108,format=gray', '-f', 'rawvideo', rawFile]);
    const pixels = await readFile(rawFile);
    if (pixels.length !== 256 * 108) return undefined;
    const bins = new Array<number>(43).fill(0);
    for (const value of pixels) bins[Math.floor(value / 6)]++;
    const main = bins.indexOf(Math.max(...bins));
    let count = 0;
    for (let bin = Math.max(0, main - 1); bin <= Math.min(42, main + 1); bin++) count += bins[bin];
    return count / pixels.length;
  } catch {
    return undefined;
  } finally {
    await rm(rawFile, { force: true });
  }
}

export async function renderMailGif(video: string, output: string): Promise<void> {
  const overlay = fileURLToPath(new URL('./gif-play.png', import.meta.url));
  await mediaCommand([...FFMPEG, '-t', '10', '-i', video, '-i', overlay, '-filter_complex',
    '[0:v]fps=1,scale=448:252:flags=lanczos,setpts=N/2/TB[v];[v][1:v]overlay=0:0:format=auto,split[a][b];[a]palettegen=max_colors=128:stats_mode=full[p];[b][p]paletteuse=dither=bayer:bayer_scale=4',
    '-r', '2', '-frames:v', '10', '-loop', '0', output], 'ffmpeg', 'gif');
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
  for (const page of candidate.pages) if (page.type === 'image') { await localAsset(actual, page.src); if (page.header !== undefined) await localAsset(actual, page.header); } else if (page.type === 'video') { await localAsset(actual, page.src); }
  return { campaign: candidate, durationSec, dir: actual };
}

async function fileHash(file: string): Promise<string> {
  const digest = createHash('sha256');
  for await (const bytes of createReadStream(file)) digest.update(bytes);
  return digest.digest('hex');
}

export async function campaignCacheKey(campaign: Campaign, dir: string): Promise<string> {
  const digest = createHash('sha256').update('ac-video-render-v6-frosted-header\n').update(JSON.stringify(campaign));
  for (const relative of [campaign.baseVideo, ...campaign.pages.flatMap(page => page.type === 'image' ? [page.src, ...(page.header ? [page.header] : [])] : page.type === 'video' ? [page.src] : [])]) digest.update(relative).update(await fileHash(await localAsset(dir, relative)));
  return digest.digest('hex');
}

// These selectors only hide known consent layers; no consent is granted. Nothing is clicked except one "Reject all" on Google's own consent page (see dismissGoogleConsent).
// Visible body overflow keeps height:100% pages painting below the fold instead of trapping them in a viewport-high scroll box.
// A dominant inner scroller (Docs preview scrolls its editor, not the document) is prescrolled to paint virtualized content, then unfolded so the document grows.
// shortcut: one vertical top-level scroller only; nested, horizontal or iframe scrollers stay a still frame, extend when a sample shows it.
export const CMP_CSS = `#usercentrics-root,#usercentrics-cmp-ui,#CybotCookiebotDialog,#CybotCookiebotDialogBodyUnderlay,#BorlabsCookieBox,.borlabs-cookie,#onetrust-consent-sdk,#onetrust-banner-sdk,.onetrust-pc-dark-filter,.cmplz-cookiebanner,.cmplz-popup-overlay,.rcb-banner,.rcb-consent,.cky-consent-container,.cky-overlay,#cookie-law-info-bar,.cli-modal-backdrop,[data-cookiebanner],#CookiebotWidget,#shopify-pc__banner,.shopify-pc__banner__dialog,shopify-chat,[class*="Avada-Cookies"],.cc-window,.cc-banner,[class*="kl-private-reset-css"][role="dialog"],[class*="jdgm-popup-widget"],csm-cookie-consent{display:none!important;visibility:hidden!important}html{overflow:auto!important;scroll-behavior:auto!important}body{overflow:visible!important;scroll-behavior:auto!important}`;

// Landmarks and consent markers that tell fixed overlays apart from fixed page content; passed into the capture evaluates below.
const OVERLAY_MARKERS = 'header,nav,aside,dialog,[role="banner"],[role="navigation"],[role="dialog"],[role="alertdialog"],[aria-modal="true"],[aria-hidden="true"],[hidden],[id*="cookie" i],[class*="cookie" i],[id*="consent" i],[class*="consent" i]';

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

export interface ScreenshotCapture { path: string; headerPath?: string; headerHeight?: number; recordedAt?: string; fallback?: 'http'; fallbackHost?: string }

// Brand tokens are the registrant's words: IDN decoded, lowercase, umlauts expanded, split on hyphens, dots and digits, plus the glued spelling.
// shortcut: multi-part public suffixes (co.uk) read the wrong label; use a PSL when samples show it.
const GENERIC_BRAND_WORDS = new Set(['online', 'shop', 'info', 'home', 'gmbh', 'group', 'service', 'web', 'media', 'design', 'agentur', 'consulting', 'digital', 'team', 'haus']);
// shortcut: fixed list of larger places and regions only; smaller places can still match alone, extend when a case shows up in website_fallback_http pairs.
const GENRE_BRAND_WORDS = new Set(['werbeagentur', 'werbedesign', 'webdesign', 'grafik', 'grafikdesign', 'medien', 'marketing', 'kommunikation', 'studio', 'kreativ', 'werbung', 'fotografie', 'film', 'video', 'software', 'solutions', 'systems', 'beratung', 'immobilien', 'handwerk', 'bau',
  'berlin', 'hamburg', 'muenchen', 'koeln', 'frankfurt', 'duesseldorf', 'leipzig', 'stuttgart', 'dortmund', 'bremen', 'essen', 'dresden', 'nuernberg', 'hannover', 'duisburg', 'bochum', 'wuppertal', 'bielefeld', 'bonn', 'mannheim', 'karlsruhe', 'muenster', 'augsburg', 'wiesbaden', 'moenchengladbach', 'gelsenkirchen', 'aachen', 'braunschweig', 'kiel', 'chemnitz', 'magdeburg', 'freiburg', 'krefeld', 'halle', 'mainz', 'erfurt', 'luebeck', 'oberhausen', 'rostock', 'kassel', 'hagen', 'potsdam', 'saarbruecken', 'hamm', 'oldenburg', 'ludwigshafen', 'muelheim', 'leverkusen', 'darmstadt', 'osnabrueck', 'solingen', 'herne', 'heidelberg', 'paderborn', 'neuss', 'regensburg', 'ingolstadt', 'pforzheim', 'wuerzburg', 'offenbach', 'heilbronn', 'fuerth', 'goettingen', 'ulm', 'wolfsburg', 'reutlingen', 'bremerhaven', 'bottrop', 'erlangen', 'recklinghausen', 'remscheid', 'koblenz', 'bergisch', 'gladbach', 'bergischgladbach', 'jena', 'trier', 'salzgitter', 'siegen', 'moers', 'kaiserslautern', 'hildesheim', 'cottbus',
  'wien', 'graz', 'linz', 'salzburg', 'innsbruck', 'klagenfurt',
  'zuerich', 'genf', 'geneve', 'basel', 'lausanne', 'bern', 'winterthur',
  'rhein', 'main', 'ruhr', 'nord', 'sued', 'ost', 'west', 'bayern', 'sachsen', 'allgaeu', 'bodensee', 'ostsee', 'nordsee']);
function normalizeBrand(value: string): string {
  return value.toLowerCase().replace(/ä/g, 'ae').replace(/ö/g, 'oe').replace(/ü/g, 'ue').replace(/ß/g, 'ss');
}
function isGenericBrandWord(token: string): boolean {
  return GENERIC_BRAND_WORDS.has(token) || GENRE_BRAND_WORDS.has(token);
}
export function brandTokens(hostname: string): string[] {
  const labels = domainToUnicode(hostname.replace(/:\d+$/, '')).toLowerCase().split('.').filter(Boolean);
  const registrable = labels.length > 1 ? labels[labels.length - 2] : labels[0] ?? '';
  const parts = normalizeBrand(registrable).split(/[-.0-9]+/).filter(Boolean);
  const tokens = parts.filter(token => token.length >= 4 && !isGenericBrandWord(token));
  // The glued spelling counts too, so muster-bau also matches musterbau; genre words stay in it but never count alone.
  const glued = parts.filter(part => !GENERIC_BRAND_WORDS.has(part)).join('');
  if (tokens.length && glued.length >= 4 && !isGenericBrandWord(glued) && !tokens.includes(glued)) tokens.push(glued);
  return tokens;
}
export function matchesBrandToken(tokens: string[], targetHost: string, title: string, imprintText = ''): boolean {
  if (!tokens.length) return false;
  const gluedInput = tokens.join('');
  const candidates = tokens.includes(gluedInput) ? tokens : [...tokens, gluedInput];
  const labels = domainToUnicode(targetHost.replace(/:\d+$/, '')).toLowerCase().split('.').filter(Boolean);
  const kept = labels.length > 1 ? labels.slice(0, -1) : labels;
  const parts = kept.flatMap(label => normalizeBrand(label).split('-')).filter(Boolean);
  const hostForms = new Set<string>();
  for (let i = 0; i < parts.length; i++) { let run = ''; for (let j = i; j < parts.length; j++) { run += parts[j]; hostForms.add(run); } }
  const words = [title, imprintText].flatMap(text => normalizeBrand(text).split(/[^a-z0-9]+/).filter(Boolean));
  // Generic words never count as single hits; short tokens (<5) need a second, different hit anywhere.
  const hits = new Set(candidates.filter(token => !isGenericBrandWord(token) && (hostForms.has(token) || words.includes(token))));
  return hits.size > 0 && ([...hits].some(hit => hit.length >= 5) || hits.size > 1);
}

const PARKING_PATTERNS = ['domain is for sale', 'domain kaufen', 'diese domain', 'this domain', 'sedo', 'parked', 'coming soon', 'under construction', 'baustelle', 'website coming soon', 'dan', 'bodis', 'parkingcrew']
  .map(marker => new RegExp(`\\b${marker.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')}\\b`));
export function hasParkingMarker(title: string, text: string): boolean {
  const page = `${title}\n${text}`.toLowerCase();
  return PARKING_PATTERNS.some(pattern => pattern.test(page));
}

export function isGoogleHost(hostname: string): boolean {
  const host = hostname.split(':')[0].toLowerCase().replace(/\.$/, '');
  return /^(www\.|maps\.|consent\.)?google\.[a-z0-9-]+$/.test(host);
}

export function isGoogleDocsHost(hostname: string): boolean {
  return hostname.split(':')[0].toLowerCase().replace(/\.$/, '') === 'docs.google.com';
}

function isGoogleConsentHost(hostname: string): boolean {
  return isGoogleHost(hostname) && hostname.split(':')[0].toLowerCase().startsWith('consent.google.');
}

function isGoogleSorryUrl(target: URL): boolean {
  return isGoogleHost(target.hostname) && (target.pathname === '/sorry' || target.pathname.startsWith('/sorry/'));
}

const hasRecaptcha = (page: Page): Promise<boolean> => page.evaluate(() => !!document.querySelector('iframe[src*="recaptcha" i],.g-recaptcha'));

// The only click the renderer makes: one "Reject all" when a Google URL lands on Google's consent page.
// shortcut: consent reached by a late client-side redirect after this check stays unhandled; revisit when samples show it.
async function dismissGoogleConsent(page: Page, url: string, remaining: () => number): Promise<void> {
  if (!isGoogleHost(new URL(url).hostname)) return;
  const current = new URL(page.url());
  if (isGoogleSorryUrl(current) || await hasRecaptcha(page)) throw new RenderError('website_unreachable', { stage: 'capture', detail: 'google_captcha' });
  if (!isGoogleConsentHost(current.hostname)) return;
  // No function definitions here: the transpiler would wrap them in a helper the browser cannot see.
  let clicked: boolean;
  try {
    clicked = await page.evaluate(() => {
      for (const el of document.querySelectorAll('button,[role="button"]')) {
        const button = el as HTMLElement;
        if (!button.offsetWidth && !button.offsetHeight && !el.getClientRects().length) continue;
        const text = el.textContent?.trim();
        if (text !== 'Alle ablehnen' && text !== 'Reject all') continue;
        button.click();
        return true;
      }
      return false;
    });
  } catch (error) {
    // A navigation starting mid-click destroys the context after the click happened.
    if (error instanceof Error && error.message.includes('Execution context was destroyed')) clicked = true;
    else throw error;
  }
  if (!clicked) throw new RenderError('website_unreachable', { stage: 'capture', detail: 'google_consent' });
  // shortcut: the return target is any Google host off the consent page; revisit when samples show a different target.
  // Aborted intermediate hops end a waitForURL but never commit, so poll the committed URL instead.
  // The wait leaves a second for the verdict: a later return could not finish the capture anyway.
  const end = Date.now() + Math.max(1, remaining() - 1000);
  while (Date.now() < end) {
    const next = new URL(page.url());
    if (isGoogleHost(next.hostname) && !isGoogleConsentHost(next.hostname)) break;
    await page.waitForTimeout(Math.min(200, Math.max(1, end - Date.now())));
  }
  try { await page.waitForLoadState('domcontentloaded', { timeout: Math.max(1, remaining()) }); } catch { remaining(); }
  const returned = new URL(page.url());
  if (isGoogleSorryUrl(returned) || await hasRecaptcha(page)) throw new RenderError('website_unreachable', { stage: 'capture', detail: 'google_captcha' });
  if (isGoogleConsentHost(returned.hostname)) throw new RenderError('website_unreachable', { stage: 'capture', detail: 'google_consent' });
}

async function httpFallback(context: BrowserContext, url: string, remaining: () => number): Promise<{ page: Page; response: Response | null; host: string }> {
  // A fresh page avoids the failed navigation's error page; anything unverified stays unreachable.
  const page = await context.newPage();
  const response = await page.goto('http://' + url.slice('https://'.length), { waitUntil: 'domcontentloaded', timeout: remaining() }).catch(() => null);
  if (!response || response.status() >= 400) throw new RenderError('website_unreachable', { stage: 'fallback', detail: !response ? 'no_response' : `http_${response.status()}` });
  const target = page.url();
  if (!safeHttpUrl(target)) throw new RenderError('website_unreachable', { stage: 'fallback', detail: 'invalid_url' });
  if (!await anfrageErlaubt(target)) throw new RenderError('website_unreachable', { stage: 'fallback', detail: 'blocked_private' });
  const host = new URL(target).hostname;
  const title = await page.title().catch(() => '');
  const text = await page.evaluate(() => document.body?.innerText ?? '').catch(() => '');
  if (hasParkingMarker(title, text)) throw new RenderError('website_unreachable', { stage: 'fallback', detail: 'parking' });
  const tokens = brandTokens(new URL(url).hostname);
  if (!tokens.length) throw new RenderError('website_unreachable', { stage: 'fallback', detail: 'no_brand_tokens' });
  if (!matchesBrandToken(tokens, host, title)) {
    const href = await page.evaluate((): string | null => {
      const link = [...document.querySelectorAll('a')].find(anchor => /^\s*(impressum|imprint)\s*$/i.test(anchor.textContent ?? ''));
      return link?.href ?? null;
    }).catch(() => null);
    if (!href || !safeHttpUrl(href)) throw new RenderError('website_unreachable', { stage: 'fallback', detail: 'no_imprint' });
    const imprint = await context.newPage();
    try {
      const imprintResponse = await imprint.goto(href, { waitUntil: 'domcontentloaded', timeout: remaining() }).catch(() => null);
      if (!imprintResponse || imprintResponse.status() >= 400) throw new RenderError('website_unreachable', { stage: 'fallback', detail: !imprintResponse ? 'imprint_no_response' : `imprint_http_${imprintResponse.status()}` });
      if (!await anfrageErlaubt(imprint.url())) throw new RenderError('website_unreachable', { stage: 'fallback', detail: 'blocked_private' });
      const imprintText = await imprint.evaluate(() => document.body?.innerText ?? '').catch(() => '');
      if (!matchesBrandToken(tokens, '', '', imprintText)) throw new RenderError('website_unreachable', { stage: 'fallback', detail: 'brand_mismatch' });
    } finally {
      await imprint.close().catch(() => {});
    }
  }
  return { page, response, host };
}
// SSRF-Schutz (Befund 7uqq, SSRF2): Lead-Websites sind öffentlich; der Renderer lädt nie private,
// lokale oder Link-Local-Adressen. Tests schalten die Sperre per ALLOW_PRIVATE_WEBSITES=1 aus;
// der Worker verweigert dann außerhalb von NODE_ENV=test den Start (assertTestExceptionAllowed).
// Chromium geht durch den lokalen Proxy unten: Der löst jeden Host selbst auf, prüft jede Adresse
// mit privateAdresse und verbindet genau diese IP. Das schließt DNS-Rebinding (Prüfung und Verbindung
// nutzen dieselbe Antwort) und Redirect-Hops von Unterressourcen (jeder Hop geht durch den Proxy).
// shortcut: nur das Well-known-NAT64-Präfix 64:ff9b::/96; lokale NAT64-Präfixe (RFC 8219) sind ohne Netzkonfiguration nicht erkennbar.
const PRIVATE_NETWORKS = new BlockList();
for (const [network, prefix] of [['0.0.0.0', 8], ['10.0.0.0', 8], ['100.64.0.0', 10], ['127.0.0.0', 8], ['169.254.0.0', 16], ['172.16.0.0', 12], ['192.168.0.0', 16], ['198.18.0.0', 15]] as const) PRIVATE_NETWORKS.addSubnet(network, prefix, 'ipv4');
PRIVATE_NETWORKS.addAddress('::', 'ipv6');
PRIVATE_NETWORKS.addAddress('::1', 'ipv6');
PRIVATE_NETWORKS.addSubnet('fc00::', 7, 'ipv6');
PRIVATE_NETWORKS.addSubnet('fe80::', 10, 'ipv6');

function ipv6Bytes(ip: string): number[] | undefined {
  const seiten = ip.split('::');
  if (seiten.length > 2) return undefined;
  const worte: number[] = [];
  for (const [i, seite] of seiten.entries()) {
    if (seite === '') continue;
    for (const gruppe of seite.split(':')) {
      if (gruppe.includes('.')) {
        const teile = gruppe.split('.');
        if (teile.length !== 4) return undefined;
        const zahlen: number[] = [];
        for (const teil of teile) {
          if (!/^\d{1,3}$/.test(teil) || Number(teil) > 255) return undefined;
          zahlen.push(Number(teil));
        }
        worte.push(zahlen[0] * 256 + zahlen[1], zahlen[2] * 256 + zahlen[3]);
      } else {
        if (!/^[0-9a-fA-F]{1,4}$/.test(gruppe)) return undefined;
        worte.push(parseInt(gruppe, 16));
      }
    }
    if (i === 0 && seiten.length === 2) worte.push(-1);
  }
  const luecke = worte.indexOf(-1);
  if (luecke === -1) {
    if (worte.length !== 8) return undefined;
  } else {
    const fehlend = 8 - (worte.length - 1);
    if (fehlend < 1) return undefined;
    worte.splice(luecke, 1, ...new Array(fehlend).fill(0));
  }
  return worte.flatMap(w => [w >> 8, w & 0xff]);
}

export function privateAdresse(ip: string): boolean {
  const version = isIP(ip);
  if (!version) return false;
  if (PRIVATE_NETWORKS.check(ip, version === 4 ? 'ipv4' : 'ipv6')) return true;
  // NAT64 (RFC 6052) transportiert IPv4 in 64:ff9b::/96; nur eingebettet private Ziele sperren,
  // öffentliche bleiben über NAT64 erreichbar.
  if (version !== 6) return false;
  const bytes = ipv6Bytes(ip);
  if (!bytes || bytes[0] !== 0x00 || bytes[1] !== 0x64 || bytes[2] !== 0xff || bytes[3] !== 0x9b
    || bytes.slice(4, 12).some(b => b !== 0)) return false;
  return PRIVATE_NETWORKS.check(`${bytes[12]}.${bytes[13]}.${bytes[14]}.${bytes[15]}`, 'ipv4');
}

export type WebsiteLookup = (hostname: string, options: { all: true }) => Promise<LookupAddress[]>;

export type AnfrageGrund = 'erlaubt' | 'privat' | 'dns';

export async function anfrageGrund(url: string, lookup: WebsiteLookup = dnsPromises.lookup): Promise<AnfrageGrund> {
  if (process.env.ALLOW_PRIVATE_WEBSITES === '1') return 'erlaubt';
  let parsed: URL;
  try { parsed = new URL(url); } catch { return 'privat'; }
  if (parsed.protocol === 'data:' || parsed.protocol === 'blob:') return 'erlaubt';
  if (!safeHttpUrl(url)) return 'privat';
  const host = parsed.hostname.replace(/^\[|\]$/g, '');
  if (isIP(host)) return privateAdresse(host) ? 'privat' : 'erlaubt';
  const name = host.toLowerCase().replace(/\.$/, '');
  if (name === 'localhost' || name.endsWith('.localhost') || name.endsWith('.local') || name.endsWith('.internal')) return 'privat';
  let adressen: LookupAddress[];
  try { adressen = await lookup(host, { all: true }); } catch { return 'dns'; }
  if (!Array.isArray(adressen) || adressen.length === 0) return 'dns';
  return adressen.some(eintrag => privateAdresse(eintrag.address)) ? 'privat' : 'erlaubt';
}

export async function anfrageErlaubt(url: string, lookup: WebsiteLookup = dnsPromises.lookup): Promise<boolean> {
  return await anfrageGrund(url, lookup) === 'erlaubt';
}

async function proxyZiel(hostname: string, lookup: WebsiteLookup): Promise<{ ips: string[] } | { grund: 'privat' | 'dns' }> {
  const testAusnahme = process.env.ALLOW_PRIVATE_WEBSITES === '1';
  if (isIP(hostname)) return !testAusnahme && privateAdresse(hostname) ? { grund: 'privat' } : { ips: [hostname] };
  let adressen: LookupAddress[];
  try { adressen = await lookup(hostname, { all: true }); } catch { return { grund: 'dns' }; }
  if (!Array.isArray(adressen) || adressen.length === 0) return { grund: 'dns' };
  if (!testAusnahme && adressen.some(eintrag => privateAdresse(eintrag.address))) return { grund: 'privat' };
  // v4 zuerst: Heimnetze mit kaputtem v6 kosten sonst pro Verbindung ein Timeout; in der Familie gilt DNS-Reihenfolge.
  return { ips: [...adressen].sort((a, b) => a.family - b.family).map(eintrag => eintrag.address) };
}

// Je Adresse kurz warten, insgesamt begrenzt: 16 Adressen mal 3 s wären länger als die Aufnahme.
const PROXY_PRO_ADRESSE_MS = 3000;
const PROXY_GESAMT_MS = 10_000;

function verbindeEinzeln(ip: string, port: number, ms: number): Promise<Socket> {
  return new Promise((resolve, reject) => {
    let fertig = false;
    const socket = netConnect(port, ip);
    const timer = setTimeout(() => { if (!fertig) { fertig = true; socket.destroy(); reject(new Error('verbindungs-timeout')); } }, ms);
    timer.unref?.();
    socket.once('connect', () => { if (!fertig) { fertig = true; clearTimeout(timer); resolve(socket); } });
    socket.once('error', fehler => { if (!fertig) { fertig = true; clearTimeout(timer); socket.destroy(); reject(fehler); } });
  });
}

async function verbindeMitFallback(ips: string[], port: number, proAdresseMs: number, gesamtMs: number): Promise<{ socket: Socket; ip: string } | undefined> {
  const ende = Date.now() + gesamtMs;
  for (const ip of ips) {
    const rest = ende - Date.now();
    if (rest <= 0) return undefined;
    try {
      return { socket: await verbindeEinzeln(ip, port, Math.min(proAdresseMs, rest)), ip };
    } catch { continue; }
  }
  return undefined;
}

function proxyBypassHosts(): string {
  // Test-Fixtures laufen über Host-Resolver-Regeln und umgehen den Proxy; alles andere geht durch.
  const hosts = new Set<string>();
  for (const match of process.env.CHROMIUM_HOST_RESOLVER_RULES?.matchAll(/\bMAP\s+([^\s,]+)\s+\S+/g) ?? []) hosts.add(match[1]);
  return ['<-loopback>', ...hosts].join(',');
}

export async function startSsrfProxy(lookup: WebsiteLookup, optionen?: { proAdresseMs?: number; gesamtMs?: number }): Promise<{ server: Server; port: number }> {
  const proAdresseMs = optionen?.proAdresseMs ?? PROXY_PRO_ADRESSE_MS;
  const gesamtMs = optionen?.gesamtMs ?? PROXY_GESAMT_MS;
  const server = createServer();
  server.on('request', (clientReq, clientRes) => {
    (async () => {
      let ziel: URL;
      try {
        ziel = new URL(clientReq.url ?? '');
        if (ziel.protocol !== 'http:' || !ziel.hostname) throw new Error('kein http-Proxyziel');
      } catch { clientRes.writeHead(400, { connection: 'close' }); clientRes.end(); return; }
      const host = ziel.hostname.replace(/^\[|\]$/g, '');
      const aufgeloest = await proxyZiel(host, lookup);
      if (process.env.ALLOW_PRIVATE_WEBSITES !== '1' && 'grund' in aufgeloest) {
        clientRes.writeHead(aufgeloest.grund === 'privat' ? 403 : 502, { connection: 'close' });
        clientRes.end();
        return;
      }
      const ips = 'ips' in aufgeloest ? aufgeloest.ips : [host];
      // shortcut: TCP-Probe plus eigene HTTP-Verbindung (eine Extra-Verbindung); Socket teilen, wenn Messung am http-Pfad zeigt.
      const erreichbar = await verbindeMitFallback(ips, Number(ziel.port) || 80, proAdresseMs, gesamtMs).catch(() => undefined);
      if (!erreichbar || clientReq.destroyed) { erreichbar?.socket.destroy(); if (!clientRes.headersSent) { clientRes.writeHead(502, { connection: 'close' }); clientRes.end(); } return; }
      const ip = erreichbar.ip;
      erreichbar.socket.destroy();
      const kopf: Record<string, string | string[] | undefined> = { ...clientReq.headers, host: ziel.host, connection: 'close' };
      delete kopf['proxy-connection']; delete kopf['proxy-authorization'];
      const upstream = httpRequest({ host: ip, port: Number(ziel.port) || 80, method: clientReq.method, path: ziel.pathname + ziel.search, headers: kopf, agent: false }, upstreamRes => {
        const antwort: Record<string, string | string[] | undefined> = { ...upstreamRes.headers, connection: 'close' };
        delete antwort['transfer-encoding']; delete antwort['keep-alive']; delete antwort['trailer']; delete antwort['upgrade'];
        clientRes.writeHead(upstreamRes.statusCode ?? 502, antwort);
        upstreamRes.pipe(clientRes);
      });
      upstream.on('error', () => { if (!clientRes.headersSent) clientRes.writeHead(502, { connection: 'close' }); clientRes.end(); });
      clientReq.on('error', () => upstream.destroy());
      clientReq.pipe(upstream);
    })().catch(() => { if (!clientRes.headersSent) clientRes.writeHead(502, { connection: 'close' }); clientRes.end(); });
  });
  server.on('connect', (clientReq, clientSocket, head) => {
    (async () => {
      const trennung = (clientReq.url ?? '').lastIndexOf(':');
      const host = (trennung === -1 ? '' : (clientReq.url ?? '').slice(0, trennung)).replace(/^\[|\]$/g, '');
      const port = Number(trennung === -1 ? '' : (clientReq.url ?? '').slice(trennung + 1));
      if (!host || !Number.isSafeInteger(port) || port < 1 || port > 65535) { clientSocket.destroy(); return; }
      const aufgeloest = await proxyZiel(host, lookup);
      if (process.env.ALLOW_PRIVATE_WEBSITES !== '1' && 'grund' in aufgeloest) { clientSocket.destroy(); return; }
      const erreichbar = await verbindeMitFallback('ips' in aufgeloest ? aufgeloest.ips : [host], port, proAdresseMs, gesamtMs).catch(() => undefined);
      if (!erreichbar || clientSocket.destroyed) { erreichbar?.socket.destroy(); clientSocket.destroy(); return; }
      const upstream = erreichbar.socket;
      upstream.on('error', () => clientSocket.destroy());
      clientSocket.on('error', () => upstream.destroy());
      clientSocket.write('HTTP/1.1 200 Connection Established\r\n\r\n');
      if (head?.length) upstream.write(head);
      clientSocket.pipe(upstream);
      upstream.pipe(clientSocket);
    })().catch(() => clientSocket.destroy());
  });
  // ws://-Upgrades scheitern geschlossen; context.route sperrt ws:-URLs heute schon.
  server.on('upgrade', (_clientReq, socket) => socket.destroy());
  server.on('clientError', (_error, socket) => socket.destroy());
  await new Promise<void>(resolve => server.listen(0, '127.0.0.1', resolve));
  return { server, port: (server.address() as { port: number }).port };
}

// Testmodus ist NODE_ENV=test, gesetzt von `npm test`; worker.env setzt NODE_ENV nie.
export function assertTestExceptionAllowed(): void {
  if (process.env.ALLOW_PRIVATE_WEBSITES === '1' && process.env.NODE_ENV !== 'test')
    throw new Error('Refusing to start with ALLOW_PRIVATE_WEBSITES=1 outside tests (NODE_ENV=test); unset it for production');
}

export class Screenshotter {
  private browser?: Promise<Browser>;
  private proxy?: { server: Server; port: number };
  private queue: Semaphore;
  constructor(private dataDir: string, parallel = 3, private timeoutMs = Number(process.env.SCREENSHOT_TIMEOUT_MS ?? 45_000), private lookup: WebsiteLookup = dnsPromises.lookup) {
    if (!Number.isSafeInteger(timeoutMs) || timeoutMs < 1 || timeoutMs > 2_147_483_647) throw new Error('SCREENSHOT_TIMEOUT_MS must be a positive timer-safe integer');
    this.dataDir = ensureDataDirectory(dataDir); this.queue = new Semaphore(parallel);
  }
  private async getBrowser(): Promise<Browser> {
    this.browser ??= (async () => {
      const temp = path.join(this.dataDir, 'tmp');
      ensureDataDirectory(temp);
      // Playwright itself creates its profile and artifacts with os.tmpdir().
      process.env.TMPDIR = temp;
      const resolverRules = process.env.CHROMIUM_HOST_RESOLVER_RULES ? [`--host-resolver-rules=${process.env.CHROMIUM_HOST_RESOLVER_RULES}`] : [];
      const proxy = await startSsrfProxy(this.lookup);
      this.proxy = proxy;
      // <-loopback hebt Chromiums eingebaute Proxy-Umgehung für Loopback auf; --disable-quic hält
      // UDP/HTTP3 vom Proxy fern, sonst liefe verschlüsselter Verkehr an der Prüfung vorbei.
      const proxyArgs = [`--proxy-server=http://127.0.0.1:${proxy.port}`, `--proxy-bypass-list=${proxyBypassHosts()}`, '--disable-quic'];
      try {
        return await chromium.launch({ headless: true, timeout: this.timeoutMs, executablePath: await chromiumExecutable(), downloadsPath: temp, artifactsDir: temp, args: [`--disk-cache-dir=${path.join(temp, 'chromium-cache')}`, ...proxyArgs, ...resolverRules], env: { ...process.env, TMPDIR: temp } });
      } catch (error) { proxy.server.close(); throw error; }
    })();
    return this.browser;
  }
  async capture(url: string, output: string): Promise<ScreenshotCapture> {
    if (!safeHttpUrl(url)) throw new RenderError('website_unreachable', { stage: 'capture', detail: 'invalid_url' });
    ensureDataDirectory(path.dirname(path.resolve(output)));
    const host = new URL(url).hostname;
    // The amazon interval waits before the capture deadline and the screenshot slot.
    // shortcut: cold browser start or busy screenshot slots shift the HTTP arrival gap slightly; wait past getBrowser() when arrivals must be exact.
    if (isAmazonHost(host)) await acquireAmazonSlot(this.dataDir);
    return await this.queue.run(async () => {
      const browser = await this.getBrowser();
      // Some sites answer the default HeadlessChrome user agent with an empty body.
      // Strict-CSP pages would reject our injected capture styles; the page is only recorded, then discarded.
      const context = await browser.newContext({ viewport: { width: 1920, height: 1080 }, deviceScaleFactor: 1, serviceWorkers: 'block', locale: 'de-DE', bypassCSP: true, userAgent: 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/140.0.0.0 Safari/537.36' });
      // SSRF-Schutz: jede Anfrage des Kontexts (iframe, Ressource, Fallback-Seiten) gegen
      // private Ziele prüfen, WebSockets schließen. Der Handler wirft nie; das DNS-Ergebnis gilt je Aufnahme.
      const adressen = new Map<string, Promise<LookupAddress[]>>();
      const cachedLookup: WebsiteLookup = (host, optionen) => {
        if (!adressen.has(host)) adressen.set(host, this.lookup(host, optionen));
        return adressen.get(host)!;
      };
      if (process.env.ALLOW_PRIVATE_WEBSITES !== '1') {
        if (typeof context.route === 'function') {
          await context.route('**/*', async route => {
            let ok = false;
            try { ok = await anfrageErlaubt(route.request().url(), cachedLookup); } catch { ok = false; }
            await (ok ? route.continue() : route.abort('blockedbyclient')).catch(() => {});
          });
        }
        if (typeof context.routeWebSocket === 'function') {
          await context.routeWebSocket(/.*/, ws => { void ws.close().catch(() => {}); });
        }
      }
      // A failed theme stylesheet (error page instead of CSS) parses to zero rules, but so does a
      // comment-only one; record network failures so the stylesheet guard below can tell them apart.
      const failedStyles = new Set<string>();
      // Test doubles replace the browser context without event support; without evidence the guard below passes.
      if (typeof context.on === 'function') {
        context.on('response', response => {
          if (response.request().resourceType() !== 'stylesheet') return;
          const status = response.status();
          if (status >= 300 && status < 400) return;
          const url = response.url();
          if (!url.startsWith('http')) return;
          const type = response.headers()['content-type'] ?? '';
          if (status >= 400 || !type.includes('css')) failedStyles.add(url);
        });
        context.on('requestfailed', request => {
          if (request.resourceType() !== 'stylesheet') return;
          if (request.url().startsWith('http')) failedStyles.add(request.url());
        });
      }
      const deadline = Date.now() + this.timeoutMs;
      const remaining = () => { const ms = deadline - Date.now(); if (ms <= 0) throw new RenderError('render_failed', { stage: 'capture', detail: 'deadline' }); return ms; };
      // C1 readiness waits share one 4 s budget per capture; the screenshot keeps its 4 s reserve.
      let settleSpent = 0;
      const settleSlice = (cap: number): number => {
        let reserve = 0;
        try { reserve = remaining() - 4000; } catch { return 0; }
        return Math.max(0, Math.min(cap, 4000 - settleSpent, reserve));
      };
      const settleWait = async (wait: (ms: number) => Promise<unknown>, cap: number): Promise<void> => {
        const slice = settleSlice(cap);
        if (slice <= 0) return;
        const start = Date.now();
        try { await wait(slice); } catch { remaining(); }
        settleSpent += Date.now() - start;
      };
      let timer: ReturnType<typeof setTimeout>;
      const expired = new Promise<never>((_resolve, reject) => { timer = setTimeout(() => { reject(new RenderError('render_failed', { stage: 'capture', detail: 'deadline' })); void context.close().catch(() => {}); }, this.timeoutMs); });
      try {
        return await Promise.race([(async () => {
        const startGrund = await anfrageGrund(url, cachedLookup);
        if (startGrund !== 'erlaubt') throw new RenderError('website_unreachable', { stage: 'capture', detail: startGrund === 'dns' ? 'name_not_resolved' : 'blocked_private' });
        let page = await context.newPage();
        let fallback: 'http' | undefined, fallbackHost: string | undefined;
        const response = await page.goto(url, { waitUntil: 'domcontentloaded', timeout: remaining() }).catch(async (error: Error) => {
          // An https-only TLS failure retries once over plain http with parking and brand checks.
          if (/net::ERR_(SSL_\w+|CERT_\w+)\b/.test(error.message) && url.startsWith('https://')) {
            const accepted = await httpFallback(context, url, remaining);
            page = accepted.page; fallback = 'http'; fallbackHost = accepted.host;
            return accepted.response;
          }
          // Navigation timeouts can be slow assets or CPU contention on an otherwise reachable page.
          if (/net::ERR_(BLOCKED_BY_CLIENT|NAME_NOT_RESOLVED|CONNECTION_\w+|ADDRESS_UNREACHABLE|NETWORK_UNREACHABLE|INTERNET_DISCONNECTED|PROXY_CONNECTION_FAILED|TUNNEL_CONNECTION_FAILED|EMPTY_RESPONSE|INVALID_RESPONSE|SSL_\w+|CERT_\w+)\b/.test(error.message)) throw new RenderError('website_unreachable', { stage: 'capture', detail: error.message });
          throw new RenderError('render_failed', { stage: 'capture', detail: error.message });
        });
        const amazonStatus = amazonStatusReason(host, response?.status());
        if (amazonStatus) throw new RenderError('website_blocked', { stage: 'capture', detail: amazonStatus });
        if (!response || response.status() >= 400) {
          // Proxy-Fehlerseiten (403 privat, 502 DNS) landen hier; frisch auflösen statt Cache,
          // damit ein Rebinding zwischen Startprüfung und Diagnose nicht als http_403 tarnt.
          if (response && response.status() >= 400) {
            const fehlerGrund = await anfrageGrund(page.url(), this.lookup).catch((): AnfrageGrund => 'privat');
            if (fehlerGrund !== 'erlaubt') throw new RenderError('website_unreachable', { stage: 'capture', detail: fehlerGrund === 'dns' ? 'name_not_resolved' : 'blocked_private' });
          }
          throw new RenderError('website_unreachable', { stage: 'capture', detail: !response ? 'no_response' : `http_${response.status()}` });
        }
        const endGrund = await anfrageGrund(page.url(), cachedLookup);
        if (endGrund !== 'erlaubt') throw new RenderError('website_unreachable', { stage: 'capture', detail: endGrund === 'dns' ? 'name_not_resolved' : 'blocked_private' });
        await dismissGoogleConsent(page, url, remaining);
        // Hanging trackers or huge images delay the load event for tens of seconds; capture anyway after a short grace period.
        // shortcut: images still loading after this wait are missing from the capture; adjust the limit when samples show it.
        try { await page.waitForLoadState('load', { timeout: Math.min(15_000, this.timeoutMs * 0.4, remaining()) }); } catch { remaining(); }
        if (isAmazonHost(host)) {
          const amazonPage = await amazonPageReason(page);
          if (amazonPage) throw new RenderError('website_blocked', { stage: 'capture', detail: amazonPage });
        }
        await page.addStyleTag({ content: CMP_CSS });
        await page.evaluate(timeout => Promise.race([document.fonts.ready, new Promise(resolve => setTimeout(resolve, timeout))]), Math.min(1500, remaining()));
        // Blank pages answer HTTP 200 with an empty body; fail them instead of rendering a white video.
        const blank = () => document.body.innerText.trim() === '' && document.body.querySelector('img,svg,canvas,video,picture,iframe') === null;
        if (await page.evaluate(blank)) {
          // Late-loading SPAs get one grace period before the page counts as blank.
          await page.waitForTimeout(Math.min(1500, remaining()));
          if (await page.evaluate(blank)) throw new RenderError('website_blank', { stage: 'capture', detail: 'empty_body' });
        }
        // A dominant inner scroller on a non-scrolling document is prescrolled (virtualized paint), then unfolded.
        // shortcut: inner scroller only for docs.google.com; extend to other hosts when website samples show it.
        const captureHost = (() => { try { return new URL(page.url()).hostname; } catch { return ''; } })();
        const innerScroller = isGoogleDocsHost(captureHost) && await page.evaluate((): boolean => {
          if (Math.max(document.documentElement.scrollHeight, document.body.scrollHeight) > innerHeight + 200) return false;
          let best: HTMLElement | null = null;
          for (const el of document.querySelectorAll<HTMLElement>('body *')) {
            const rect = el.getBoundingClientRect();
            if (rect.width < innerWidth * .5 || rect.height < innerHeight * .5 || el.clientHeight < innerHeight * .5) continue;
            if (el.scrollHeight < el.clientHeight * 1.5 || el.scrollHeight - el.clientHeight < 800) continue;
            if (!best || el.scrollHeight > best.scrollHeight) best = el;
          }
          if (!best) return false;
          best.setAttribute('data-ac-video-inner-scroll', '');
          return true;
        });
        if (innerScroller) {
          for (let y = 800; y < 8000 && remaining() > 2000; y += 800) {
            const bottom = await page.evaluate(y => {
              const el = document.querySelector<HTMLElement>('[data-ac-video-inner-scroll]');
              if (!el) return 0;
              el.scrollTop = y;
              return Math.min(8000, el.scrollHeight) - el.clientHeight;
            }, y);
            await page.waitForTimeout(Math.min(250, remaining()));
            if (y >= bottom) break;
          }
          await page.evaluate(() => {
            const el = document.querySelector<HTMLElement>('[data-ac-video-inner-scroll]');
            if (!el) return;
            el.scrollTop = 0;
            el.style.setProperty('height', 'auto', 'important');
            el.style.setProperty('max-height', 'none', 'important');
            el.style.setProperty('min-height', '0', 'important');
            el.style.setProperty('overflow', 'visible', 'important');
            el.style.setProperty('overflow-y', 'visible', 'important');
          });
          // Tiles painted during the prescroll may still be loading; broken ones already count as complete.
          try {
            await page.waitForFunction(() => {
              const root = document.querySelector('[data-ac-video-inner-scroll]');
              if (!root) return true;
              return [...root.querySelectorAll('img')].every(img => img.complete);
            }, null, { timeout: Math.max(1, Math.min(10_000, remaining() - 2000)), polling: 250 });
          } catch { remaining(); }
        }
        // Trigger JS and native lazy images without spending the screenshot's reserved deadline.
        for (let y = 800; y < 8000 && remaining() > 2000; y += 800) {
          const bottom = await page.evaluate(y => { window.scrollTo({ left: 0, top: y, behavior: 'instant' }); return Math.min(8000, Math.max(document.documentElement.scrollHeight, document.body.scrollHeight)) - innerHeight; }, y);
          await page.waitForTimeout(Math.min(250, remaining()));
          if (y >= bottom) break;
        }
        // shortcut: preserve wide top headers up to 220 px; extend when a campaign needs sidebars or transformed header wrappers.
        const headerHeight = await page.evaluate((overlayMarkers: string) => {
          let height = 0;
          for (const el of document.querySelectorAll<HTMLElement>('body *')) {
            // Fixed parallax media inside the content (hero images) is page content, not an overlay.
            if (el.matches('img,svg,canvas,video') && el.closest('main,article,[role="main"]')) continue;
            const style = getComputedStyle(el), rect = el.getBoundingClientRect();
            if (!['fixed', 'sticky'].includes(style.position) || rect.width === 0 || rect.height === 0) continue;
            // shortcut: identify content stickies by viewport width/height; extend for narrow pinned content layouts.
            if (style.position === 'sticky' && rect.width >= innerWidth * .5 && rect.height > 220 && !el.closest(overlayMarkers)) {
              el.style.setProperty('position', 'relative', 'important');
              continue;
            }
            // Fixed parallax heroes are content, not overlays: viewport-sized, stacked behind everything (z auto), no overlay markers.
            // Page-level state (cookies-not-set on body) is not an overlay marker.
            // shortcut: a fullscreen fixed overlay without z-index and without overlay markers stays visible; extend the markers when a sample shows it.
            const marker = style.position === 'fixed' ? el.closest(overlayMarkers) : null;
            if (style.position === 'fixed' && rect.width >= innerWidth * .5 && rect.height > 220 && Number.isNaN(Number.parseInt(style.zIndex, 10)) && (marker === null || marker === document.body || marker === document.documentElement)) continue;
            el.setAttribute('data-ac-video-fixed', '');
            if (style.visibility === 'visible' && Number(style.opacity) > 0 && rect.top >= -1 && rect.top < 10 && rect.width >= innerWidth * .5 && rect.height <= 220) {
              el.setAttribute('data-ac-video-header', '');
              height = Math.max(height, Math.ceil(rect.bottom));
            }
          }
          return height;
        }, OVERLAY_MARKERS);
        try { await page.waitForLoadState('networkidle', { timeout: Math.min(800, remaining()) }); } catch { remaining(); }
        // Freezing mid-transition parks sliders half-way; let finite animations finish first (infinite ones never settle).
        await settleWait(ms => page.waitForFunction(() => !document.getAnimations().some(anim => {
          // Pending covers delay-phase animations whose first frame has not ticked yet.
          if (anim.playState !== 'running' && (anim.playState as string) !== 'pending') return false;
          let iterations: unknown = 1;
          try { iterations = anim.effect?.getComputedTiming().iterations; } catch { iterations = 1; }
          return iterations !== Infinity;
        }), null, { timeout: ms, polling: 200 }), 3000);
        await page.addStyleTag({ content: '*,*::before,*::after{animation:none!important;transition:none!important;scroll-behavior:auto!important}' });
        // Park the pointer in a neutral corner so no hover tooltip is captured.
        const viewport = page.viewportSize() ?? { width: 1920, height: 1080 };
        await page.mouse.move(viewport.width - 1, viewport.height - 1);
        const capture: ScreenshotCapture = { path: output, ...(fallback ? { fallback, fallbackHost } : {}) };
        if (headerHeight > 0) {
          capture.headerPath = output + '.header.png'; capture.headerHeight = headerHeight;
          await page.evaluate(() => {
            for (const el of document.querySelectorAll<HTMLElement>('html,body,body *')) {
              if (el.closest('[data-ac-video-header]')) continue;
              el.setAttribute('data-ac-video-header-original-style', el.getAttribute('style') ?? '');
              if (!el.hasAttribute('style')) el.setAttribute('data-ac-video-header-no-style', '');
              if (el.querySelector('[data-ac-video-header]')) {
                el.setAttribute('data-ac-video-header-ancestor', '');
                el.style.setProperty('background', 'none', 'important');
                el.style.setProperty('box-shadow', 'none', 'important');
                el.style.setProperty('backdrop-filter', 'none', 'important');
              } else {
                // Opacity also hides pseudo-elements and children with explicit visibility:visible.
                el.style.setProperty('opacity', '0', 'important');
              }
            }
            for (const el of [document.body, document.documentElement]) el.style.setProperty('background', 'transparent', 'important');
            // Frosted glass loses its blur in isolation, so give blurred header parts an almost opaque background.
            // No function definitions here: the transpiler would wrap them in a helper the browser cannot see.
            for (const el of document.querySelectorAll<HTMLElement>('[data-ac-video-header],[data-ac-video-header] *')) {
              for (let kind = 0; kind < 3; kind++) {
                const style = kind === 0 ? getComputedStyle(el) : getComputedStyle(el, kind === 1 ? '::before' : '::after');
                const plain = style.getPropertyValue('backdrop-filter'), webkit = style.getPropertyValue('-webkit-backdrop-filter');
                if ((plain === '' || plain === 'none') && (webkit === '' || webkit === 'none')) continue;
                const match = style.backgroundColor.match(/rgba?\(([^)]+)\)/);
                const parts = match ? match[1].split(',').map(part => parseFloat(part)) : null;
                const opaque = !parts || parts.length < 3 || (parts[3] ?? 1) === 0 ? 'rgba(255,255,255,0.92)' : `rgba(${parts[0]},${parts[1]},${parts[2]},0.92)`;
                if (!el.hasAttribute('data-ac-video-header-original-style')) {
                  el.setAttribute('data-ac-video-header-original-style', el.getAttribute('style') ?? '');
                  if (!el.hasAttribute('style')) el.setAttribute('data-ac-video-header-no-style', '');
                }
                if (kind === 0) el.style.setProperty('background-color', opaque, 'important');
                else if (kind === 1) { el.style.setProperty('--ac-video-frosted-before', opaque, 'important'); el.setAttribute('data-ac-video-frosted-before', ''); }
                else { el.style.setProperty('--ac-video-frosted-after', opaque, 'important'); el.setAttribute('data-ac-video-frosted-after', ''); }
              }
            }
          });
          // Keep layout and the header's own hidden menus, but remove every backdrop pixel from page content.
          const isolation = await page.addStyleTag({ content: '[data-ac-video-header-ancestor]::before,[data-ac-video-header-ancestor]::after{visibility:hidden!important}[data-ac-video-frosted-before]::before{background-color:var(--ac-video-frosted-before)!important}[data-ac-video-frosted-after]::after{background-color:var(--ac-video-frosted-after)!important}' });
          try { await page.screenshot({ path: capture.headerPath, clip: { x: 0, y: 0, width: 1920, height: headerHeight }, timeout: remaining(), omitBackground: true }); }
          finally { await isolation.evaluate(style => {
            style.parentNode?.removeChild(style);
            for (const el of document.querySelectorAll('[data-ac-video-header-original-style]')) {
              if (el.hasAttribute('data-ac-video-header-no-style')) el.removeAttribute('style');
              else el.setAttribute('style', el.getAttribute('data-ac-video-header-original-style')!);
              el.removeAttribute('data-ac-video-header-original-style'); el.removeAttribute('data-ac-video-header-no-style'); el.removeAttribute('data-ac-video-header-ancestor'); el.removeAttribute('data-ac-video-frosted-before'); el.removeAttribute('data-ac-video-frosted-after');
            }
          }); }
        }
        // Late shop overlays (timers, scroll triggers) appear after the first marking pass; mark them too, except the header.
        // shortcut: overlays are hidden, never accepted or closed; revisit if a shop blocks first paint until consent.
        const markOverlays = async (): Promise<void> => { await page.evaluate((overlayMarkers: string) => {
          const headerAncestors = new Set<Element>();
          for (const header of document.querySelectorAll('[data-ac-video-header]')) for (let node = header.parentElement; node; node = node.parentElement) headerAncestors.add(node);
          const fixedContext = new Set<Element>();
          const shadowHosts = new Map<ShadowRoot, Element>();
          const hostsWithMarks = new Set<Element>();
          const roots: { root: Document | ShadowRoot; inFixed: boolean; host: Element | null }[] = [{ root: document, inFixed: false, host: null }];
          for (let i = 0; i < roots.length; i++) {
            const { root, inFixed, host } = roots[i];
            for (const el of root.querySelectorAll<HTMLElement>('*')) {
              // Fixed parallax media inside the content (hero images) is page content, not an overlay.
              if (el.matches('img,svg,canvas,video') && el.closest('main,article,[role="main"]')) continue;
              const style = getComputedStyle(el);
              const ownFixed = style.position === 'fixed';
              const rect = el.getBoundingClientRect();
              // A fixed body/html is a modal scroll lock, not an overlay: content below it must stay visible.
              const parentFixed = el.parentElement !== null && el.parentElement !== document.body && el.parentElement !== document.documentElement && fixedContext.has(el.parentElement);
              // Fixed parallax heroes are content (same rule as the header pass above); their children inherit no fixed context either.
              const marker = ownFixed ? el.closest(overlayMarkers) : null;
              const fixedContent = ownFixed && rect.width >= innerWidth * .5 && rect.height > 220 && Number.isNaN(Number.parseInt(style.zIndex, 10)) && (marker === null || marker === document.body || marker === document.documentElement);
              const inFixedContext = inFixed || (ownFixed && !fixedContent) || parentFixed;
              if (inFixedContext) fixedContext.add(el);
              if (el.shadowRoot) { shadowHosts.set(el.shadowRoot, el); roots.push({ root: el.shadowRoot, inFixed: inFixedContext, host: el }); }
              if (el === document.documentElement || el === document.body || el.closest('[data-ac-video-header]') || headerAncestors.has(el)) continue;
              if (rect.width === 0 || rect.height === 0 || style.visibility !== 'visible' || Number(style.opacity) <= 0) continue;
              if (!fixedContent && (inFixedContext || ((style.position === 'absolute' || ownFixed) && Number.parseInt(style.zIndex, 10) >= 1000))) {
                el.setAttribute('data-ac-video-fixed', '');
                // Document CSS cannot reach into shadow roots, so hide marked shadow elements inline as well.
                if (host !== null) { el.style.setProperty('visibility', 'hidden', 'important'); hostsWithMarks.add(host); }
              }
            }
          }
          // A fixed host hides its whole shadow tree via the document rule, even at 0x0.
          for (const host of hostsWithMarks) {
            const el = host as HTMLElement;
            if (el.hasAttribute('data-ac-video-fixed') || el === document.documentElement || el === document.body || el.closest('[data-ac-video-header]') || headerAncestors.has(el)) continue;
            if (getComputedStyle(el).position !== 'fixed') continue;
            el.setAttribute('data-ac-video-fixed', '');
            const outer = shadowHosts.get(el.getRootNode() as ShadowRoot);
            if (outer !== undefined) { el.style.setProperty('visibility', 'hidden', 'important'); hostsWithMarks.add(outer); }
          }
          // Modal scroll locks and dimming only matter for the screenshot; the page is discarded afterwards.
          // Opacity and filter are set, not removed: removing an inline opacity falls back to a stylesheet fade-in (body{opacity:0}).
          for (const el of [document.documentElement, document.body]) {
            el.style.removeProperty('overflow'); el.style.removeProperty('overflow-x'); el.style.removeProperty('overflow-y');
            el.style.setProperty('filter', 'none', 'important');
            el.style.setProperty('opacity', '1', 'important');
          }
        }, OVERLAY_MARKERS); };
        await markOverlays();
        // Timed hint tooltips (Google Maps shows them unprompted and hides them seconds later) would
        // otherwise be captured mid-hint; role-less duplicates hide via the fixed rule below.
        // shortcut: light DOM only, duplicates of aria-label/title; revisit when a tooltip hides elsewhere.
        const markTooltipDupes = async (): Promise<void> => { await page.evaluate(() => {
          const names = new Set<string>();
          for (const el of document.querySelectorAll('button,[role="button"],a')) {
            for (const attr of ['aria-label', 'title']) {
              const name = el.getAttribute(attr)?.trim();
              if (name) names.add(name);
            }
          }
          if (!names.size) return;
          for (const el of document.querySelectorAll<HTMLElement>('[aria-hidden="true"]')) {
            if (el.closest('[data-ac-video-header]')) continue;
            const position = getComputedStyle(el).position;
            if (position !== 'absolute' && position !== 'fixed') continue;
            if (names.has((el.textContent ?? '').trim())) el.setAttribute('data-ac-video-fixed', '');
          }
        }); };
        await markTooltipDupes();
        // display:none also keeps the reveal pass from exposing hidden tooltips (zero rect skips them).
        await page.addStyleTag({ content: '[data-ac-video-fixed]{visibility:hidden!important}[role="tooltip"]{display:none!important;visibility:hidden!important}' });
        await page.evaluate(() => window.scrollTo({ left: 0, top: 0, behavior: 'instant' }));
        await page.waitForTimeout(Math.min(50, remaining()));
        // C1 half-loaded pages: hero sliders and lazy images paint seconds after load; let the first screen settle before the shot.
        // shortcut: CSS-background heroes and canvas/video first frames are not waited on; extend when a case shows it.
        // shortcut: spinners match loader/spinner/progressbar names only; broken images count as settled since they never paint.
        const firstScreenSettled = () => {
          for (const img of document.images) {
            if (img.closest('[data-ac-video-fixed]')) continue;
            const rect = img.getBoundingClientRect();
            if (rect.width === 0 || rect.height === 0 || rect.top >= innerHeight || rect.bottom <= 0) continue;
            const style = getComputedStyle(img);
            if (style.visibility !== 'visible' || Number(style.opacity) <= 0) continue;
            if (img.complete && img.naturalWidth === 0) continue;
            if (!img.complete || img.naturalWidth === 0) return false;
          }
          for (const el of document.querySelectorAll<HTMLElement>('[class*="spinner" i],[class*="loader" i],[id*="spinner" i],[id*="loader" i],[role="progressbar"]')) {
            if (el.closest('[data-ac-video-fixed]')) continue;
            const rect = el.getBoundingClientRect();
            if (rect.width === 0 || rect.height === 0 || rect.top >= innerHeight || rect.bottom <= 0) continue;
            const style = getComputedStyle(el);
            if (style.visibility !== 'visible' || Number(style.opacity) <= 0) continue;
            return false;
          }
          return true;
        };
        // A settled first screen only needs a short idle check; an unfinished one keeps the full wait.
        await settleWait(ms => page.waitForLoadState('networkidle', { timeout: ms }), await page.evaluate(firstScreenSettled) ? 800 : 2000);
        await settleWait(ms => page.waitForFunction(firstScreenSettled, null, { timeout: ms, polling: 250 }), 3000);
        // A failed theme stylesheet (error page instead of CSS) parses to zero rules; fail for retry instead of shipping an unstyled video.
        // shortcut: a dead side CSS on a styled page passes; an error page served as 200 text/css passes too.
        const styleOrigin = (() => { try { return new URL(page.url()).origin; } catch { return ''; } })();
        const failed = [...failedStyles].filter(link => { try { return new URL(link).origin === styleOrigin; } catch { return false; } });
        const unstyled = await page.evaluate((failedLinks: string[]) => {
          const failedUrls = new Set(failedLinks);
          let failedLink = false;
          for (const link of document.querySelectorAll('link[rel~="stylesheet"]')) {
            const el = link as HTMLLinkElement;
            if (el.disabled) continue;
            if (el.media && el.media !== 'all') {
              try { if (!matchMedia(el.media).matches) continue; } catch { continue; }
            }
            let rules = -1;
            try { rules = el.sheet?.cssRules.length ?? -1; } catch { continue; }
            if (rules <= 0 && failedUrls.has(el.href)) { failedLink = true; break; }
          }
          // Rule counts cannot tell them apart (espressa keeps 250+ working side rules); only a body at browser-default margins is really unstyled.
          if (!failedLink) return false;
          const body = getComputedStyle(document.body);
          return body.marginTop === '8px' && body.marginRight === '8px' && body.marginBottom === '8px' && body.marginLeft === '8px';
        }, failed);
        if (unstyled) throw new RenderError('website_unreachable', { stage: 'capture', detail: 'stylesheet_empty' });
        // Reveal runs after the settle: late-activating slides (aria-hidden removed post-load) are revealed too.
        await page.evaluate(() => {
          const excluded = 'nav,header,dialog,[role="navigation"],[role="banner"],[role="dialog"],[role="alertdialog"],[role="menu"],[role="menubar"],[aria-modal="true"],[aria-hidden="true"],[hidden],[popover],details:not([open]),[id*="cookie" i],[class*="cookie" i],[id*="consent" i],[class*="consent" i],#usercentrics-root,#usercentrics-cmp-ui';
          const blocked = new Set<Element>(), transparent = new Set<Element>(), reveal: HTMLElement[] = [];
          // Sized visible media the veil check below protects: a veil over bare layout (carousel first panel) reveals as before.
          const mediaRects: { left: number; top: number; right: number; bottom: number }[] = [];
          for (const item of document.querySelectorAll('img,svg,canvas,video,picture')) {
            const frame = item.getBoundingClientRect();
            if (frame.width <= 0 || frame.height <= 0) continue;
            const frameStyle = getComputedStyle(item);
            if (frameStyle.visibility !== 'visible' || Number(frameStyle.opacity) <= 0.02) continue;
            mediaRects.push({ left: frame.left, top: frame.top, right: frame.right, bottom: frame.bottom });
          }
          for (const el of document.querySelectorAll<HTMLElement>('body *')) {
            const style = getComputedStyle(el), rect = el.getBoundingClientRect();
            // Scroll-reveal themes (Shopify Dawn) rest at opacity 0.01; the animation freeze above leaves them there.
            const zeroOpacity = Number(style.opacity) <= 0.02;
            if (zeroOpacity || transparent.has(el.parentElement!)) transparent.add(el);
            // shortcut: freeze overlapping absolute slide groups on their visible or first state; refine for other carousel layouts.
            let inactivePanel = zeroOpacity && style.position === 'absolute' && style.pointerEvents === 'none';
            if (inactivePanel) {
              const panels = [...el.parentElement!.children].filter(sibling => {
                const rect = sibling.getBoundingClientRect();
                return getComputedStyle(sibling).position === 'absolute' && rect.width > 0 && rect.height > 0;
              });
              inactivePanel = panels.length < 2 || panels[0] !== el || panels.some(panel => Number(getComputedStyle(panel).opacity) > 0);
            }
            // Overlays marked for hiding (including late absolute ones) must never be revealed.
            if (blocked.has(el.parentElement!) || el.hasAttribute('data-ac-video-fixed') || el.matches(excluded) || ['fixed', 'sticky'].includes(style.position) || inactivePanel) {
              // Preserve invisibility inherited from a reveal parent that will become visible below; own fading elements keep theirs so slider fades still complete.
              if (!blocked.has(el.parentElement!)) {
                if (transparent.has(el) && Number(style.opacity) > 0.02) el.style.setProperty('opacity', '0', 'important');
                if (style.visibility !== 'visible') el.style.setProperty('visibility', 'hidden', 'important');
              }
              blocked.add(el); continue;
            }
            if (rect.width <= 0 || rect.height <= 0) continue;
            // Wider-than-viewport strips are slider tracks, never off-canvas panels; resetting their transform parks the slider mid-way.
            const movedOffscreen = style.transform !== 'none' && rect.width <= innerWidth && (rect.right <= 0 || rect.left >= innerWidth || rect.bottom + scrollY <= 0);
            if (zeroOpacity || style.visibility !== 'visible' || movedOffscreen) {
              // A contentless white veil (slider overlay link) would cover real content with opaque white; a contentless
              // dark veil over a painted image (theme dim layer) would cover it with black. Over bare layout (carousel
              // first panel) and transparent ones reveal as before.
              // Hidden slider sources (zero-size images) are not content; title is metadata (Nivo stores captions there), not rendered content.
              const bg = style.backgroundColor.match(/rgba?\(([^)]+)\)/);
              const bgParts = bg ? bg[1].split(',').map(part => parseFloat(part)) : [];
              const whiteVeil = bgParts.length >= 3 && (bgParts[3] ?? 1) >= 1 && (0.2126 * bgParts[0] + 0.7152 * bgParts[1] + 0.0722 * bgParts[2]) > 127;
              const opaque = bgParts.length >= 3 && (bgParts[3] ?? 1) >= 1;
              const coversMedia = opaque && mediaRects.some(frame => rect.left < frame.right && rect.right > frame.left && rect.top < frame.bottom && rect.bottom > frame.top);
              const media = el.matches('img,svg,canvas,video,picture') || style.backgroundImage !== 'none' || [...el.querySelectorAll('img,svg,canvas,video,picture')].some(m => { const r = m.getBoundingClientRect(); return r.width > 0 && r.height > 0; });
              if (!(el.textContent || '').trim() && !el.getAttribute('aria-label') && !media && (whiteVeil || coversMedia)) continue;
              // Contents of a transformed carrier (slider slides) follow its reset; resetting them too garbles the layout.
              if (movedOffscreen && !zeroOpacity && style.visibility === 'visible') {
                let carried = false;
                for (let node = el.parentElement; node; node = node.parentElement) {
                  if (getComputedStyle(node).transform !== 'none') { carried = true; break; }
                }
                if (carried) continue;
              }
              reveal.push(el);
            }
          }
          for (const el of reveal) {
            el.style.setProperty('opacity', '1', 'important');
            el.style.setProperty('visibility', 'visible', 'important');
            el.style.setProperty('transform', 'none', 'important');
          }
        });
        await settleWait(ms => page.waitForTimeout(ms), 300);
        const height = await page.evaluate(() => Math.max(1080, Math.min(8000, Math.max(document.documentElement.scrollHeight, document.body.scrollHeight))));
        // Timer popups and hint tooltips can arrive during the settle waits; mark them again right before each shot.
        const takeScreenshot = async (file = output) => { await markOverlays(); await markTooltipDupes(); return page.screenshot({ path: file, fullPage: true, clip: { x: 0, y: 0, width: 1920, height }, timeout: remaining() }); };
        // A single-color first screen must never become a finished video; unreadable probe values count as OK.
        const singleColor = async (file = output): Promise<boolean> => {
          const stats = await mediaCommand([...FFMPEG, '-i', file, '-vf', 'crop=1920:1080:0:0,scale=256:-1,signalstats,metadata=print:file=-', '-f', 'null', '-']).catch(() => '');
          const ymin = Number(/YMIN=([0-9.]+)/.exec(stats)?.[1]), ymax = Number(/YMAX=([0-9.]+)/.exec(stats)?.[1]);
          return Number.isFinite(ymin) && Number.isFinite(ymax) && ymax - ymin <= 12;
        };
        await takeScreenshot();
        // A largely empty first screen (single-color or nearly empty) gets exactly one second attempt; the better shot wins.
        const firstSingle = await singleColor(), firstShare = await mainColorShare(output);
        const rank = (single: boolean, share: number | undefined): number => single ? 2 : share !== undefined && share >= NEAR_EMPTY_MAIN_COLOR_SHARE ? 1 : 0;
        if (rank(firstSingle, firstShare) > 0) {
          const wait = (() => { try { return Math.min(3000, remaining()); } catch { return 0; } })();
          if (wait > 0) await page.waitForTimeout(wait);
          const retry = output + '.retry.png';
          await takeScreenshot(retry);
          let single = firstSingle, share = firstShare;
          try {
            const secondSingle = await singleColor(retry), secondShare = await mainColorShare(retry);
            if (rank(secondSingle, secondShare) < rank(firstSingle, firstShare)) {
              await rename(retry, output);
              single = secondSingle; share = secondShare;
            }
          } finally {
            await rm(retry, { force: true });
          }
          if (single) throw new RenderError('website_blank', { stage: 'capture', detail: 'single_color' });
          if (share !== undefined && share >= NEAR_EMPTY_MAIN_COLOR_SHARE) throw new RenderError('website_blank', { stage: 'capture', detail: 'near_empty' });
        }
        // A solid footer would scroll into emptiness; end the capture at the last content row plus a margin.
        await (async () => {
          const rowsFile = output + '.rows.bin', cropped = output + '.trim.png';
          try {
            await mediaCommand([...FFMPEG, '-i', output, '-vf', 'scale=64:ih:flags=area,format=gray', '-f', 'rawvideo', rowsFile]);
            const rows = await readFile(rowsFile), width = 64, full = Math.floor(rows.length / width);
            let last = -1;
            for (let y = 0; y < full; y++) {
              let min = 255, max = 0;
              for (let x = 0; x < width; x++) { const value = rows[y * width + x]; if (value < min) min = value; if (value > max) max = value; }
              if (max - min > 4) last = y;
            }
            const trimmed = Math.max(1080, Math.min(full, last + 81 + ((last + 81) & 1)));
            if (trimmed < full) {
              await mediaCommand([...FFMPEG, '-i', output, '-vf', `crop=iw:${trimmed}:0:0`, cropped]);
              await rename(cropped, output);
            }
          } finally {
            await rm(rowsFile, { force: true }); await rm(cropped, { force: true });
          }
        })().catch(() => {});
        capture.recordedAt = new Date().toISOString();
        await writeFile(output + '.capture.json', JSON.stringify({ ...(capture.headerHeight ? { headerHeight: capture.headerHeight } : {}), ...(capture.fallback ? { fallback: capture.fallback, fallbackHost: capture.fallbackHost } : {}), recordedAt: capture.recordedAt }));
        if (capture.fallback) console.log(JSON.stringify({ event: 'website_fallback_http', fromHost: new URL(url).hostname, toHost: capture.fallbackHost }));
        return capture;
        })(), expired]);
      } finally { clearTimeout(timer!); await context.close().catch(() => {}); }
    }).catch(error => { throw error instanceof RenderError ? error : new RenderError('render_failed', { stage: 'capture', detail: error instanceof Error ? error.message : String(error) }); });
  }
  async close(): Promise<void> {
    if (this.browser) await (await this.browser).close();
    const proxy = this.proxy;
    this.proxy = undefined;
    if (proxy) {
      proxy.server.closeAllConnections();
      await new Promise<void>(resolve => proxy.server.close(() => resolve()));
    }
  }
}

export function segmentFrames(start: number, end: number, fps: number): number { return Math.round(end * fps) - Math.round(start * fps); }

async function settle(tasks: Promise<unknown>[]): Promise<void> {
  const results = await Promise.allSettled(tasks), failure = results.find(result => result.status === 'rejected');
  if (failure?.status === 'rejected') throw failure.reason;
}

export function scrollExpression(page: Campaign['pages'][number], duration: number): string {
  if (page.scroll === undefined) return `(ih-oh)*min(t/${duration},1)`;
  return `max(0,min(ih-oh,${page.scroll.map(([start, end, delta]) => {
    const progress = `min(1,max(0,(t-${start})/${end - start}))`;
    return `${delta}*(${progress})*(${progress})*(3-2*(${progress}))`;
  }).join('+') || '0'}))`;
}

export function bubbleMaskFilter(diameter: number): string {
  // Two output pixels interpolate alpha at the circumference instead of a binary staircase.
  return `nullsrc=size=${diameter}x${diameter},format=gray,geq=lum='255*clip((${diameter}/2-sqrt((X-(W-1)/2)^2+(Y-(H-1)/2)^2))/2,0,1)'`;
}

export function segmentArguments(campaign: Campaign, pageIndex: number, background: string, base: string, mask: string, output: string, header?: ScreenshotCapture): string[] {
  const page = campaign.pages[pageIndex], { width, height, fps } = campaign.output;
  const frames = segmentFrames(page.start, page.end, fps), duration = frames / fps;
  const diameter = Math.max(2, 2 * Math.round(width * campaign.bubble.diameterPct / 200));
  const margin = Math.round(width * campaign.bubble.marginPct / 100);
  const left = campaign.bubble.corner.endsWith('left'), top = campaign.bubble.corner.startsWith('top');
  const fixed = header?.headerPath ? `[3:v]scale=${width}:-1,format=rgba[header];[background][header]overlay=0:0[bg]` : '[background]null[bg]';
  const shadow = (campaign.bubble.shadowBlurPx || 0) > 0 && (campaign.bubble.shadowOpacity ?? .25) > 0;
  const padding = Math.ceil((campaign.bubble.shadowBlurPx || 0) * 3), shadowSize = diameter + padding * 2;
  const shadowGraph = shadow ? `[2:v]split[alpha][rawshadow];[rawshadow]pad=${shadowSize}:${shadowSize}:${padding}:${padding}:color=black,gblur=sigma=${campaign.bubble.shadowBlurPx}[shadowalpha];color=black:size=${shadowSize}x${shadowSize}:r=${fps},format=rgba[black];[black][shadowalpha]alphamerge,colorchannelmixer=aa=${campaign.bubble.shadowOpacity ?? .25}[shadow];[bg][shadow]overlay=x=${left ? margin - padding : `W-w-${margin - padding}`}:y=${top ? margin - padding : `H-h-${margin - padding}`}[canvas]` : '[2:v]null[alpha];[bg]null[canvas]';
  const still = `[0:v]scale=${width}:-2,pad=${width}:max(ih\\,${height}):0:0:color=white,format=yuv420p,loop=loop=-1:size=1:start=0,setpts=N/(${fps}*TB),crop=${width}:${height}:0:'${scrollExpression(page, duration)}'[background]`;
  const clip = `[0:v]scale=${width}:${height}:force_original_aspect_ratio=increase:flags=lanczos,crop=${width}:${height},setsar=1,fps=${fps},format=yuv420p,tpad=stop_mode=clone:stop_duration=${duration},trim=end=${duration},setpts=N/(${fps}*TB)[background]`;
  const graph = `${page.type === 'video' ? clip : still};${fixed};[1:v]setpts=PTS-STARTPTS,scale=${diameter}:${diameter}:force_original_aspect_ratio=increase,crop=${diameter}:${diameter}[small];${shadowGraph};[small][alpha]alphamerge,format=yuva420p[cam];[canvas][cam]overlay=x=${left ? margin : `W-w-${margin}`}:y=${top ? margin : `H-h-${margin}`}:format=yuv420:shortest=1[v]`;
  return [...FFMPEG, '-threads', '2', ...(page.type === 'video' ? [] : ['-framerate', String(fps)]), '-i', background, '-ss', String(page.start), '-threads', '2', '-i', base, '-i', mask, ...(header?.headerPath ? ['-i', header.headerPath] : []), '-filter_complex_threads', '2', '-filter_complex', graph, '-map', '[v]', '-an', '-frames:v', String(frames), '-r', String(fps), '-fps_mode', 'cfr', '-c:v', 'h264_videotoolbox', '-allow_sw', '0', '-b:v', `${campaign.output.videoBitrateKbps ?? 4500}k`, '-pix_fmt', 'yuv420p', '-profile:v', 'high', '-level:v', '4.1', '-g', String(fps * 2), '-bf', '0', '-force_key_frames', '0', '-video_track_timescale', '90000', '-movflags', '+faststart', output];
}

export async function validateRender(file: string, campaign: Campaign, durationSec: number): Promise<any> {
  const info = await probe(file, 'validate'), video = info.streams.filter((s: any) => s.codec_type === 'video'), audio = info.streams.filter((s: any) => s.codec_type === 'audio');
  const expected = Math.round(durationSec * campaign.output.fps);
  if (video.length !== 1 || audio.length !== 1 || video[0].codec_name !== 'h264' || audio[0].codec_name !== 'aac' || video[0].width !== campaign.output.width || video[0].height !== campaign.output.height || Number(video[0].nb_frames) !== expected || video[0].r_frame_rate !== `${campaign.output.fps}/1` || Math.abs(Number(info.format.duration) - durationSec) > 0.1 || Math.abs(Number(audio[0].duration) - durationSec) > 0.1) throw new RenderError('render_validation_failed', { stage: 'validate', detail: 'format' });
  const packets = JSON.parse(await mediaCommand(['-v', 'error', '-select_streams', 'v:0', '-show_packets', '-show_entries', 'packet=pts_time,flags', '-of', 'json', file], 'ffprobe', 'validate')).packets;
  const times = packets.map((packet: any) => Number(packet.pts_time)).sort((a: number, b: number) => a - b);
  if (times.length !== expected || times.some((value: number, index: number) => Math.abs(value - index / campaign.output.fps) > 0.001)) throw new RenderError('render_frame_gap', { stage: 'validate', detail: times.length !== expected ? `packets_${times.length}/${expected}` : 'timestamps' });
  for (const page of campaign.pages) {
    const start = Math.round(page.start * campaign.output.fps) / campaign.output.fps;
    if (!packets.some((packet: any) => Math.abs(Number(packet.pts_time) - start) < 0.001 && packet.flags.includes('K'))) throw new RenderError('segment_missing_idr', { stage: 'validate', detail: `start_${start}` });
  }
  const audioPackets = JSON.parse(await mediaCommand(['-v', 'error', '-select_streams', 'a:0', '-show_packets', '-show_entries', 'packet=pts_time,duration_time', '-of', 'json', file], 'ffprobe', 'validate')).packets;
  if (audioPackets.some((packet: any, index: number) => index > 0 && Math.abs(Number(packet.pts_time) - Number(audioPackets[index - 1].pts_time) - Number(audioPackets[index - 1].duration_time)) > 0.001)) throw new RenderError('render_audio_gap', { stage: 'validate', detail: 'timestamps' });
  return info;
}

export interface RenderResult { path: string; durationSec: number; elapsedSec: number; captureSec: number; encodeSec: number; cacheKey: string; backgroundRecordedAt: string }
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
      await mediaCommand([...FFMPEG, '-f', 'lavfi', '-i', bubbleMaskFilter(diameter), '-frames:v', '1', '-update', '1', path.join(cache, 'mask.png')], 'ffmpeg', 'encode');
      await mediaCommand([...FFMPEG, '-i', base, '-vn', '-c:a', 'aac', '-b:a', '128k', path.join(cache, 'audio.m4a')], 'ffmpeg', 'encode');
      const captures = new Map<string, Promise<ScreenshotCapture>>();
      const recordedTimes: string[] = [], imageTimes: string[] = [];
      await settle(campaign.pages.map(async (page, index) => {
        if (page.type === 'website') return;
        let background: string, capture: ScreenshotCapture | undefined;
        if (page.type === 'image') { background = await localAsset(dir, page.src); imageTimes.push((await stat(background)).mtime.toISOString()); if (page.header !== undefined) capture = { path: background, headerPath: await localAsset(dir, page.header) }; }
        else if (page.type === 'video') { background = await localAsset(dir, page.src); imageTimes.push((await stat(background)).mtime.toISOString()); }
        else {
          if (!captures.has(page.url)) captures.set(page.url, (async () => {
            const screenshot = path.join(cache, `fixed-${index}.png`); return await this.screenshots.capture(page.url, screenshot);
          })());
          capture = await captures.get(page.url)!; background = capture.path;
          recordedTimes.push(capture.recordedAt!);
        }
        await this.encoders.run(() => mediaCommand(segmentArguments(campaign, index, background, base, path.join(cache, 'mask.png'), path.join(cache, `segment-${index}.mp4`), capture), 'ffmpeg', 'encode'));
      }));
      await writeFile(path.join(cache, 'ready.json'), JSON.stringify({ key, backgroundRecordedAt: recordedTimes.sort().at(-1) ?? null, imageSavedAt: imageTimes.sort().at(-1) ?? null }));
      return cache;
    })();
    this.preparing.set(key, preparing);
    try { return await preparing; } catch (error) { this.preparing.delete(key); throw error; }
  }
  async render(options: { campaignDir: string; variables: Record<string, unknown>; outputPath?: string; screenshots?: Record<string, string> }): Promise<RenderResult> {
    const started = performance.now(), { campaign, durationSec, dir } = await loadCampaign(options.campaignDir);
    const key = await campaignCacheKey(campaign, dir), cache = await this.prepare(campaign, dir, key);
    const cacheMetadata = JSON.parse(await readFile(path.join(cache, 'ready.json'), 'utf8'));
    const recordedTimes: string[] = cacheMetadata.backgroundRecordedAt ? [cacheMetadata.backgroundRecordedAt] : [];
    const runDir = path.join(this.dataDir, 'renders', `${Date.now()}-${createHash('sha256').update(JSON.stringify(options.variables)).update(String(Math.random())).digest('hex').slice(0, 12)}`);
    ensureDataDirectory(runDir);
    const output = options.outputPath ? path.resolve(options.outputPath) : path.join(runDir, 'video.mp4');
    if (!output.startsWith(this.dataDir + path.sep)) throw new Error('Render output must be inside DATA_DIR');
    ensureDataDirectory(path.dirname(output));
    let completed = false;
    // Per-video sums; fixed segments reused from the render cache keep their earlier build cost.
    let captureMs = 0, encodeMs = 0;
    try {
    const captures = new Map<string, Promise<ScreenshotCapture>>(), segments: string[] = [];
    await settle(campaign.pages.map(async (page, index) => {
      if (page.type !== 'website') { segments[index] = path.join(cache, `segment-${index}.mp4`); return; }
      const url = options.variables[page.variable];
      if (typeof url !== 'string' || !safeHttpUrl(url)) throw new RenderError('website_unreachable', { stage: 'capture', detail: 'invalid_variable' });
      if (!captures.has(url)) captures.set(url, (async () => {
        const captureStart = performance.now();
        try {
        const frozen = options.screenshots?.[url];
        if (frozen) {
          const file = await realpath(frozen);
          if (!file.startsWith(this.dataDir + path.sep) || !(await stat(file)).isFile()) throw new Error('Frozen screenshots must be inside DATA_DIR');
          // shortcut: frozen screenshots without capture metadata use file completion time; supply recordedAt when a source preserves capture metadata.
          const capture: ScreenshotCapture = { path: file, recordedAt: (await stat(file)).mtime.toISOString() };
          try {
            const meta = JSON.parse(await readFile(file + '.capture.json', 'utf8'));
            if (meta.recordedAt !== undefined) {
              if (typeof meta.recordedAt !== 'string' || !Number.isFinite(Date.parse(meta.recordedAt))) throw new Error('Invalid frozen capture time');
              capture.recordedAt = meta.recordedAt;
            }
            if (meta.headerHeight !== undefined) {
              const header = await realpath(file + '.header.png');
              if (!header.startsWith(this.dataDir + path.sep) || !Number.isFinite(meta.headerHeight) || meta.headerHeight <= 0 || meta.headerHeight > 220) throw new Error('Invalid frozen header');
              capture.headerPath = header; capture.headerHeight = meta.headerHeight;
            }
          } catch (error: any) { if (error.code !== 'ENOENT') throw error; }
          return capture;
        }
        const screenshot = path.join(runDir, `website-${index}.png`); return await this.screenshots.capture(url, screenshot);
        } finally { captureMs += performance.now() - captureStart; }
      })());
      const capture = await captures.get(url)!, background = capture.path;
      recordedTimes.push(capture.recordedAt!);
      segments[index] = path.join(runDir, `segment-${index}.mp4`);
      const base = await localAsset(dir, campaign.baseVideo);
      const encodeStart = performance.now();
      await this.encoders.run(() => mediaCommand(segmentArguments(campaign, index, background, base, path.join(cache, 'mask.png'), segments[index], capture), 'ffmpeg', 'encode'));
      encodeMs += performance.now() - encodeStart;
    }));
    const list = path.join(runDir, 'concat.txt');
    await writeFile(list, segments.map(segment => `file '${segment.replaceAll("'", "'\\''")}'`).join('\n'));
    const partial = output + '.partial.mp4';
    const assemblyStart = performance.now();
    await mediaCommand([...FFMPEG, '-f', 'concat', '-safe', '0', '-i', list, '-i', path.join(cache, 'audio.m4a'), '-map', '0:v:0', '-map', '1:a:0', '-c', 'copy', '-t', String(durationSec), '-movflags', '+faststart', partial], 'ffmpeg', 'encode');
    await validateRender(partial, campaign, durationSec);
    encodeMs += performance.now() - assemblyStart;
    await rename(partial, output);
    completed = true;
    // Image-only campaigns have no website recording; preserve the saved background's time.
    return { path: output, durationSec, elapsedSec: (performance.now() - started) / 1000, captureSec: captureMs / 1000, encodeSec: encodeMs / 1000, cacheKey: key, backgroundRecordedAt: recordedTimes.sort().at(-1) ?? cacheMetadata.imageSavedAt };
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

export async function renderCampaign(options: { campaignDir: string; variables: Record<string, unknown>; dataDir?: string; outputPath?: string; screenshots?: Record<string, string> }): Promise<RenderResult> {
  const renderer = new LocalRenderer(await dataDirectory(options.dataDir));
  try { return await renderer.render(options); } finally { await renderer.close(); }
}
