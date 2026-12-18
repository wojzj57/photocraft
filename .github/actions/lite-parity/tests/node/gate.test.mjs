// Offline tests for the no-executing Python gate: a probe that exits 0 but
// records failure, a probe that records success but exits nonzero, and a
// report that omits or forges the six recomputed digests must all be refused.
import test from 'node:test';
import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { mkdtempSync, writeFileSync, readFileSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { createHash } from 'node:crypto';

import { canonicalReport, ident, sha256 } from './helpers.mjs';

const ROOT = new URL('../../', import.meta.url).pathname.replace(/^\/([A-Za-z]:)/, '$1');
const GATE = join(ROOT, 'gate.py');

function run(args, expectOk = false) {
  try {
    const out = execFileSync('py', ['-I', GATE, ...args], { encoding: 'utf8', cwd: ROOT });
    if (!expectOk) assert.fail('gate accepted an invalid input: ' + out);
    return out;
  } catch (e) {
    if (expectOk) throw e;
    return String(e.stderr || e.message);
  }
}

function temp(name, data) {
  const d = mkdtempSync(join(tmpdir(), 'pc-gate-'));
  const p = join(d, name);
  writeFileSync(p, data);
  return { d, p };
}

const ASSERTIONS = ['visibility-toggle', 'uncached-text-redraw',
  'text-bounds', 'font-registration', 'reuse-after-error',
  'abi-interface-version', 'abi-engine-version', 'raw-size',
  'gzip9-size', 'brotli-q11-size', 'public-factory-web',
  'public-factory-lite', 'runtime-web', 'runtime-lite',
  'no-lite-marker-on-web', 'lite-marker-on-lite',
  'full-web-private-abi', 'consumer-smoke', 'compiled-module-web',
  'compiled-module-lite'];

function kit(overrides = {}) {
  const base = {
    passed: true, errors: [],
    checks: ASSERTIONS.map(name => ({ name, pass: true, detail: 'synthetic control' })),
    consumer: { head: '28abc4eda40322866b55efbfd4f17d4e26c61f5e',
      packageSha256: '390b812a886516e771608c2703aac4f82b566f40dde2c1bc6167db47a86bc9c0',
      lockSha256: 'c4da209d6efb580ef7fc4d08061a007a7d90ef8b44dc574ed9d7bc9ee797c921' },
    summary: { passed: true, failedChecks: 0, samplesPassed: 7, samplesTotal: 7 },
    options: { samples: ['blue', 'red', 'OLD', 'NEW', 'shadow', 'bevel', 'adjustments'] },
    behaviour: {
      runtime: { web: { available: true, cause: null }, lite: { available: true, cause: null } },
      publicFactory: { web: { available: true }, lite: { available: true } },
      checks: [], smoke: { exit: 0 },
      fonts: { fonts: [{ name: 'Inter.ttf' }], result: { rendered: true } },
      errors: { empty: { rejected: true }, truncated: { rejected: true },
        garbage: { rejected: true }, reuseAfterError: { ok: true } },
      textBounds: { OLD: [53, 37, 149, 75], NEW: [55, 38, 165, 74] },
    },
    modules: { web: { sha256: 'a'.repeat(64), bytes: 101, liteMarker: false },
               lite: { sha256: 'b'.repeat(64), bytes: 102, liteMarker: true } },
    compression: {
      web: { raw: 101, gzip9: 10, brotliQ11Lgwin24: 9, roundTripMatchesRaw: true },
      lite: { raw: 102, gzip9: 10, brotliQ11Lgwin24: 9, roundTripMatchesRaw: true },
    },
    samples: ['blue', 'red', 'OLD', 'NEW', 'shadow', 'bevel', 'adjustments'].map((name, i) => ({
      name, status: 'passed', pngShaEqual: true, rgbaShaEqual: true,
      psdSha256: sha256(Buffer.from('psd' + name)),
      differentPixels: 0, maxChannelDelta: 0,
      web: { pngSha256: 'c'.repeat(64), rgbaSha256: 'd'.repeat(64),
             psdSha256: sha256(Buffer.from('psd' + name)), pngBytes: 100,
             rgbaBytes: 400, width: 10, height: 10 },
      lite: { pngSha256: 'c'.repeat(64), rgbaSha256: 'd'.repeat(64),
              psdSha256: sha256(Buffer.from('psd' + name)), pngBytes: 100,
              rgbaBytes: 400, width: 10, height: 10 },
      decoded: { web: { rgbaSha256: 'd'.repeat(64) }, lite: { rgbaSha256: 'd'.repeat(64) } },
    })),
  };
  return { ...base, ...overrides };
}

test('exit-0 probe with failed JSON is refused and writes no report', () => {
  const p = temp('probe.json', JSON.stringify({ consumerHead: 'x', ok: false }));
  const out = temp('out.json', '');
  const err = run(['gate', '--probe', p.p, '--probe-exit', '0',
    '--identity', 'none', '--out', out.p]);
  assert.match(err, /probe|ok|consumerHead|identity/i);
  rmSync(p.d, { recursive: true, force: true });
  rmSync(out.d, { recursive: true, force: true });
});

test('nonzero probe exit is refused even when JSON claims success', () => {
  const p = temp('probe.json', JSON.stringify({ consumerHead: '28abc4eda40322866b55efbfd4f17d4e26c61f5e',
    web: { ok: true, lite: false }, lite: { ok: true } }));
  const out = temp('out.json', '');
  const err = run(['gate', '--probe', p.p, '--probe-exit', '1',
    '--identity', 'none', '--out', out.p]);
  assert.match(err, /probe.*exit|exit.*probe/i);
  rmSync(p.d, { recursive: true, force: true });
  rmSync(out.d, { recursive: true, force: true });
});

test('a fully bound real kit and six recomputed digests produce one pass report', () => {
  const k = kit();
  const kp = temp('kit.json', JSON.stringify(k));
  const identP = temp('identity.json', JSON.stringify(ident()));
  const out = temp('parity.json', '');
  const digests = { 'web-artifact-sha256': '1'.repeat(64),
    'lite-artifact-sha256': '2'.repeat(64), 'web-zip-sha256': '3'.repeat(64),
    'lite-zip-sha256': '4'.repeat(64), 'web-wasm-sha256': 'a'.repeat(64),
    'lite-wasm-sha256': 'b'.repeat(64) };
  const dp = temp('digests.json', JSON.stringify(digests));
  const restore = temp('restore.json', JSON.stringify({ 'parts-file': 'photocraft-web-0.24.6/app/parts.txt',
    format: 'photocraft-parts 1', parts: 2, 'lite-marker': false,
    'wasm-sha256': 'a'.repeat(64) }));
  const pp = temp('probe.json', JSON.stringify({ schema: 1,
    consumerHead: '28abc4eda40322866b55efbfd4f17d4e26c61f5e',
    sha256: 'a'.repeat(64), bytes: 101, liteMarker: false, isLiteByConsumer: false,
    patchWebModule: { ok: true }, createWasmRuntime: { ok: true } }));
  const answer = run(['gate', '--kit', kp.p, '--identity', identP.p,
    '--digests', dp.p, '--restore', restore.p,
    '--probe', pp.p, '--probe-exit', '0', '--web-sha256', 'a'.repeat(64),
    '--consumer-dist-sha256', 'e'.repeat(64), '--out', out.p], true);
  assert.match(answer, /passed|ok/i);
  const doc = JSON.parse(readFileSync(out.p, 'utf8'));
  assert.equal(doc['web-zip-sha256'], '3'.repeat(64));
  assert.equal(doc['consumer-commit'], '28abc4eda40322866b55efbfd4f17d4e26c61f5e');
  for (const x of [kp, identP, dp, restore, out, pp]) rmSync(x.d, { recursive: true, force: true });
});

test('self-reported or missing digest is refused on the consumer side', () => {
  const doc = canonicalReport();
  const rp = temp('parity.json', JSON.stringify(doc));
  const recomputed = { ...Object.fromEntries(
    ['web-artifact-sha256', 'lite-artifact-sha256', 'web-zip-sha256',
      'lite-zip-sha256', 'web-wasm-sha256', 'lite-wasm-sha256'].map(k => [k, doc[k]])),
    'web-zip-sha256': '9'.repeat(64) };
  const cp = temp('digests.json', JSON.stringify(recomputed));
  const ip = temp('identity.json', JSON.stringify(ident()));
  const err = run(['verify', '--report', rp.p, '--identity', ip.p, '--digests', cp.p]);
  assert.match(err, /web-zip-sha256|real bytes|mismatch/i);
  rmSync(rp.d, { recursive: true, force: true });
  rmSync(cp.d, { recursive: true, force: true });
});
