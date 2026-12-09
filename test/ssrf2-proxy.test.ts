import { test } from 'node:test';
import assert from 'node:assert/strict';
import { createServer, request as httpRequest, type Server } from 'node:http';
import { connect as netConnect } from 'node:net';
import type { LookupAddress } from 'node:dns';
import { startSsrfProxy, type WebsiteLookup } from '../src/render.js';

// SSRF2 K1: Proxy fällt auf weitere geprüfte Adressen zurück (IPv6/IPv4).
// Kein Browser; ALLOW_PRIVATE_WEBSITES=1 erlaubt 127.0.0.1 als erreichbares
// Ziel hinter einer unerreichbaren öffentlichen Adresse (TEST-NET).

const UNERREICHBAR_V4 = '192.0.2.1';
const UNERREICHBAR_V4_ZWEI = '192.0.2.2';
const UNERREICHBAR_V6 = '2001:db8::1';
const LOKAL = '127.0.0.1';

async function ursprung(body = 'fallback-ok'): Promise<{ server: Server; port: number; close: () => Promise<void> }> {
  const server = createServer((_req, res) => { res.writeHead(200, { 'content-type': 'text/plain' }); res.end(body); });
  await new Promise<void>(resolve => server.listen(0, LOKAL, resolve));
  const port = (server.address() as { port: number }).port;
  return { server, port, close: () => new Promise<void>((resolve, reject) => server.close(error => error ? reject(error) : resolve())) };
}

function httpViaProxy(proxyPort: number, zielUrl: string): Promise<{ status: number | undefined; body: string }> {
  return new Promise((resolve, reject) => {
    const req = httpRequest({ host: LOKAL, port: proxyPort, method: 'GET', path: zielUrl, agent: false }, res => {
      let body = '';
      res.on('data', chunk => { body += chunk; });
      res.on('end', () => resolve({ status: res.statusCode, body }));
    });
    req.on('error', reject);
    req.setTimeout(5000, () => req.destroy(new Error('client-timeout')));
    req.end();
  });
}

function connectViaProxy(proxyPort: number, host: string, port: number): Promise<{ tunnel: boolean; body: string }> {
  return new Promise((resolve, reject) => {
    const socket = netConnect(proxyPort, LOKAL);
    let puffer = '';
    let tunnel = false;
    const timer = setTimeout(() => { socket.destroy(); reject(new Error('client-timeout')); }, 5000);
    socket.on('error', () => {});
    socket.on('connect', () => socket.write(`CONNECT ${host}:${port} HTTP/1.1\r\nHost: ${host}:${port}\r\n\r\n`));
    socket.on('data', chunk => {
      puffer += chunk.toString('utf8');
      if (!tunnel && puffer.includes('\r\n\r\n')) {
        if (!puffer.startsWith('HTTP/1.1 200')) { clearTimeout(timer); socket.destroy(); resolve({ tunnel: false, body: '' }); return; }
        tunnel = true;
        puffer = '';
        socket.write(`GET / HTTP/1.1\r\nHost: ${host}\r\nConnection: close\r\n\r\n`);
      }
    });
    socket.on('close', () => {
      clearTimeout(timer);
      if (!tunnel) { resolve({ tunnel: false, body: '' }); return; }
      resolve({ tunnel: true, body: puffer });
    });
  });
}

async function mitProxy(lookup: WebsiteLookup, optionen: { proAdresseMs: number; gesamtMs: number }, arbeit: (port: number) => Promise<void>): Promise<void> {
  const proxy = await startSsrfProxy(lookup, optionen);
  try { await arbeit(proxy.port); }
  finally {
    proxy.server.closeAllConnections();
    await new Promise<void>(resolve => proxy.server.close(() => resolve()));
  }
}

function lookupFuer(host: string, adressen: LookupAddress[]): WebsiteLookup {
  return async (name: string) => {
    if (name !== host) throw new Error(`unexpected lookup: ${name}`);
    return adressen;
  };
}

test('HTTP fällt auf zweite geprüfte Adresse zurück (K1)', async () => {
  const vorher = process.env.ALLOW_PRIVATE_WEBSITES;
  process.env.ALLOW_PRIVATE_WEBSITES = '1';
  const ziel = await ursprung();
  try {
    await mitProxy(lookupFuer('fallback.invalid', [{ address: UNERREICHBAR_V4, family: 4 }, { address: LOKAL, family: 4 }]), { proAdresseMs: 100, gesamtMs: 1000 }, async proxyPort => {
      const antwort = await httpViaProxy(proxyPort, `http://fallback.invalid:${ziel.port}/`);
      assert.equal(antwort.status, 200);
      assert.equal(antwort.body, 'fallback-ok');
    });
  } finally {
    await ziel.close();
    if (vorher === undefined) delete process.env.ALLOW_PRIVATE_WEBSITES; else process.env.ALLOW_PRIVATE_WEBSITES = vorher;
  }
});

test('CONNECT fällt auf zweite geprüfte Adresse zurück (K1)', async () => {
  const vorher = process.env.ALLOW_PRIVATE_WEBSITES;
  process.env.ALLOW_PRIVATE_WEBSITES = '1';
  const ziel = await ursprung();
  try {
    await mitProxy(lookupFuer('fallback.invalid', [{ address: UNERREICHBAR_V4, family: 4 }, { address: LOKAL, family: 4 }]), { proAdresseMs: 100, gesamtMs: 1000 }, async proxyPort => {
      const antwort = await connectViaProxy(proxyPort, 'fallback.invalid', ziel.port);
      assert.equal(antwort.tunnel, true);
      assert.match(antwort.body, /fallback-ok/);
    });
  } finally {
    await ziel.close();
    if (vorher === undefined) delete process.env.ALLOW_PRIVATE_WEBSITES; else process.env.ALLOW_PRIVATE_WEBSITES = vorher;
  }
});

test('v6 vorn fällt auf v4 zurück (K1)', async () => {
  const vorher = process.env.ALLOW_PRIVATE_WEBSITES;
  process.env.ALLOW_PRIVATE_WEBSITES = '1';
  const ziel = await ursprung();
  try {
    await mitProxy(lookupFuer('fallback.invalid', [{ address: UNERREICHBAR_V6, family: 6 }, { address: LOKAL, family: 4 }]), { proAdresseMs: 100, gesamtMs: 1000 }, async proxyPort => {
      const http = await httpViaProxy(proxyPort, `http://fallback.invalid:${ziel.port}/`);
      assert.equal(http.status, 200);
      assert.equal(http.body, 'fallback-ok');
      const tunnel = await connectViaProxy(proxyPort, 'fallback.invalid', ziel.port);
      assert.equal(tunnel.tunnel, true);
      assert.match(tunnel.body, /fallback-ok/);
    });
  } finally {
    await ziel.close();
    if (vorher === undefined) delete process.env.ALLOW_PRIVATE_WEBSITES; else process.env.ALLOW_PRIVATE_WEBSITES = vorher;
  }
});

test('alle Adressen unerreichbar scheitert sauber innert Gesamtlimit (K1)', async () => {
  delete process.env.ALLOW_PRIVATE_WEBSITES;
  await mitProxy(lookupFuer('down.invalid', [{ address: UNERREICHBAR_V4, family: 4 }, { address: UNERREICHBAR_V4_ZWEI, family: 4 }]), { proAdresseMs: 100, gesamtMs: 800 }, async proxyPort => {
    const startHttp = Date.now();
    const antwort = await httpViaProxy(proxyPort, 'http://down.invalid:81/');
    assert.equal(antwort.status, 502);
    assert.ok(Date.now() - startHttp < 2000, `http dauerte ${Date.now() - startHttp}ms`);
    const startConnect = Date.now();
    const tunnel = await connectViaProxy(proxyPort, 'down.invalid', 81);
    assert.equal(tunnel.tunnel, false);
    assert.ok(Date.now() - startConnect < 2000, `connect dauerte ${Date.now() - startConnect}ms`);
  });
});

test('Liste mit privater Adresse bleibt komplett gesperrt (K1)', async () => {
  delete process.env.ALLOW_PRIVATE_WEBSITES;
  await mitProxy(lookupFuer('gemischt.invalid', [{ address: '93.184.216.34', family: 4 }, { address: '10.0.0.5', family: 4 }]), { proAdresseMs: 100, gesamtMs: 800 }, async proxyPort => {
    const antwort = await httpViaProxy(proxyPort, 'http://gemischt.invalid:81/');
    assert.equal(antwort.status, 403);
    const tunnel = await connectViaProxy(proxyPort, 'gemischt.invalid', 81);
    assert.equal(tunnel.tunnel, false);
  });
});
