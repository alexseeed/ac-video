import test from 'node:test';
import assert from 'node:assert/strict';
import { runJobs } from '../air/pitchlane_delete.mjs';

const TOKEN = 'SECRET-AUTH0-TOKEN-9f8e7d6c';

// Echter Auth0-localStorage-Eintrag (live am Chrome belegt, 07.11.):
// expiresAt liegt auf oberster Ebene, nicht in body.
const AUTH0_KEY = '@@auth0spajs@@auth0.dashboard.client@@https://app.pitchlane.com/api::openid';

function auth0Entry(expiresAtSec) {
  return JSON.stringify({
    body: { access_token: TOKEN, refresh_token: 'REFRESH', scope: 'openid', expires_in: 86400, token_type: 'Bearer', audience: 'aud', oauthTokenScope: 'openid', client_id: 'cid' },
    expiresAt: expiresAtSec,
  });
}

// Echter localStorage-Ausschnitt: Eintrag da (Ablauf in Sekunden) oder fehlt (null).
function auth0Store(expiresAtSec) {
  return expiresAtSec == null ? {} : { [AUTH0_KEY]: auth0Entry(expiresAtSec) };
}

function fakeLocalStorage(entries) {
  const ls = { ...entries };
  Object.defineProperty(ls, 'getItem', { value: (k) => (k in ls ? ls[k] : null), enumerable: false });
  return ls;
}

// Wertet den echten LOGIN_EXPR aus dem Produktionscode gegen den Fixture-Speicher aus.
// origin/passwordField steuern, ob die Attrappe eine Anmeldeseite zeigt.
function evalLoginExpr(expr, entries, { origin = 'https://app.pitchlane.com', passwordField = false } = {}) {
  return new Function('localStorage', 'location', 'document', `return ${expr};`)(
    fakeLocalStorage(entries),
    { origin },
    { querySelector: () => (passwordField ? {} : null) },
  );
}

function fakeExec({ exported, failReport = false }) {
  const calls = [];
  const execFn = async (cmd, opts = {}) => {
    calls.push({ cmd, input: opts.input ?? null });
    const last = Array.isArray(cmd) ? cmd[cmd.length - 1] : String(cmd).split(' ').pop();
    if (last === 'queue-export') return { stdout: JSON.stringify(exported), code: 0 };
    if (last === 'queue-report') return { stdout: '', code: failReport ? 1 : 0 };
    if (last === 'air-login-fehlt') return { stdout: '', code: 0 };
    if (last === 'air-chrome-fehlt') return { stdout: '', code: 0 };
    throw new Error(`unerwarteter Befehl: ${JSON.stringify(cmd)}`);
  };
  return { execFn, calls };
}

function lastCmd(call) {
  return Array.isArray(call.cmd) ? call.cmd[call.cmd.length - 1] : String(call.cmd).split(' ').pop();
}

function fakeFetch({ tabId = 'tab-1', failAll = false } = {}) {
  const calls = [];
  const fetchFn = async (url, opts = {}) => {
    calls.push({ url, method: opts.method ?? 'GET' });
    if (failAll) throw new Error('CDP down');
    if (url.includes('/json/new?')) {
      return { json: async () => ({ id: tabId, webSocketDebuggerUrl: `ws://fake/${tabId}` }) };
    }
    if (url.includes('/json/close/')) return { json: async () => ({}) };
    throw new Error(`unerwartete URL: ${url}`);
  };
  return { fetchFn, calls };
}

// Gefälschte CDP-Seite: kennt das Token, verhält sich wie die echte Auswertung.
function fakeWSClass({ page = null, failConnect = false } = {}) {
  const sent = [];
  return class FakeWS {
    static sent = sent;
    constructor(url) {
      this.url = url;
      queueMicrotask(() => (failConnect ? this.onerror?.(new Error('ws down')) : this.onopen?.()));
    }
    send(raw) {
      const msg = JSON.parse(raw);
      sent.push(msg);
      const expr = msg.params?.expression ?? '';
      let value;
      if (expr.includes('location.reload')) {
        value = JSON.stringify('reloaded');
      } else if (expr.includes('/api/videos/')) {
        if (!page) {
          value = JSON.stringify({ error: 'not-logged-in' });
        } else if (page.throw) {
          queueMicrotask(() => this.onerror?.(new Error('Tab abgestürzt')));
          return;
        } else {
          assert.match(expr, /\/api\/videos\//);
          const ids = JSON.parse(expr.match(/for \(const id of (\[.*?\])\)/s)[1]);
          value = JSON.stringify({ results: page(ids) });
        }
      } else if (expr.includes('auth0spajs')) {
        value = evalLoginExpr(expr, !page ? {} : auth0Store(Math.floor(Date.now() / 1000) + 3600));
      } else if (expr.includes('location.origin')) {
        value = JSON.stringify({ origin: 'https://app.pitchlane.com', ready: 'complete' });
      } else if (!page) {
        value = JSON.stringify({ error: 'not-logged-in' });
      } else if (page.throw) {
        queueMicrotask(() => this.onerror?.(new Error('Tab abgestürzt')));
        return;
      } else {
        assert.match(expr, /\/api\/videos\//);
        const ids = JSON.parse(expr.match(/for \(const id of (\[.*?\])\)/s)[1]);
        value = JSON.stringify({ results: page(ids) });
      }
      queueMicrotask(() => this.onmessage?.({ data: JSON.stringify({ id: msg.id, result: { result: { value } } }) }));
    }
    close() {}
  };
}

function logger() {
  const lines = [];
  const sink = (v) => lines.push(String(v));
  return { log: sink, err: sink, lines };
}

test('löscht jedes Video einzeln über /api/videos/<id> und meldet zurück', async () => {
  const jobs = [
    { id: 1, video: 'AbC1234567-_XY', campaign: 'c1', shortId: 's1' },
    { id: 2, video: 'Zz9182736455ab', campaign: 'c1', shortId: 's2' },
  ];
  const { execFn, calls } = fakeExec({ exported: jobs });
  const { fetchFn, calls: web } = fakeFetch();
  const WS = fakeWSClass({ page: (ids) => ids.map((video) => ({ video, status: 200, body: 'OK' })) });
  const out = logger();
  const code = await runJobs({ ssh: 'ssh fake queue', execFn, fetchFn, WS, ...out });
  assert.equal(code, 0);
  const expr = WS.sent.map((m) => m.params.expression).join('\n');
  assert.match(expr, /\/api\/videos\/' \+ id/);
  assert.doesNotMatch(expr, /\/api\/campaigns\//);
  assert.match(expr, /250/);
  assert.ok(WS.sent.every((m) => m.method === 'Runtime.evaluate'));
  assert.ok(web.some((c) => c.url.includes('/json/close/tab-1')));
  const report = calls.find((c) => lastCmd(c) === 'queue-report');
  assert.ok(report);
  assert.deepEqual(JSON.parse(report.input), [
    { id: 1, status: 200, body: 'OK' },
    { id: 2, status: 200, body: 'OK' },
  ]);
});

test('weist ungültige IDs hart ab und löscht sie nicht', async () => {
  const jobs = [
    { id: 1, video: '../campaigns/x', campaign: 'c1', shortId: 's1' },
    { id: 2, video: 'kurz', campaign: 'c1', shortId: 's2' },
    { id: 3, video: 'a'.repeat(50), campaign: 'c1', shortId: 's3' },
    { id: 4, video: 'GuteID-1234567890', campaign: 'c1', shortId: 's4' },
  ];
  const { execFn, calls } = fakeExec({ exported: jobs });
  const { fetchFn } = fakeFetch();
  const seen = [];
  const WS = fakeWSClass({ page: (ids) => { seen.push(...ids); return ids.map((video) => ({ video, status: 200, body: 'OK' })); } });
  const out = logger();
  const code = await runJobs({ ssh: 'ssh fake queue', execFn, fetchFn, WS, ...out });
  assert.equal(code, 0);
  assert.deepEqual(seen, ['GuteID-1234567890']);
  const report = JSON.parse(calls.find((c) => lastCmd(c) === 'queue-report').input);
  assert.deepEqual(report.map((r) => r.id).sort(), [1, 2, 3, 4]);
  assert.ok(report.filter((r) => r.id !== 4).every((r) => r.status !== 200));
});

test('schließt den Tab auch bei Fehlern', async () => {
  const jobs = [{ id: 1, video: 'AbC1234567-_XY', campaign: 'c1', shortId: 's1' }];
  const { execFn } = fakeExec({ exported: jobs });
  const { fetchFn, calls: web } = fakeFetch();
  const WS = fakeWSClass({ page: { throw: true } });
  const out = logger();
  const code = await runJobs({ ssh: 'ssh fake queue', execFn, fetchFn, WS, ...out });
  assert.notEqual(code, 0);
  assert.ok(web.some((c) => c.url.includes('/json/close/tab-1')));
});

test('Token taucht nie in Ausgabe oder Meldung auf', async () => {
  const jobs = [{ id: 1, video: 'AbC1234567-_XY', campaign: 'c1', shortId: 's1' }];
  const { execFn, calls } = fakeExec({ exported: jobs });
  const { fetchFn } = fakeFetch();
  // Die Seite kennt das Token; die Antwort enthält es nicht (wie das echte Lösch-Skript).
  const WS = fakeWSClass({ page: (ids) => ids.map((video) => ({ video, status: 200, body: 'OK' })) });
  void TOKEN;
  const out = logger();
  const code = await runJobs({ ssh: 'ssh fake queue', execFn, fetchFn, WS, ...out });
  assert.equal(code, 0);
  for (const line of out.lines) assert.doesNotMatch(line, /SECRET-AUTH0-TOKEN/);
  for (const call of calls) assert.doesNotMatch(call.input ?? '', /SECRET-AUTH0-TOKEN/);
});

test('bei unerreichbarem CDP keine Löschung und Exit ungleich 0', async () => {
  const jobs = [{ id: 1, video: 'AbC1234567-_XY', campaign: 'c1', shortId: 's1' }];
  const { execFn, calls } = fakeExec({ exported: jobs });
  const { fetchFn } = fakeFetch({ failAll: true });
  const WS = fakeWSClass({ page: (ids) => ids.map((video) => ({ video, status: 200, body: 'OK' })) });
  const out = logger();
  const code = await runJobs({ ssh: 'ssh fake queue', execFn, fetchFn, WS, ...out });
  assert.notEqual(code, 0);
  assert.equal(WS.sent.length, 0);
  assert.ok(!calls.some((c) => lastCmd(c) === 'queue-report'));
});

test('ohne Login nichts löschen und Exit ungleich 0', async () => {
  const jobs = [{ id: 1, video: 'AbC1234567-_XY', campaign: 'c1', shortId: 's1' }];
  const { execFn, calls } = fakeExec({ exported: jobs });
  const { fetchFn, calls: web } = fakeFetch();
  const WS = fakeWSClass({ page: null });
  const out = logger();
  const code = await runJobs({ ssh: 'ssh fake queue', execFn, fetchFn, WS, waitMs: 100, pollMs: 5, ...out });
  assert.notEqual(code, 0);
  assert.ok(web.some((c) => c.url.includes('/json/close/tab-1')));
  assert.ok(!calls.some((c) => lastCmd(c) === 'queue-report'));
});

// A1b: ssh wird ohne Shell in argv zerlegt, Signal-Abbruch ist Fehler,
// nach /json/new auf Pitchlane-Origin + readyState warten, Tab immer schließen.

function fakeExecArgv({ exported, code = 0 } = {}) {
  const calls = [];
  const execFn = async (argv, opts = {}) => {
    calls.push({ argv, input: opts.input ?? null });
    const last = Array.isArray(argv) ? argv[argv.length - 1] : String(argv).split(' ').pop();
    if (last === 'queue-export') return { stdout: JSON.stringify(exported), code };
    if (last === 'queue-report') return { stdout: '', code: 0 };
    if (last === 'air-login-fehlt') return { stdout: '', code: 0 };
    if (last === 'air-chrome-fehlt') return { stdout: '', code: 0 };
    throw new Error(`unerwarteter Befehl: ${JSON.stringify(argv)}`);
  };
  return { execFn, calls };
}

function fakeWSReady({ readyAfter = 1, neverReady = false, page = null } = {}) {
  const sent = [];
  let polls = 0;
  return class FakeWS {
    static sent = sent;
    constructor(url) {
      this.url = url;
      queueMicrotask(() => this.onopen?.());
    }
    send(raw) {
      const msg = JSON.parse(raw);
      sent.push(msg);
      const expr = msg.params?.expression ?? '';
      let value;
      if (expr.includes('location.reload')) {
        value = JSON.stringify('reloaded');
      } else if (expr.includes('/api/videos/')) {
        if (!page) {
          value = JSON.stringify({ error: 'not-logged-in' });
        } else {
          const ids = JSON.parse(expr.match(/for \(const id of (\[.*?\])\)/s)[1]);
          value = JSON.stringify({ results: page(ids) });
        }
      } else if (expr.includes('auth0spajs')) {
        value = evalLoginExpr(expr, !page ? {} : auth0Store(Math.floor(Date.now() / 1000) + 3600));
      } else if (expr.includes('location.origin')) {
        polls += 1;
        const ready = !neverReady && polls >= readyAfter;
        value = JSON.stringify(ready
          ? { origin: 'https://app.pitchlane.com', ready: 'complete' }
          : { origin: 'https://app.pitchlane.com', ready: 'loading' });
      } else if (!page) {
        value = JSON.stringify({ error: 'not-logged-in' });
      } else {
        const ids = JSON.parse(expr.match(/for \(const id of (\[.*?\])\)/s)[1]);
        value = JSON.stringify({ results: page(ids) });
      }
      queueMicrotask(() => this.onmessage?.({ data: JSON.stringify({ id: msg.id, result: { result: { value } } }) }));
    }
    close() {}
  };
}

test('A1b: ssh ohne Shell als argv, Signal-Abbruch ist Fehler', async () => {
  const jobs = [];
  const { execFn, calls } = fakeExecArgv({ exported: jobs });
  const { fetchFn } = fakeFetch();
  const WS = fakeWSReady({ page: (ids) => [] });
  const out = logger();
  const idle = { loginStatePath: LOGIN_PATH, nowMs: NOW, fs: memFs({ [LOGIN_PATH]: JSON.stringify({ checked_at: NOW }) }) };
  const code = await runJobs({ ssh: 'ssh -p 2222 host /opt/abmahner-waechter/abmahner_waechter.py', execFn, fetchFn, WS, ...idle, ...out });
  assert.equal(code, 0);
  assert.ok(calls.length >= 1);
  assert.ok(Array.isArray(calls[0].argv));
  assert.deepEqual(calls[0].argv.slice(0, 4), ['ssh', '-p', '2222', 'host']);
  assert.equal(calls[0].argv[calls[0].argv.length - 1], 'queue-export');
  // Signal-Abbruch (code null) ist Fehler
  const bad = fakeExecArgv({ exported: jobs, code: null });
  const code2 = await runJobs({ ssh: 'ssh host /opt/x.py', execFn: bad.execFn, fetchFn, WS, log: () => {}, err: () => {} });
  assert.notEqual(code2, 0);
});

test('A1b: wartet auf Pitchlane-Origin und complete vor dem Löschen', async () => {
  const jobs = [{ id: 1, video: 'AbC1234567-_XY', campaign: 'c1', shortId: 's1' }];
  const { execFn } = fakeExecArgv({ exported: jobs });
  const { fetchFn } = fakeFetch();
  const WS = fakeWSReady({ readyAfter: 2, page: (ids) => ids.map((video) => ({ video, status: 200, body: 'OK' })) });
  const out = logger();
  const code = await runJobs({ ssh: 'ssh host /opt/x.py', execFn, fetchFn, WS, ...out });
  assert.equal(code, 0);
  const exprs = WS.sent.map((m) => m.params.expression);
  const firstDelete = exprs.findIndex((e) => e.includes('/api/videos/'));
  const waits = exprs.filter((e) => e.includes('location.origin'));
  assert.ok(waits.length >= 2);
  assert.ok(firstDelete > 0);
  // A1l: vor dem Löschen zusätzlich Login-Check (auth0), kein Delete vorher
  assert.ok(exprs.slice(0, firstDelete).every((e) => e.includes('location.origin') || e.includes('auth0spajs')));
  assert.ok(exprs.slice(0, firstDelete).some((e) => e.includes('auth0spajs')));
});

test('A1b: Timeout beim Warten löscht nichts', async () => {
  const jobs = [{ id: 1, video: 'AbC1234567-_XY', campaign: 'c1', shortId: 's1' }];
  const { execFn, calls } = fakeExecArgv({ exported: jobs });
  const { fetchFn, calls: web } = fakeFetch();
  const WS = fakeWSReady({ neverReady: true, page: (ids) => ids.map((video) => ({ video, status: 200, body: 'OK' })) });
  const out = logger();
  const code = await runJobs({ ssh: 'ssh host /opt/x.py', execFn, fetchFn, WS, waitMs: 50, pollMs: 5, ...out });
  assert.notEqual(code, 0);
  assert.ok(WS.sent.every((m) => !m.params.expression.includes('/api/videos/')));
  assert.ok(!calls.some((c) => (Array.isArray(c.argv) ? c.argv[c.argv.length - 1] : '') === 'queue-report'));
  assert.ok(web.some((c) => c.url.includes('/json/close/')));
});

function memFs(files = {}) {
  const store = new Map(Object.entries(files));
  return {
    store,
    readFile: async (p) => {
      if (!store.has(p)) throw Object.assign(new Error('fehlt'), { code: 'ENOENT' });
      return store.get(p);
    },
    writeFile: async (p, data) => { store.set(p, String(data)); },
    mkdir: async () => {},
  };
}

function fakeWSLogin({ login }) {
  const sent = [];
  return class FakeWS {
    static sent = sent;
    constructor(url) {
      this.url = url;
      queueMicrotask(() => this.onopen?.());
    }
    send(raw) {
      const msg = JSON.parse(raw);
      sent.push(msg);
      const expr = msg.params?.expression ?? '';
      let value;
      if (expr.includes('auth0spajs')) {
        value = evalLoginExpr(expr, login);
      } else if (expr.includes('location.origin')) {
        value = JSON.stringify({ origin: 'https://app.pitchlane.com', ready: 'complete' });
      } else {
        throw new Error(`unerwarteter Ausdruck: ${expr.slice(0, 60)}`);
      }
      queueMicrotask(() => this.onmessage?.({ data: JSON.stringify({ id: msg.id, result: { result: { value } } }) }));
    }
    close() {}
  };
}

const LOGIN_PATH = '/tmp/login/abmahner-pitchlane-login.json';
const NOW = 1790000000000;

test('A1j: leere Queue prüft Login höchstens 1×/24h und schreibt Stempel', async () => {
  const { execFn, calls } = fakeExecArgv({ exported: [] });
  const { fetchFn, calls: web } = fakeFetch();
  const WS = fakeWSLogin({ login: auth0Store(Math.floor(NOW / 1000) + 3600) });
  const fs = memFs();
  const out = logger();
  const code = await runJobs({
    ssh: 'ssh host /opt/x.py', execFn, fetchFn, WS, loginStatePath: LOGIN_PATH, nowMs: NOW, fs, settleMs: 1, ...out,
  });
  assert.equal(code, 0);
  assert.ok(web.some((c) => c.url.includes('/json/new?')));
  assert.ok(web.some((c) => c.url.includes('/json/close/')));
  assert.deepEqual(JSON.parse(fs.store.get(LOGIN_PATH)), { checked_at: NOW });
  assert.ok(calls.every((c) => c.argv[c.argv.length - 1] !== 'air-login-fehlt'));
  for (const line of out.lines) assert.doesNotMatch(line, /SECRET-AUTH0-TOKEN/);
  // zweiter Lauf innert 24 h: kein Tab, kein Stempel neu
  web.length = 0;
  const out2 = logger();
  const code2 = await runJobs({
    ssh: 'ssh host /opt/x.py', execFn, fetchFn, WS, loginStatePath: LOGIN_PATH, nowMs: NOW + 1000, fs, ...out2,
  });
  assert.equal(code2, 0);
  assert.ok(!web.some((c) => c.url.includes('/json/new?')));
});

test('A1j: fehlender Login ruft air-login-fehlt und schließt Tab', async () => {
  const { execFn, calls } = fakeExecArgv({ exported: [] });
  const { fetchFn, calls: web } = fakeFetch();
  const ausgeloggt = auth0Store(null);
  const WS = fakeWSIdleLogin({ logins: [ausgeloggt, ausgeloggt], origin: 'https://login.auth0.com' });
  const fs = memFs();
  const out = logger();
  const code = await runJobs({
    ssh: 'ssh host /opt/x.py', execFn, fetchFn, WS, loginStatePath: LOGIN_PATH, nowMs: NOW, fs, settleMs: 1, waitMs: 100, pollMs: 5, ...out,
  });
  assert.notEqual(code, 0);
  const login = calls.find((c) => c.argv[c.argv.length - 1] === 'air-login-fehlt');
  assert.ok(login);
  assert.ok(Array.isArray(login.argv));
  assert.ok(web.some((c) => c.url.includes('/json/close/')));
  assert.deepEqual(JSON.parse(fs.store.get(LOGIN_PATH)), { checked_at: NOW });
  for (const line of out.lines) assert.doesNotMatch(line, /SECRET-AUTH0-TOKEN/);
});

test('A1j: abgelaufenes Token gilt als abgemeldet', async () => {
  const { execFn, calls } = fakeExecArgv({ exported: [] });
  const { fetchFn } = fakeFetch();
  const abgelaufen = auth0Store(Math.floor(NOW / 1000) - 10);
  const WS = fakeWSIdleLogin({ logins: [abgelaufen, abgelaufen], origin: 'https://login.auth0.com' });
  const fs = memFs();
  const out = logger();
  const code = await runJobs({
    ssh: 'ssh host /opt/x.py', execFn, fetchFn, WS, loginStatePath: LOGIN_PATH, nowMs: NOW, fs, settleMs: 1, waitMs: 100, pollMs: 5, ...out,
  });
  assert.notEqual(code, 0);
  assert.ok(calls.some((c) => c.argv[c.argv.length - 1] === 'air-login-fehlt'));
});

test('A1b: Tab ohne debuggerUrl trotzdem schließen', async () => {
  const jobs = [{ id: 1, video: 'AbC1234567-_XY', campaign: 'c1', shortId: 's1' }];
  const { execFn } = fakeExecArgv({ exported: jobs });
  const web = [];
  const fetchFn = async (url, opts = {}) => {
    web.push({ url });
    if (url.includes('/json/new?')) return { json: async () => ({ id: 'tab-9' }) };
    if (url.includes('/json/close/')) return { json: async () => ({}) };
    throw new Error(`unerwartet: ${url}`);
  };
  const WS = fakeWSReady({ page: (ids) => [] });
  const out = logger();
  const code = await runJobs({ ssh: 'ssh host /opt/x.py', execFn, fetchFn, WS, ...out });
  assert.notEqual(code, 0);
  assert.ok(web.some((c) => c.url.includes('/json/close/tab-9')));
});

// A1l P6: Token-Check vor dem Löschen, 401, Chrome-fehlt.

function fakeExecA1l({ exported }) {
  const calls = [];
  const execFn = async (argv, opts = {}) => {
    calls.push({ argv, input: opts.input ?? null });
    const last = argv[argv.length - 1];
    if (last === 'queue-export') return { stdout: JSON.stringify(exported), code: 0 };
    if (last === 'queue-report') return { stdout: '', code: 0 };
    if (last === 'air-login-fehlt') return { stdout: '', code: 0 };
    if (last === 'air-chrome-fehlt') return { stdout: '', code: 0 };
    throw new Error(`unerwartet: ${JSON.stringify(argv)}`);
  };
  return { execFn, calls };
}

function fakeWSDeleteLogin({ logins, page, origin, passwordField }) {
  const sent = [];
  let idx = 0;
  let reloaded = false;
  const nextLogin = () => (typeof logins === 'function' ? logins(idx++, reloaded) : logins[Math.min(idx++, logins.length - 1)]);
  return class FakeWS {
    static sent = sent;
    static wasReloaded() { return reloaded; }
    constructor(url) {
      this.url = url;
      queueMicrotask(() => this.onopen?.());
    }
    send(raw) {
      const msg = JSON.parse(raw);
      sent.push(msg);
      const expr = msg.params?.expression ?? '';
      let value;
      if (expr.includes('location.reload')) {
        reloaded = true;
        value = JSON.stringify('reloaded');
      } else if (expr.includes('/api/videos/')) {
        const ids = JSON.parse(expr.match(/for \(const id of (\[.*?\])\)/s)[1]);
        value = JSON.stringify({ results: page(ids) });
      } else if (expr.includes('auth0spajs')) {
        value = evalLoginExpr(expr, nextLogin(), { origin, passwordField });
      } else if (expr.includes('location.origin')) {
        value = JSON.stringify({ origin: 'https://app.pitchlane.com', ready: 'complete' });
      } else {
        throw new Error(`unerwartet: ${expr.slice(0, 60)}`);
      }
      queueMicrotask(() => this.onmessage?.({ data: JSON.stringify({ id: msg.id, result: { result: { value } } }) }));
    }
    close() {}
  };
}

test('A1l: abgelaufenes Token lädt neu und löscht danach', async () => {
  const jobs = [{ id: 1, video: 'AbC1234567-_XY', campaign: 'c1', shortId: 's1' }];
  const { execFn, calls } = fakeExecA1l({ exported: jobs });
  const { fetchFn, calls: web } = fakeFetch();
  const expired = auth0Store(Math.floor(NOW / 1000) + 30);
  const fresh = auth0Store(Math.floor(NOW / 1000) + 3600);
  const seen = [];
  const WS = fakeWSDeleteLogin({ logins: (i, reloaded) => (reloaded ? fresh : expired), page: (ids) => { seen.push(...ids); return ids.map((video) => ({ video, status: 200, body: 'OK' })); } });
  const out = logger();
  const code = await runJobs({ ssh: 'ssh host /opt/x.py', execFn, fetchFn, WS, nowMs: NOW, waitMs: 100, pollMs: 5, ...out });
  assert.equal(code, 0);
  assert.ok(WS.wasReloaded());
  assert.deepEqual(seen, ['AbC1234567-_XY']);
  assert.ok(calls.some((c) => c.argv[c.argv.length - 1] === 'queue-report'));
  assert.ok(!calls.some((c) => c.argv[c.argv.length - 1] === 'air-login-fehlt'));
  assert.ok(web.some((c) => c.url.includes('/json/close/')));
});

test('A1l: weiterhin abgelaufen meldet air-login-fehlt ohne Löschung', async () => {
  const jobs = [{ id: 1, video: 'AbC1234567-_XY', campaign: 'c1', shortId: 's1' }];
  const { execFn, calls } = fakeExecA1l({ exported: jobs });
  const { fetchFn, calls: web } = fakeFetch();
  const expired = auth0Store(Math.floor(NOW / 1000) - 10);
  let deleted = 0;
  const WS = fakeWSDeleteLogin({ logins: [expired, expired], page: (ids) => { deleted += ids.length; return []; }, origin: 'https://login.auth0.com' });
  const out = logger();
  const code = await runJobs({ ssh: 'ssh host /opt/x.py', execFn, fetchFn, WS, nowMs: NOW, waitMs: 100, pollMs: 5, ...out });
  assert.notEqual(code, 0);
  assert.equal(deleted, 0);
  assert.ok(calls.some((c) => c.argv[c.argv.length - 1] === 'air-login-fehlt'));
  assert.ok(!calls.some((c) => c.argv[c.argv.length - 1] === 'queue-report'));
  assert.ok(web.some((c) => c.url.includes('/json/close/')));
});

test('A1l: 401 beim Löschen meldet air-login-fehlt ohne Versuch', async () => {
  const jobs = [{ id: 1, video: 'AbC1234567-_XY', campaign: 'c1', shortId: 's1' }];
  const { execFn, calls } = fakeExecA1l({ exported: jobs });
  const { fetchFn } = fakeFetch();
  const fresh = auth0Store(Math.floor(NOW / 1000) + 3600);
  const WS = fakeWSDeleteLogin({ logins: [fresh], page: (ids) => ids.map((video) => ({ video, status: 401, body: 'unauthorized' })) });
  const out = logger();
  const code = await runJobs({ ssh: 'ssh host /opt/x.py', execFn, fetchFn, WS, nowMs: NOW, ...out });
  assert.notEqual(code, 0);
  assert.ok(calls.some((c) => c.argv[c.argv.length - 1] === 'air-login-fehlt'));
  assert.ok(!calls.some((c) => c.argv[c.argv.length - 1] === 'queue-report'));
});

test('A1l: CDP-unerreichbar bei Login-Prüfung meldet air-chrome-fehlt', async () => {
  const { execFn, calls } = fakeExecA1l({ exported: [] });
  const { fetchFn } = fakeFetch({ failAll: true });
  const WS = fakeWSLogin({ login: auth0Store(1) });
  const fs = memFs();
  const out = logger();
  const code = await runJobs({
    ssh: 'ssh host /opt/x.py', execFn, fetchFn, WS, loginStatePath: LOGIN_PATH, nowMs: NOW, fs, ...out,
  });
  assert.notEqual(code, 0);
  assert.ok(calls.some((c) => c.argv[c.argv.length - 1] === 'air-chrome-fehlt'));
});

// A1m: Idle-Login-Prüfung mit Reload (Live-Fall: gespeichertes Token
// abgelaufen, nach Reload 124 min gültig → keine Meldung).

function fakeWSIdleLogin({ logins, origin, passwordField }) {
  const sent = [];
  let idx = 0;
  let reloaded = false;
  const nextLogin = () => (typeof logins === 'function' ? logins(idx++, reloaded) : logins[Math.min(idx++, logins.length - 1)]);
  return class FakeWS {
    static sent = sent;
    static wasReloaded() { return reloaded; }
    constructor(url) {
      this.url = url;
      queueMicrotask(() => this.onopen?.());
    }
    send(raw) {
      const msg = JSON.parse(raw);
      sent.push(msg);
      const expr = msg.params?.expression ?? '';
      let value;
      if (expr.includes('location.reload')) {
        reloaded = true;
        value = JSON.stringify('reloaded');
      } else if (expr.includes('auth0spajs')) {
        value = evalLoginExpr(expr, nextLogin(), { origin, passwordField });
      } else if (expr.includes('location.origin')) {
        value = JSON.stringify({ origin: 'https://app.pitchlane.com', ready: 'complete' });
      } else {
        throw new Error(`unerwarteter Ausdruck: ${expr.slice(0, 60)}`);
      }
      queueMicrotask(() => this.onmessage?.({ data: JSON.stringify({ id: msg.id, result: { result: { value } } }) }));
    }
    close() {}
  };
}

test('A1m: abgelaufenes Token lädt neu und meldet nichts bei frischem Token', async () => {
  const { execFn, calls } = fakeExecA1l({ exported: [] });
  const { fetchFn, calls: web } = fakeFetch();
  const expired = auth0Store(Math.floor(NOW / 1000) - 10);
  const fresh = auth0Store(Math.floor(NOW / 1000) + 7440);
  const WS = fakeWSIdleLogin({ logins: (i, reloaded) => (reloaded ? fresh : expired) });
  const fs = memFs();
  const out = logger();
  const code = await runJobs({
    ssh: 'ssh host /opt/x.py', execFn, fetchFn, WS, loginStatePath: LOGIN_PATH, nowMs: NOW, fs, settleMs: 1, waitMs: 100, pollMs: 5, ...out,
  });
  assert.equal(code, 0);
  assert.ok(WS.wasReloaded());
  assert.ok(!calls.some((c) => c.argv[c.argv.length - 1] === 'air-login-fehlt'));
  assert.ok(web.some((c) => c.url.includes('/json/close/')));
});

// A1t: expiresAt steht auf oberster Ebene des Auth0-Eintrags (live belegt
// 07.11.). Alle Fixtures unten nutzen dieses echte localStorage-Format.

test('A1t: gültiges Token (12 h) löscht ohne Meldung', async () => {
  const jobs = [{ id: 1, video: 'AbC1234567-_XY', campaign: 'c1', shortId: 's1' }];
  const { execFn, calls } = fakeExecA1l({ exported: jobs });
  const { fetchFn } = fakeFetch();
  const fresh = auth0Store(Math.floor(NOW / 1000) + 12 * 3600);
  const seen = [];
  const WS = fakeWSDeleteLogin({ logins: [fresh], page: (ids) => { seen.push(...ids); return ids.map((video) => ({ video, status: 200, body: 'OK' })); } });
  const out = logger();
  const code = await runJobs({ ssh: 'ssh host /opt/x.py', execFn, fetchFn, WS, nowMs: NOW, ...out });
  assert.equal(code, 0);
  assert.deepEqual(seen, ['AbC1234567-_XY']);
  assert.ok(!calls.some((c) => c.argv[c.argv.length - 1] === 'air-login-fehlt'));
  assert.ok(calls.some((c) => c.argv[c.argv.length - 1] === 'queue-report'));
});

test('A1t: abgelaufenes Token lädt neu und meldet nichts bei frischem Token', async () => {
  const { execFn, calls } = fakeExecA1l({ exported: [] });
  const { fetchFn } = fakeFetch();
  const expired = auth0Store(Math.floor(NOW / 1000) - 10);
  const fresh = auth0Store(Math.floor(NOW / 1000) + 12 * 3600);
  const WS = fakeWSIdleLogin({ logins: (i, reloaded) => (reloaded ? fresh : expired) });
  const fs = memFs();
  const out = logger();
  const code = await runJobs({
    ssh: 'ssh host /opt/x.py', execFn, fetchFn, WS, loginStatePath: LOGIN_PATH, nowMs: NOW, fs, settleMs: 1, waitMs: 100, pollMs: 5, ...out,
  });
  assert.equal(code, 0);
  assert.ok(WS.wasReloaded());
  assert.ok(!calls.some((c) => c.argv[c.argv.length - 1] === 'air-login-fehlt'));
});

test('A1t: weiterhin abgelaufen meldet air-login-fehlt ohne Löschung', async () => {
  const jobs = [{ id: 1, video: 'AbC1234567-_XY', campaign: 'c1', shortId: 's1' }];
  const { execFn, calls } = fakeExecA1l({ exported: jobs });
  const { fetchFn } = fakeFetch();
  const expired = auth0Store(Math.floor(NOW / 1000) - 10);
  let deleted = 0;
  const WS = fakeWSDeleteLogin({ logins: [expired, expired], page: (ids) => { deleted += ids.length; return []; }, origin: 'https://login.auth0.com' });
  const out = logger();
  const code = await runJobs({ ssh: 'ssh host /opt/x.py', execFn, fetchFn, WS, nowMs: NOW, waitMs: 100, pollMs: 5, ...out });
  assert.notEqual(code, 0);
  assert.equal(deleted, 0);
  assert.ok(calls.some((c) => c.argv[c.argv.length - 1] === 'air-login-fehlt'));
  assert.ok(!calls.some((c) => c.argv[c.argv.length - 1] === 'queue-report'));
});

test('A1t: fehlender Eintrag meldet air-login-fehlt', async () => {
  const { execFn, calls } = fakeExecA1l({ exported: [] });
  const { fetchFn } = fakeFetch();
  const WS = fakeWSIdleLogin({ logins: [auth0Store(null), auth0Store(null)], origin: 'https://login.auth0.com' });
  const fs = memFs();
  const out = logger();
  const code = await runJobs({
    ssh: 'ssh host /opt/x.py', execFn, fetchFn, WS, loginStatePath: LOGIN_PATH, nowMs: NOW, fs, settleMs: 1, waitMs: 100, pollMs: 5, ...out,
  });
  assert.notEqual(code, 0);
  assert.ok(calls.some((c) => c.argv[c.argv.length - 1] === 'air-login-fehlt'));
});

// Login-Erkennung ohne Fehlalarm (19.11.2026): Die Seite erneuert einen
// abgelaufenen Token selbst; erst eine sichtbare Anmeldeseite meldet.

test('Token erneuert sich: 3× abgelaufen, dann gültig – kein air-login-fehlt, Löschungen laufen', async () => {
  const jobs = [{ id: 1, video: 'AbC1234567-_XY', campaign: 'c1', shortId: 's1' }];
  const { execFn, calls } = fakeExecA1l({ exported: jobs });
  const { fetchFn } = fakeFetch();
  const expired = auth0Store(Math.floor(NOW / 1000) - 10);
  const fresh = auth0Store(Math.floor(NOW / 1000) + 3600);
  let queries = 0;
  const seen = [];
  const WS = fakeWSDeleteLogin({
    logins: (i) => { queries = i + 1; return i < 3 ? expired : fresh; },
    page: (ids) => { seen.push(...ids); return ids.map((video) => ({ video, status: 200, body: 'OK' })); },
  });
  const out = logger();
  const code = await runJobs({ ssh: 'ssh host /opt/x.py', execFn, fetchFn, WS, nowMs: NOW, waitMs: 500, pollMs: 5, ...out });
  assert.equal(code, 0);
  assert.ok(queries >= 4);
  assert.ok(!WS.wasReloaded());
  assert.deepEqual(seen, ['AbC1234567-_XY']);
  assert.ok(!calls.some((c) => c.argv[c.argv.length - 1] === 'air-login-fehlt'));
  assert.ok(calls.some((c) => c.argv[c.argv.length - 1] === 'queue-report'));
});

test('Token bleibt abgelaufen, keine Anmeldeseite: still, stderr-Zeile, Exit 1, keine Löschung', async () => {
  const jobs = [{ id: 1, video: 'AbC1234567-_XY', campaign: 'c1', shortId: 's1' }];
  const { execFn, calls } = fakeExecA1l({ exported: jobs });
  const { fetchFn } = fakeFetch();
  const expired = auth0Store(Math.floor(NOW / 1000) - 10);
  let deleted = 0;
  const WS = fakeWSDeleteLogin({ logins: [expired], page: (ids) => { deleted += ids.length; return []; } });
  const logs = [];
  const errs = [];
  const code = await runJobs({
    ssh: 'ssh host /opt/x.py', execFn, fetchFn, WS, nowMs: NOW, waitMs: 100, pollMs: 5,
    log: (v) => logs.push(String(v)), err: (v) => errs.push(String(v)),
  });
  assert.notEqual(code, 0);
  assert.equal(deleted, 0);
  assert.ok(!calls.some((c) => c.argv[c.argv.length - 1] === 'air-login-fehlt'));
  assert.ok(!calls.some((c) => c.argv[c.argv.length - 1] === 'queue-report'));
  assert.ok(errs.some((l) => l === 'pitchlane_delete: Token nicht erneuert, keine Anmeldeseite – nächster Lauf versucht es erneut'));
});

test('Leerlauf: Anmeldeseite auf anderer Origin meldet air-login-fehlt', async () => {
  const { execFn, calls } = fakeExecA1l({ exported: [] });
  const { fetchFn } = fakeFetch();
  const expired = auth0Store(Math.floor(NOW / 1000) - 10);
  const WS = fakeWSIdleLogin({ logins: [expired], origin: 'https://login.auth0.com' });
  const fs = memFs();
  const out = logger();
  const code = await runJobs({
    ssh: 'ssh host /opt/x.py', execFn, fetchFn, WS, loginStatePath: LOGIN_PATH, nowMs: NOW, fs, settleMs: 1, waitMs: 100, pollMs: 5, ...out,
  });
  assert.notEqual(code, 0);
  assert.ok(calls.some((c) => c.argv[c.argv.length - 1] === 'air-login-fehlt'));
});

test('Job: Anmeldeseite mit Passwortfeld meldet air-login-fehlt', async () => {
  const jobs = [{ id: 1, video: 'AbC1234567-_XY', campaign: 'c1', shortId: 's1' }];
  const { execFn, calls } = fakeExecA1l({ exported: jobs });
  const { fetchFn } = fakeFetch();
  const expired = auth0Store(Math.floor(NOW / 1000) - 10);
  let deleted = 0;
  const WS = fakeWSDeleteLogin({ logins: [expired], page: (ids) => { deleted += ids.length; return []; }, passwordField: true });
  const out = logger();
  const code = await runJobs({ ssh: 'ssh host /opt/x.py', execFn, fetchFn, WS, nowMs: NOW, waitMs: 100, pollMs: 5, ...out });
  assert.notEqual(code, 0);
  assert.equal(deleted, 0);
  assert.ok(calls.some((c) => c.argv[c.argv.length - 1] === 'air-login-fehlt'));
});

test('Leerlauf: Token bleibt abgelaufen, keine Anmeldeseite – still, stderr-Zeile, Exit 0', async () => {
  const { execFn, calls } = fakeExecA1l({ exported: [] });
  const { fetchFn } = fakeFetch();
  const expired = auth0Store(Math.floor(NOW / 1000) - 10);
  const WS = fakeWSIdleLogin({ logins: [expired] });
  const fs = memFs();
  const logs = [];
  const errs = [];
  const code = await runJobs({
    ssh: 'ssh host /opt/x.py', execFn, fetchFn, WS, loginStatePath: LOGIN_PATH, nowMs: NOW, fs, settleMs: 1, waitMs: 100, pollMs: 5,
    log: (v) => logs.push(String(v)), err: (v) => errs.push(String(v)),
  });
  assert.equal(code, 0);
  assert.ok(!calls.some((c) => c.argv[c.argv.length - 1] === 'air-login-fehlt'));
  assert.ok(errs.some((l) => l === 'pitchlane_delete: Token nicht erneuert, keine Anmeldeseite – nächster Lauf versucht es erneut'));
});

// Leertab (20.11.2026, live belegt): PUT /json/new liefert zuerst ein leeres
// Startdokument mit origin 'null' und readyState 'complete'; localStorage wirft
// dort SecurityError. waitForReady muss das abwarten, evaluateTab die CDP-Ursache nennen.

function fakeWSEmptyStart({ nullReads = 2, login, page }) {
  // READY_EXPR meldet nullReads-mal origin 'null' bei readyState 'complete',
  // danach Pitchlane. LOGIN_EXPR antwortet mit exceptionDetails (SecurityError,
  // ohne result.value), solange die echte Origin noch fehlt.
  const SECURITY_DESC = "SecurityError: Failed to read the 'localStorage' property from 'Window': Access is denied for this document.";
  const sent = [];
  let readyPolls = 0;
  let sawReal = false;
  return class FakeWS {
    static sent = sent;
    constructor(url) {
      this.url = url;
      queueMicrotask(() => this.onopen?.());
    }
    send(raw) {
      const msg = JSON.parse(raw);
      sent.push(msg);
      const expr = msg.params?.expression ?? '';
      const reply = (payload) => queueMicrotask(() => this.onmessage?.({ data: JSON.stringify({ id: msg.id, ...payload }) }));
      if (expr.includes('location.reload')) {
        reply({ result: { result: { value: JSON.stringify('reloaded') } } });
      } else if (expr.includes('/api/videos/')) {
        const ids = JSON.parse(expr.match(/for \(const id of (\[.*?\])\)/s)[1]);
        reply({ result: { result: { value: JSON.stringify({ results: page(ids) }) } } });
      } else if (expr.includes('auth0spajs')) {
        if (!sawReal) {
          reply({ result: { result: {}, exceptionDetails: { exception: { description: SECURITY_DESC }, text: 'Uncaught' } } });
        } else {
          reply({ result: { result: { value: evalLoginExpr(expr, login) } } });
        }
      } else if (expr.includes('location.origin')) {
        readyPolls += 1;
        if (readyPolls <= nullReads) {
          reply({ result: { result: { value: JSON.stringify({ origin: 'null', ready: 'complete' }) } } });
        } else {
          sawReal = true;
          reply({ result: { result: { value: JSON.stringify({ origin: 'https://app.pitchlane.com', ready: 'complete' }) } } });
        }
      } else {
        throw new Error(`unerwarteter Ausdruck: ${expr.slice(0, 60)}`);
      }
    }
    close() {}
  };
}

function fakeWSLoginAnswer({ answer }) {
  // Antwortet auf LOGIN_EXPR mit dem vorgegebenen CDP-Payload (ohne id);
  // READY_EXPR meldet Pitchlane bereit.
  const sent = [];
  return class FakeWS {
    static sent = sent;
    constructor(url) {
      this.url = url;
      queueMicrotask(() => this.onopen?.());
    }
    send(raw) {
      const msg = JSON.parse(raw);
      sent.push(msg);
      const expr = msg.params?.expression ?? '';
      let payload;
      if (expr.includes('auth0spajs')) {
        payload = answer;
      } else if (expr.includes('location.origin')) {
        payload = { result: { result: { value: JSON.stringify({ origin: 'https://app.pitchlane.com', ready: 'complete' }) } } };
      } else {
        throw new Error(`unerwarteter Ausdruck: ${expr.slice(0, 60)}`);
      }
      queueMicrotask(() => this.onmessage?.({ data: JSON.stringify({ id: msg.id, ...payload }) }));
    }
    close() {}
  };
}

test('Leertab Job: 2× origin null, dann Pitchlane – Löschungen laufen, Exit 0', async () => {
  const jobs = [
    { id: 1, video: 'AbC1234567-_XY', campaign: 'c1', shortId: 's1' },
    { id: 2, video: 'Zz9182736455ab', campaign: 'c1', shortId: 's2' },
  ];
  const { execFn, calls } = fakeExecA1l({ exported: jobs });
  const { fetchFn, calls: web } = fakeFetch();
  const fresh = auth0Store(Math.floor(NOW / 1000) + 3600);
  const WS = fakeWSEmptyStart({ nullReads: 2, login: fresh, page: (ids) => ids.map((video) => ({ video, status: 200, body: 'OK' })) });
  const out = logger();
  const code = await runJobs({ ssh: 'ssh host /opt/x.py', execFn, fetchFn, WS, nowMs: NOW, waitMs: 500, pollMs: 5, ...out });
  assert.equal(code, 0);
  const readyPolls = WS.sent.filter((m) => {
    const e = m.params.expression;
    return e.includes('location.origin') && !e.includes('auth0spajs');
  });
  assert.ok(readyPolls.length >= 3);
  const report = calls.find((c) => c.argv[c.argv.length - 1] === 'queue-report');
  assert.ok(report);
  assert.deepEqual(JSON.parse(report.input), [
    { id: 1, status: 200, body: 'OK' },
    { id: 2, status: 200, body: 'OK' },
  ]);
  assert.ok(!calls.some((c) => c.argv[c.argv.length - 1] === 'air-login-fehlt'));
  assert.ok(out.lines.some((l) => l === 'pitchlane_delete: 2/2 Videos gelöscht'));
  assert.ok(web.some((c) => c.url.includes('/json/close/')));
});

test('Leertab Leerlauf: 2× origin null, dann Pitchlane – Stempel, keine Fehlermeldung', async () => {
  const { execFn, calls } = fakeExecA1l({ exported: [] });
  const { fetchFn, calls: web } = fakeFetch();
  const fresh = auth0Store(Math.floor(NOW / 1000) + 3600);
  const WS = fakeWSEmptyStart({ nullReads: 2, login: fresh, page: (ids) => [] });
  const fs = memFs();
  const out = logger();
  const code = await runJobs({
    ssh: 'ssh host /opt/x.py', execFn, fetchFn, WS, loginStatePath: LOGIN_PATH, nowMs: NOW, fs, settleMs: 1, waitMs: 500, pollMs: 5, ...out,
  });
  assert.equal(code, 0);
  assert.deepEqual(JSON.parse(fs.store.get(LOGIN_PATH)), { checked_at: NOW });
  assert.ok(!calls.some((c) => c.argv[c.argv.length - 1] === 'air-login-fehlt'));
  assert.ok(out.lines.some((l) => l === 'pitchlane_delete: keine offenen Aufträge'));
  assert.ok(!out.lines.some((l) => l.includes('scheiterte')));
  assert.ok(web.some((c) => c.url.includes('/json/close/')));
});

test('Leertab Timeout: nur origin null – „Tab wurde nicht bereit“, kein air-login-fehlt', async () => {
  const jobs = [{ id: 1, video: 'AbC1234567-_XY', campaign: 'c1', shortId: 's1' }];
  const { execFn, calls } = fakeExecA1l({ exported: jobs });
  const { fetchFn, calls: web } = fakeFetch();
  const WS = fakeWSEmptyStart({ nullReads: Infinity, login: auth0Store(null), page: (ids) => [] });
  const logs = [];
  const errs = [];
  const code = await runJobs({
    ssh: 'ssh host /opt/x.py', execFn, fetchFn, WS, nowMs: NOW, waitMs: 50, pollMs: 5,
    log: (v) => logs.push(String(v)), err: (v) => errs.push(String(v)),
  });
  assert.notEqual(code, 0);
  assert.ok(errs.some((l) => l === 'pitchlane_delete: Löschen scheiterte (Tab wurde nicht bereit)'));
  assert.ok(!calls.some((c) => c.argv[c.argv.length - 1] === 'air-login-fehlt'));
  assert.ok(!calls.some((c) => c.argv[c.argv.length - 1] === 'queue-report'));
  assert.ok(WS.sent.every((m) => !m.params.expression.includes('/api/videos/')));
  assert.ok(web.some((c) => c.url.includes('/json/close/')));
});

test('Leertab evaluateTab: nennt die CDP-Ursache, höchstens 160 Zeichen, nie Ausdruck oder Token', async () => {
  const jobs = [{ id: 1, video: 'AbC1234567-_XY', campaign: 'c1', shortId: 's1' }];
  const desc = "SecurityError: Failed to read the 'localStorage' property from 'Window': Access is denied for this document. " + 'x'.repeat(100);
  assert.ok(desc.length > 160);
  const cases = [
    [{ result: { result: {}, exceptionDetails: { exception: { description: desc }, text: 'Uncaught' } } }, 'SecurityError: Failed to read', 160],
    [{ result: { result: {}, exceptionDetails: { text: 'Uncaught TypeError: x is null' } } }, 'Uncaught TypeError: x is null', null],
    [{ error: { message: 'No target with given id' } }, 'No target with given id', null],
  ];
  for (const [answer, needle, maxLen] of cases) {
    const { execFn, calls } = fakeExecA1l({ exported: jobs });
    const { fetchFn } = fakeFetch();
    const WS = fakeWSLoginAnswer({ answer });
    const errs = [];
    const code = await runJobs({
      ssh: 'ssh host /opt/x.py', execFn, fetchFn, WS, nowMs: NOW, waitMs: 100, pollMs: 5,
      log: () => {}, err: (v) => errs.push(String(v)),
    });
    assert.notEqual(code, 0);
    const line = errs.find((l) => l.includes('CDP: leere Antwort'));
    assert.ok(line);
    assert.match(line, /CDP: leere Antwort \(/);
    assert.ok(line.includes(needle));
    if (maxLen) {
      const cause = line.match(/\(([^()]*)\)\)$/)[1];
      assert.equal(cause.length, maxLen);
      assert.ok(cause.startsWith('SecurityError: '));
    }
    assert.doesNotMatch(line, /SECRET-AUTH0-TOKEN/);
    assert.doesNotMatch(line, /auth0spajs/);
    assert.ok(!calls.some((c) => c.argv[c.argv.length - 1] === 'air-login-fehlt'));
    assert.ok(!calls.some((c) => c.argv[c.argv.length - 1] === 'queue-report'));
  }
});

test('Leertab evaluateTab: ohne Details exakt „CDP: leere Antwort“', async () => {
  const jobs = [{ id: 1, video: 'AbC1234567-_XY', campaign: 'c1', shortId: 's1' }];
  const { execFn } = fakeExecA1l({ exported: jobs });
  const { fetchFn } = fakeFetch();
  const WS = fakeWSLoginAnswer({ answer: { result: { result: {} } } });
  const errs = [];
  const code = await runJobs({
    ssh: 'ssh host /opt/x.py', execFn, fetchFn, WS, nowMs: NOW, waitMs: 100, pollMs: 5,
    log: () => {}, err: (v) => errs.push(String(v)),
  });
  assert.notEqual(code, 0);
  assert.ok(errs.some((l) => l === 'pitchlane_delete: Löschen scheiterte (CDP: leere Antwort)'));
});
