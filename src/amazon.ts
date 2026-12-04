import { mkdir, readFile, rename, rm, stat, utimes, writeFile } from 'node:fs/promises';
import path from 'node:path';
import type { Page } from 'playwright';
import { ensureDataDirectory } from './model.js';

export function isAmazonHost(hostname: string): boolean {
  // Real amazon store endings only (amazon.de, amazon.com, amazon.co.uk, amazon.com.tr).
  // shortcut: unassigned two-letter endings match too (amazon.zz), tighten if a lookalike is abused.
  return /^(?:.+\.)?amazon\.(?:(?:co|com)\.)?[a-z]{2,}$/.test(hostname.toLowerCase().replace(/\.+$/, ''));
}

export function amazonStatusReason(hostname: string, status: number | undefined): string | undefined {
  if (!isAmazonHost(hostname)) return undefined;
  return status === 503 || status === 429 ? `amazon_http_${status}` : undefined;
}

export async function amazonPageReason(page: Page): Promise<string | undefined> {
  // No function definitions here: the transpiler would wrap them in a helper the browser cannot see.
  return await page.evaluate((): string | undefined => {
    if (document.querySelector('form[action*="validateCaptcha"]')) return 'amazon_captcha';
    const terms = ['robot check', 'tut uns leid', 'sorry'];
    const title = document.title.toLowerCase();
    for (const term of terms) if (title.includes(term)) return 'amazon_sorry';
    const headings = document.querySelectorAll('h1');
    for (let i = 0; i < headings.length; i++) {
      const text = (headings[i].textContent ?? '').toLowerCase();
      for (const term of terms) if (text.includes(term)) return 'amazon_sorry';
    }
    // Real product pages mention sorry texts in hidden reviews, so only short pages count here.
    const body = document.body?.innerText ?? '';
    if (body.length < 3000) {
      const text = body.toLowerCase();
      for (const term of terms) if (text.includes(term)) return 'amazon_sorry';
    }
    return undefined;
  });
}

export async function amazonBlockReason(hostname: string, status: number | undefined, page: Page): Promise<string | undefined> {
  return amazonStatusReason(hostname, status) ?? (isAmazonHost(hostname) ? await amazonPageReason(page) : undefined);
}

export function amazonMinIntervalMs(): number {
  const raw = process.env.AMAZON_MIN_INTERVAL_MS;
  if (raw === undefined || raw === '') return 60_000;
  const value = Number(raw);
  return Number.isSafeInteger(value) && value >= 0 ? value : 60_000;
}

const LOCK_STALE_MS = 30_000;
const sleep = (ms: number) => new Promise<void>(resolve => setTimeout(resolve, ms));

// mkdir is atomic across processes; a lock older than 30 s belongs to a crashed process.
// The holder refreshes the lock while waiting out its slot, so long waits are never taken over.
async function withAmazonLock<T>(locksDir: string, task: () => Promise<T>): Promise<T> {
  ensureDataDirectory(locksDir);
  const lock = path.join(locksDir, 'amazon-navigation.lock');
  for (;;) {
    try { await mkdir(lock); break; }
    catch (error: any) {
      if (error?.code !== 'EEXIST') throw error;
      try {
        if (Date.now() - (await stat(lock)).mtimeMs <= LOCK_STALE_MS) { await sleep(50); continue; }
      } catch { continue; }
      // Move a stale lock aside atomically; losers get ENOENT and retry instead of deleting a fresh lock.
      const stale = `${lock}.stale-${process.pid}-${Date.now()}-${Math.random().toString(36).slice(2)}`;
      try { await rename(lock, stale); }
      catch { continue; }
      await rm(stale, { recursive: true, force: true });
    }
  }
  const mine = (await stat(lock)).ino;
  const beat = setInterval(() => { const now = new Date(); utimes(lock, now, now).catch(() => {}); }, 5000);
  beat.unref?.();
  try { return await task(); }
  finally {
    clearInterval(beat);
    // Only remove the lock when it is still ours; a stale takeover may have replaced it meanwhile.
    try { if ((await stat(lock)).ino === mine) await rm(lock, { recursive: true, force: true }); }
    catch {}
  }
}

// Serializes amazon navigations across all processes sharing this data directory: the holder
// waits out its slot under the lock, so two processes never start inside the same interval.
// shortcut: Air und Pro zählen getrennt (je 60/h), verbessern, wenn Amazon trotz Drossel sperrt.
// shortcut: locks live under DATA_DIR/locks, so only processes with the same DATA_DIR share slots; use a shared lock dir when workers split DATA_DIR.
export async function acquireAmazonSlot(dataDir: string, intervalMs = amazonMinIntervalMs()): Promise<void> {
  const locksDir = path.join(ensureDataDirectory(dataDir), 'locks');
  const stampFile = path.join(locksDir, 'amazon-last-navigation');
  await withAmazonLock(locksDir, async () => {
    let last = 0;
    try {
      const raw = Number(await readFile(stampFile, 'utf8'));
      if (Number.isFinite(raw) && raw > 0) last = raw;
    } catch {}
    const slot = Math.max(Date.now(), last + intervalMs);
    while (Date.now() < slot) await sleep(slot - Date.now());
    // Stamp the actual release time, not the planned slot: timer lag would otherwise shrink the next gap.
    const tmp = `${stampFile}.tmp-${process.pid}`;
    await writeFile(tmp, String(Date.now()));
    await rename(tmp, stampFile);
  });
}
