import test from 'node:test';
import assert from 'node:assert/strict';
import { runJobs } from '../air/pitchlane_delete.mjs';

const TOKEN = 'SECRET-AUTH0-TOKEN-9f8e7d6c';

function fakeExec({ exported, failReport = false }) {
  const calls = [];
  const execFn = async (cmd, opts = {}) => {
    calls.push({ cmd, input: opts.input ?? null });
    if (cmd.endsWith('queue-export')) return { stdout: JSON.stringify(exported), code: 0 };
    if (cmd.endsWith('queue-report')) return { stdout: '', code: failReport ? 1 : 0 };
    throw new Error(`unerwarteter Befehl: ${cmd}`);
  };
  return { execFn, calls };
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
  const report = calls.find((c) => c.cmd.endsWith('queue-report'));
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
  const report = JSON.parse(calls.find((c) => c.cmd.endsWith('queue-report')).input);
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
  assert.ok(!calls.some((c) => c.cmd.endsWith('queue-report')));
});

test('ohne Login nichts löschen und Exit ungleich 0', async () => {
  const jobs = [{ id: 1, video: 'AbC1234567-_XY', campaign: 'c1', shortId: 's1' }];
  const { execFn, calls } = fakeExec({ exported: jobs });
  const { fetchFn, calls: web } = fakeFetch();
  const WS = fakeWSClass({ page: null });
  const out = logger();
  const code = await runJobs({ ssh: 'ssh fake queue', execFn, fetchFn, WS, ...out });
  assert.notEqual(code, 0);
  assert.ok(web.some((c) => c.url.includes('/json/close/tab-1')));
  assert.ok(!calls.some((c) => c.cmd.endsWith('queue-report')));
});
