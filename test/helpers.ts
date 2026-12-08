import { execFileSync } from 'node:child_process';
import { mkdirSync, mkdtempSync, readdirSync, statSync } from 'node:fs';
import os from 'node:os';
import { join } from 'node:path';
import { chromium } from 'playwright';
import { DEFAULT_DATA_DIR, type Campaign } from '../src/model.js';
export function testDir(prefix: string): string {
  const root = join(DEFAULT_DATA_DIR, 'tests'); mkdirSync(root, { recursive: true }); return mkdtempSync(join(root, `${prefix}-`));
}
// SSRF-Test-Ausnahme (Befund 7uqq): Fixture-Server auf 127.0.0.1 brauchen sie; jede
// Testdatei läuft im eigenen Prozess, daher genügt ein Aufruf auf Modulebene. Nur für Tests.
export function allowPrivateWebsites(): void {
  process.env.ALLOW_PRIVATE_WEBSITES = '1';
}
const available: Record<string, boolean | undefined> = {};
function haveBinary(binary: string): boolean {
  return available[binary] ??= (() => { try { execFileSync(binary, ['-version'], { stdio: 'ignore' }); return true; } catch { return false; } })();
}
function haveEncoder(): boolean {
  return available.h264_videotoolbox ??= (() => { try { return execFileSync('ffmpeg', ['-hide_banner', '-encoders'], { encoding: 'utf8' }).includes('h264_videotoolbox'); } catch { return false; } })();
}
function haveChromium(): boolean {
  return available.chromium ??= (() => {
    if (process.env.CHROMIUM_EXECUTABLE) { try { statSync(process.env.CHROMIUM_EXECUTABLE); return true; } catch { return false; } }
    try { statSync(chromium.executablePath()); return true; } catch {}
    if (process.platform === 'darwin') {
      try {
        const cache = join(os.homedir(), 'Library/Caches/ms-playwright');
        for (const name of readdirSync(cache)) {
          if (!/^chromium_headless_shell-\d+$/.test(name)) continue;
          try { statSync(join(cache, name, `chrome-headless-shell-mac-${process.arch === 'arm64' ? 'arm64' : 'x64'}`, 'chrome-headless-shell')); return true; } catch {}
        }
      } catch {}
    }
    return false;
  })();
}
export function requireEnv(t: { skip(message?: string): void }, ...needs: ('ffmpeg' | 'ffprobe' | 'chromium' | 'h264_videotoolbox')[]): boolean {
  for (const need of needs) {
    const ok = need === 'chromium' ? haveChromium() : need === 'h264_videotoolbox' ? haveEncoder() : haveBinary(need);
    if (!ok) { t.skip(`${need} fehlt`); return false; }
  }
  return true;
}
export function campaignFixture(overrides: Partial<Campaign> = {}): Campaign {
  return { id: 'tciwZz9Kl8bSS12tOOFkg', name: 'Offline fixture', baseVideo: 'base.mp4', output: { width: 1920, height: 1080, fps: 30 },
    bubble: { corner: 'bottom-right', diameterPct: 30, marginPct: 4 }, pages: [
      { type: 'website', start: 0, end: 4, variable: 'website_0', label: 'Page 1: Company Website' },
      { type: 'image', start: 4, end: 8, src: 'page2.png' },
      { type: 'website', start: 8, end: 12, variable: 'website_4', label: 'Page 5: Company Website' }],
    leadSchemaMapping: { website: 'capture_url', originalUid: 'originalUid' },
    landing: { title: 'Video für {{first_name}}', text: 'Hallo {{company_name}}', ctaLabel: 'Termin buchen', ctaUrl: 'https://example.invalid/book', brandColor: '#111827', imprintUrl: 'https://example.invalid/impressum', privacyUrl: 'https://example.invalid/datenschutz' }, ...overrides };
}
