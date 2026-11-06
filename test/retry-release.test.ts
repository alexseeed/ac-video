import test from 'node:test';
import assert from 'node:assert/strict';
import { spawn } from 'node:child_process';
import path from 'node:path';

const script = path.resolve(import.meta.dirname, '../deploy/ac-video-retry-release.py');
const plist = path.resolve(import.meta.dirname, '../deploy/com.agentur-consulting.ac-video-retry-release.plist');

function run(args: string[]): Promise<{ code: number | null; stdout: string; stderr: string }> {
  return new Promise((resolve, reject) => {
    const child = spawn('python3', args, { stdio: ['ignore', 'pipe', 'pipe'] });
    let stdout = '', stderr = '';
    child.stdout.on('data', bytes => { stdout += bytes; });
    child.stderr.on('data', bytes => { stderr += bytes; });
    child.once('error', reject);
    child.once('exit', code => resolve({ code, stdout, stderr }));
  });
}

test('retry-release Selbsttest prüft Last, Vorrang und Freigabe ohne Netz', async () => {
  const result = await run([script, '--self-test']);
  assert.equal(result.code, 0, result.stderr);
  assert.match(result.stdout, /Selbsttest: \d+ Pruefungen bestanden/);
});

test('retry-release plist läuft alle 10 Minuten aus ~/ac-video-worker ins Log', async () => {
  const check = 'import plistlib,sys; d=plistlib.load(open(sys.argv[1],"rb")); '
    + 'assert d["Label"]=="com.agentur-consulting.ac-video-retry-release", d; assert d["StartInterval"]==600, d; '
    + 'args=d["ProgramArguments"]; assert args[0]=="/usr/bin/python3" and args[1].endswith("/ac-video-worker/app/deploy/ac-video-retry-release.py"), args; '
    + 'assert "/Volumes/" not in " ".join(args), args; '
    + 'assert d["StandardOutPath"].endswith("/ac-video-worker/data/logs/retry-release.log"), d; '
    + 'assert d["StandardErrorPath"]==d["StandardOutPath"], d';
  const result = await run(['-c', check, plist]);
  assert.equal(result.code, 0, result.stderr);
});
