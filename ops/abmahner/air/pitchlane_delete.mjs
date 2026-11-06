#!/usr/bin/env node
// Löscht Pitchlane-Videos aus einem eigenen Chrome-Tab mit der Dashboard-Sitzung.
// Ablauf: queue-export per ssh holen, eigenen Tab öffnen, auf Pitchlane-Origin +
// readyState warten, jedes Video einzeln per DELETE /api/videos/<id> löschen
// (Token bleibt in der Seite), Tab schließen, Ergebnisse per queue-report
// melden. Nur Runtime.evaluate, kein Fetch.enable (crasht Chrome 155+).
// Nie DELETE /api/campaigns/<id>/videos.
import { execFile } from 'node:child_process';

export const ID_RE = /^[A-Za-z0-9_-]{10,40}$/;
const CAMPAIGNS_URL = 'https://app.pitchlane.com/campaigns';
const READY_ORIGIN = 'https://app.pitchlane.com';
const DELETE_GAP_MS = 250;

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
    const value = JSON.parse(raw)?.result?.result?.value;
    if (typeof value !== 'string') throw new Error('CDP: leere Antwort');
    return JSON.parse(value);
  } finally {
    ws.close();
  }
}

async function waitForReady(WSClass, debuggerUrl, waitMs, pollMs) {
  const deadline = Date.now() + waitMs;
  for (;;) {
    const state = await evaluateTab(WSClass, debuggerUrl, READY_EXPR);
    if (state?.origin === READY_ORIGIN && state?.ready === 'complete') return;
    if (Date.now() >= deadline) throw new Error('Tab wurde nicht bereit');
    await new Promise((r) => setTimeout(r, pollMs));
  }
}

export async function runJobs({ ssh, cdp = 'http://127.0.0.1:9222', execFn = defaultExec, fetchFn = fetch, WS = WebSocket, log = console.log, err = console.error, waitMs = 30000, pollMs = 500 }) {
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
    log('pitchlane_delete: keine offenen Aufträge');
    return 0;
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
    const byVideo = new Map(valid.map((job) => [job.video, job.id]));
    const answer = await evaluateTab(WS, tab.webSocketDebuggerUrl, deleteExpression(valid.map((job) => job.video)));
    if (answer?.error === 'not-logged-in') {
      err('pitchlane_delete: Chrome nicht bei Pitchlane eingeloggt – nichts gelöscht');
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
