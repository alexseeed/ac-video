#!/usr/bin/env node
// Löscht Pitchlane-Videos aus einem eigenen Chrome-Tab mit der Dashboard-Sitzung.
// Ablauf: queue-export per ssh holen, eigenen Tab öffnen, auf Pitchlane-Origin +
// readyState warten, jedes Video einzeln per DELETE /api/videos/<id> löschen
// (Token bleibt in der Seite), Tab schließen, Ergebnisse per queue-report
// melden. Nur Runtime.evaluate, kein Fetch.enable (crasht Chrome 155+).
// Nie DELETE /api/campaigns/<id>/videos.
import { execFile } from 'node:child_process';
import { readFile as fsRead, writeFile as fsWrite, mkdir as fsMkdir } from 'node:fs/promises';
import os from 'node:os';
import path from 'node:path';

export const ID_RE = /^[A-Za-z0-9_-]{10,40}$/;
const CAMPAIGNS_URL = 'https://app.pitchlane.com/campaigns';
const READY_ORIGIN = 'https://app.pitchlane.com';
const DELETE_GAP_MS = 250;
const LOGIN_CHECK_GAP_MS = 24 * 3600 * 1000;
const defaultFs = { readFile: fsRead, writeFile: fsWrite, mkdir: fsMkdir };
const defaultLoginStatePath = () => path.join(os.homedir(), 'ac-video-worker/data/abmahner-pitchlane-login.json');

function defaultExec(argv, { input } = {}) {
  return new Promise((resolve) => {
    const child = execFile(argv[0], argv.slice(1), (error, stdout, stderr) => {
      resolve({ stdout: stdout ?? '', stderr: stderr ?? '', code: error ? (error.code ?? 1) : 0 });
    });
    if (input) child.stdin.write(input);
    child.stdin.end();
  });
}

function deleteExpression(videos) {
  return `(async () => {
  const key = Object.keys(localStorage).find((k) => k.includes('auth0spajs') && k.includes('dashboard'));
  let token = null;
  try { token = key ? JSON.parse(localStorage.getItem(key)).body.access_token : null; } catch { token = null; }
  if (!token) return JSON.stringify({ error: 'not-logged-in' });
  const out = [];
  for (const id of ${JSON.stringify(videos)}) {
    const res = await fetch('/api/videos/' + id, { method: 'DELETE', headers: { Authorization: 'Bearer ' + token } });
    out.push({ video: id, status: res.status, body: (await res.text()).slice(0, 120) });
    await new Promise((r) => setTimeout(r, ${DELETE_GAP_MS}));
  }
  return JSON.stringify({ results: out });
})()`;
}

const READY_EXPR = `JSON.stringify({ origin: location.origin, ready: document.readyState })`;

// Meldet nur, ob ein Dashboard-Token da und gültig ist; das Token selbst nie.
// Dazu Origin und Passwortfeld, um eine sichtbare Anmeldeseite zu erkennen.
const LOGIN_EXPR = `(() => {
  const key = Object.keys(localStorage).find((k) => k.includes('auth0spajs') && k.includes('dashboard'));
  let expiresAt = null;
  try {
    const entry = key ? JSON.parse(localStorage.getItem(key)) : null;
    const top = entry && typeof entry.expiresAt === 'number' ? entry.expiresAt : null;
    const inBody = entry && entry.body && typeof entry.body.expiresAt === 'number' ? entry.body.expiresAt : null;
    expiresAt = top ?? inBody;
  } catch { expiresAt = null; }
  let origin = null;
  try { origin = location.origin; } catch { origin = null; }
  let passwordField = false;
  try { passwordField = !!document.querySelector('input[type=password]'); } catch { passwordField = false; }
  return JSON.stringify({ hasToken: key != null, expiresAt, origin, passwordField });
})()`;

const RELOAD_EXPR = `(() => { location.reload(); return JSON.stringify('reloaded'); })()`;

function tokenOk(login, nowMs, marginMs = 60000) {
  const exp = login?.expiresAt;
  if (login?.hasToken !== true || typeof exp !== 'number') return false;
  return (exp > 1e12 ? exp : exp * 1000) > nowMs + marginMs;
}

async function evaluateTab(WSClass, debuggerUrl, expression) {
  const ws = new WSClass(debuggerUrl);
  await new Promise((resolve, reject) => {
    ws.onopen = resolve;
    ws.onerror = () => reject(new Error('CDP-WebSocket scheiterte'));
  });
  try {
    const raw = await new Promise((resolve, reject) => {
      ws.onmessage = (event) => resolve(typeof event.data === 'string' ? event.data : event.data.toString());
      ws.onerror = () => reject(new Error('CDP-Antwort scheiterte'));
      ws.send(JSON.stringify({ id: 1, method: 'Runtime.evaluate', params: { expression, awaitPromise: true, returnByValue: true } }));
    });
    const parsed = JSON.parse(raw);
    const value = parsed?.result?.result?.value;
    if (typeof value !== 'string') {
      const cause = parsed?.result?.exceptionDetails?.exception?.description
        ?? parsed?.result?.exceptionDetails?.text
        ?? parsed?.error?.message;
      if (typeof cause === 'string' && cause.length > 0) throw new Error(`CDP: leere Antwort (${cause.slice(0, 160)})`);
      throw new Error('CDP: leere Antwort');
    }
    return JSON.parse(value);
  } finally {
    ws.close();
  }
}

async function waitForReady(WSClass, debuggerUrl, waitMs, pollMs) {
  const deadline = Date.now() + waitMs;
  for (;;) {
    const state = await evaluateTab(WSClass, debuggerUrl, READY_EXPR);
    // Leeres Startdokument (origin 'null') ist noch nicht bereit – weiter abfragen.
    if (state?.ready === 'complete' && state?.origin !== 'null') return { origin: state?.origin };
    if (Date.now() >= deadline) throw new Error('Tab wurde nicht bereit');
    await new Promise((r) => setTimeout(r, pollMs));
  }
}

// Die Seite erneuert einen abgelaufenen Token selbst; bis waitMs abwarten.
async function waitForLogin(WSClass, debuggerUrl, waitMs = 30000, pollMs = 500, nowMs = Date.now()) {
  const deadline = Date.now() + waitMs;
  let login = null;
  for (;;) {
    login = await evaluateTab(WSClass, debuggerUrl, LOGIN_EXPR);
    if (tokenOk(login, nowMs)) return login;
    if (Date.now() >= deadline) return login;
    await new Promise((r) => setTimeout(r, pollMs));
  }
}

function isLoginPage(login) {
  return login?.origin !== READY_ORIGIN || login?.passwordField === true;
}

async function checkIdleLogin({ parts, execFn, fetchFn, WS, cdp, waitMs, pollMs, settleMs, loginStatePath, nowMs, fsOps, log, err }) {
  let last = 0;
  try {
    const raw = JSON.parse(await fsOps.readFile(loginStatePath, 'utf8'));
    if (typeof raw?.checked_at === 'number') last = raw.checked_at;
  } catch {
    last = 0;
  }
  if (nowMs - last < LOGIN_CHECK_GAP_MS) {
    log('pitchlane_delete: keine offenen Aufträge');
    return 0;
  }
  let tab;
  try {
    const opened = await fetchFn(`${cdp}/json/new?${encodeURIComponent(CAMPAIGNS_URL)}`, { method: 'PUT' });
    tab = await opened.json();
  } catch {
    const done = await execFn([...parts, 'air-chrome-fehlt']);
    if (done.code !== 0) {
      err(`pitchlane_delete: air-chrome-fehlt scheiterte (Code ${done.code})`);
    } else {
      err('pitchlane_delete: Chrome nicht geöffnet – Meldung gesendet');
    }
    return 1;
  }
  if (!tab?.id || !tab?.webSocketDebuggerUrl) {
    try {
      if (tab?.id) await fetchFn(`${cdp}/json/close/${tab.id}`);
    } catch {
      err('pitchlane_delete: Tab ließ sich nicht schließen');
    }
    err('pitchlane_delete: Chrome-Tab ohne Debugger – Login ungeprüft');
    return 0;
  }
  let login = null;
  try {
    await waitForReady(WS, tab.webSocketDebuggerUrl, waitMs, pollMs);
    await new Promise((r) => setTimeout(r, settleMs));
    login = await waitForLogin(WS, tab.webSocketDebuggerUrl, waitMs, pollMs, nowMs);
    if (!tokenOk(login, nowMs)) {
      await evaluateTab(WS, tab.webSocketDebuggerUrl, RELOAD_EXPR);
      await waitForReady(WS, tab.webSocketDebuggerUrl, waitMs, pollMs);
      login = await waitForLogin(WS, tab.webSocketDebuggerUrl, waitMs, pollMs, nowMs);
    }
  } catch (error) {
    err(`pitchlane_delete: Login-Prüfung scheiterte (${error.message})`);
    return 0;
  } finally {
    try {
      await fetchFn(`${cdp}/json/close/${tab.id}`);
    } catch {
      err('pitchlane_delete: Tab ließ sich nicht schließen');
    }
  }
  try {
    await fsOps.mkdir(path.dirname(loginStatePath), { recursive: true });
    await fsOps.writeFile(loginStatePath, JSON.stringify({ checked_at: nowMs }));
  } catch (error) {
    err(`pitchlane_delete: Login-Stempel scheiterte (${error.message})`);
  }
  if (!tokenOk(login, nowMs)) {
    if (!isLoginPage(login)) {
      err('pitchlane_delete: Token nicht erneuert, keine Anmeldeseite – nächster Lauf versucht es erneut');
      return 0;
    }
    const done = await execFn([...parts, 'air-login-fehlt']);
    if (done.code !== 0) {
      err(`pitchlane_delete: air-login-fehlt scheiterte (Code ${done.code})`);
    } else {
      err('pitchlane_delete: Chrome nicht bei Pitchlane eingeloggt – Meldung gesendet');
    }
    return 1;
  }
  log('pitchlane_delete: keine offenen Aufträge');
  return 0;
}

export async function runJobs({ ssh, cdp = 'http://127.0.0.1:9222', execFn = defaultExec, fetchFn = fetch, WS = WebSocket, log = console.log, err = console.error, waitMs = 30000, pollMs = 500, settleMs = 5000, loginStatePath = defaultLoginStatePath(), nowMs = Date.now(), fs: fsOps = defaultFs }) {
  if (!ssh) {
    err('pitchlane_delete: ABMAHNER_SSH fehlt');
    return 1;
  }
  const parts = String(ssh).split(' ').filter(Boolean);
  const exported = await execFn([...parts, 'queue-export']);
  if (exported.code !== 0) {
    err(`pitchlane_delete: queue-export scheiterte (Code ${exported.code})`);
    return 1;
  }
  let jobs;
  try {
    jobs = JSON.parse(exported.stdout || '[]');
    if (!Array.isArray(jobs)) throw new Error('keine Liste');
  } catch {
    err('pitchlane_delete: queue-export lieferte kein JSON');
    return 1;
  }
  const report = [];
  const valid = [];
  for (const job of jobs) {
    if (job?.id == null) {
      err('pitchlane_delete: Auftrag ohne id übersprungen');
      continue;
    }
    if (typeof job.video !== 'string' || !ID_RE.test(job.video)) {
      report.push({ id: job.id, status: 'invalid', body: 'ungültige Video-ID' });
      continue;
    }
    valid.push(job);
  }
  if (valid.length === 0) {
    if (report.length > 0) {
      const done = await execFn([...parts, 'queue-report'], { input: JSON.stringify(report) });
      if (done.code !== 0) {
        err(`pitchlane_delete: queue-report scheiterte (Code ${done.code})`);
        return 1;
      }
    }
    return checkIdleLogin({ parts, execFn, fetchFn, WS, cdp, waitMs, pollMs, settleMs, loginStatePath, nowMs, fsOps, log, err });
  }
  let tab;
  try {
    const opened = await fetchFn(`${cdp}/json/new?${encodeURIComponent(CAMPAIGNS_URL)}`, { method: 'PUT' });
    tab = await opened.json();
  } catch {
    err('pitchlane_delete: Chrome (CDP) nicht erreichbar – nichts gelöscht');
    return 1;
  }
  if (!tab?.id) {
    err('pitchlane_delete: Chrome (CDP) nicht erreichbar – nichts gelöscht');
    return 1;
  }
  if (!tab?.webSocketDebuggerUrl) {
    try {
      await fetchFn(`${cdp}/json/close/${tab.id}`);
    } catch {
      err('pitchlane_delete: Tab ließ sich nicht schließen');
    }
    err('pitchlane_delete: Chrome-Tab ohne Debugger – nichts gelöscht');
    return 1;
  }
  try {
    await waitForReady(WS, tab.webSocketDebuggerUrl, waitMs, pollMs);
    let login = await waitForLogin(WS, tab.webSocketDebuggerUrl, waitMs, pollMs, nowMs);
    if (!tokenOk(login, nowMs)) {
      await evaluateTab(WS, tab.webSocketDebuggerUrl, RELOAD_EXPR);
      await waitForReady(WS, tab.webSocketDebuggerUrl, waitMs, pollMs);
      login = await waitForLogin(WS, tab.webSocketDebuggerUrl, waitMs, pollMs, nowMs);
      if (!tokenOk(login, nowMs)) {
        if (!isLoginPage(login)) {
          err('pitchlane_delete: Token nicht erneuert, keine Anmeldeseite – nächster Lauf versucht es erneut');
          return 1;
        }
        const done = await execFn([...parts, 'air-login-fehlt']);
        if (done.code !== 0) {
          err(`pitchlane_delete: air-login-fehlt scheiterte (Code ${done.code})`);
        } else {
          err('pitchlane_delete: Chrome nicht bei Pitchlane eingeloggt – Meldung gesendet');
        }
        return 1;
      }
    }
    const byVideo = new Map(valid.map((job) => [job.video, job.id]));
    const answer = await evaluateTab(WS, tab.webSocketDebuggerUrl, deleteExpression(valid.map((job) => job.video)));
    if (answer?.error === 'not-logged-in') {
      err('pitchlane_delete: Chrome nicht bei Pitchlane eingeloggt – nichts gelöscht');
      return 1;
    }
    if ((answer?.results ?? []).some((r) => r?.status === 401)) {
      const done = await execFn([...parts, 'air-login-fehlt']);
      if (done.code !== 0) {
        err(`pitchlane_delete: air-login-fehlt scheiterte (Code ${done.code})`);
      } else {
        err('pitchlane_delete: Pitchlane-Token abgelaufen – Meldung gesendet');
      }
      return 1;
    }
    const seen = new Set();
    for (const row of answer?.results ?? []) {
      if (!byVideo.has(row?.video)) continue;
      seen.add(row.video);
      report.push({ id: byVideo.get(row.video), status: row.status, body: String(row.body ?? '').slice(0, 120) });
    }
    for (const job of valid) {
      if (!seen.has(job.video)) report.push({ id: job.id, status: 'cdp-error', body: 'kein Löschergebnis' });
    }
  } catch (error) {
    err(`pitchlane_delete: Löschen scheiterte (${error.message})`);
    return 1;
  } finally {
    try {
      await fetchFn(`${cdp}/json/close/${tab.id}`);
    } catch {
      err('pitchlane_delete: Tab ließ sich nicht schließen');
    }
  }
  const done = await execFn([...parts, 'queue-report'], { input: JSON.stringify(report) });
  if (done.code !== 0) {
    err(`pitchlane_delete: queue-report scheiterte (Code ${done.code})`);
    return 1;
  }
  const ok = report.filter((r) => r.status === 200).length;
  log(`pitchlane_delete: ${ok}/${report.length} Videos gelöscht`);
  return 0;
}

const invoked = process.argv[1] === new URL(import.meta.url).pathname;
if (invoked) {
  const code = await runJobs({ ssh: process.env.ABMAHNER_SSH, cdp: process.env.ABMAHNER_CDP });
  process.exit(code);
}
