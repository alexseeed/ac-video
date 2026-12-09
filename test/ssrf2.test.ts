import { test } from 'node:test';
import assert from 'node:assert/strict';
import type { LookupAddress } from 'node:dns';
import { anfrageErlaubt, anfrageGrund, privateAdresse } from '../src/render.js';

// SSRF2-Einheitentests (ohne Browser): NAT64-Sperre und DNS-Diagnose.
delete process.env.ALLOW_PRIVATE_WEBSITES;

test('privateAdresse sperrt NAT64 mit eingebetteter privater IPv4 (SSRF2)', () => {
  const faelle: [string, boolean][] = [
    // Eingebettet privat -> gesperrt.
    ['64:ff9b::0a00:0005', true], // 10.0.0.5
    ['64:ff9b::c0a8:1', true], // 192.168.0.1
    ['64:ff9b::ac10:5', true], // 172.16.0.5
    ['64:ff9b::7f00:1', true], // 127.0.0.1
    ['64:ff9b::a9fe:a9fe', true], // 169.254.169.254
    ['64:ff9b::', true], // 0.0.0.0
    ['64:ff9b::10.0.0.5', true], // gepunktete Schreibweise
    ['64:FF9B::C0A8:1', true], // Grossschreibung
    ['64:ff9b:0:0:0:0:c0a8:1', true], // ausgeschrieben
    // Eingebettet oeffentlich -> erlaubt (NAT64 ist legitime Uebergangstechnik).
    ['64:ff9b::0808:0808', false], // 8.8.8.8
    ['64:ff9b::5db8:d822', false], // 93.184.216.34
    // Andere Praefixe sind kein Well-known-NAT64.
    ['64:ff9b:1::c0a8:1', false],
    ['2001:db8::c0a8:1', false],
  ];
  for (const [ip, erwartet] of faelle) assert.equal(privateAdresse(ip), erwartet, ip);
});

test('anfrageGrund nennt dns statt privat bei DNS-Fehler (SSRF2)', async () => {
  const nurOeffentlich = async (): Promise<LookupAddress[]> => [{ address: '93.184.216.34', family: 4 }];
  const einePrivat = async (): Promise<LookupAddress[]> => [{ address: '93.184.216.34', family: 4 }, { address: '10.0.0.5', family: 4 }];
  const fehler = async (): Promise<LookupAddress[]> => { throw Object.assign(new Error('getaddrinfo ENOTFOUND firma.example'), { code: 'ENOTFOUND' }); };
  const verboten = async (): Promise<LookupAddress[]> => { throw new Error('lookup darf nicht aufgerufen werden'); };
  const leer = async (): Promise<LookupAddress[]> => [];

  assert.equal(await anfrageGrund('https://firma.example/', nurOeffentlich), 'erlaubt');
  assert.equal(await anfrageGrund('https://firma.example/', einePrivat), 'privat');
  assert.equal(await anfrageGrund('https://firma.example/', fehler), 'dns');
  assert.equal(await anfrageGrund('https://firma.example/', leer), 'dns');
  assert.equal(await anfrageGrund('https://8.8.8.8/', verboten), 'erlaubt');
  assert.equal(await anfrageGrund('https://10.0.0.5/', verboten), 'privat');
  assert.equal(await anfrageGrund('https://[64:ff9b::c0a8:1]/', verboten), 'privat');
  assert.equal(await anfrageGrund('https://[64:ff9b::0808:0808]/', verboten), 'erlaubt');
  assert.equal(await anfrageGrund('data:image/png;base64,iVBORw0KGgo=', verboten), 'erlaubt');
  assert.equal(await anfrageGrund('file:///etc/passwd', verboten), 'privat');
  assert.equal(await anfrageGrund('keine-url', verboten), 'privat');
  assert.equal(await anfrageGrund('http://daten.local/', verboten), 'privat');

  // anfrageErlaubt bleibt das boolesche Gegenstueck.
  assert.equal(await anfrageErlaubt('https://firma.example/', nurOeffentlich), true);
  assert.equal(await anfrageErlaubt('https://firma.example/', fehler), false);
  assert.equal(await anfrageErlaubt('https://firma.example/', leer), false);
});
