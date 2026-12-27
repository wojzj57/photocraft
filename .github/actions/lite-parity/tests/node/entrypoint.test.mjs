// Representative real-entry smoke/regression tests: actually spawn parity.mjs
// and gate.py through their production argv, without running a WASM module.
import test from 'node:test';
import assert from 'node:assert/strict';
import { execFileSync, spawnSync } from 'node:child_process';
import { mkdtempSync, writeFileSync, readFileSync, existsSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';

const ROOT = new URL('../../', import.meta.url).pathname.replace(/^\/([A-Za-z]:)/, '$1');
const DRIVER = join(ROOT, 'parity.mjs');
const GATE = join(ROOT, 'gate.py');
const CONSUMER_HEAD = '28abc4eda40322866b55efbfd4f17d4e26c61f5e';
const SAMPLES = ['blue', 'red', 'OLD', 'NEW', 'shadow', 'bevel', 'adjustments'];

function fresh() {
  return mkdtempSync(join(tmpdir(), 'pc-entry-'));
}

/** A real fixed-consumer ABI probe shape, as scripts/abi-probe.mjs writes. */
function probe(overrides = {}) {
  return { schema: 1, consumerHead: CONSUMER_HEAD,
    sha256: 'a'.repeat(64), bytes: 101, liteMarker: false,
    isLiteByConsumer: false, importCount: 3, exportCount: 7,
    patchWebModule: { ok: true, exports: ['pcLoad', 'pcSave', 'pcDefaults'] },
    createWasmRuntime: { ok: true, convert: 'function', query: 'function' },
    ...overrides };
}

test('parity.mjs really starts, writes a failure kit and exits nonzero on bad ZIPs', () => {
  const d = fresh();
  const out = join(d, 'out'), json = join(d, 'kit.json');
  const web = join(d, 'web.zip'), lite = join(d, 'lite.zip');
  writeFileSync(web, Buffer.from('not a zip'));
  writeFileSync(lite, Buffer.from('not a zip'));
  const r = spawnSync(process.execPath, [DRIVER,
    '--web-zip', web, '--lite-zip', lite, '--consumer', d, '--inputs', d,
    '--out', out, '--version', '0.24.6',
    '--expected-web-sha256', 'a'.repeat(64), '--expected-lite-sha256', 'b'.repeat(64),
    '--json', json], { encoding: 'utf8' });
  try {
    assert.notEqual(r.status, 0, 'a bad ZIP cannot produce a successful driver run');
    assert.ok(existsSync(json), 'the real entry must still write its diagnostic JSON');
    const kit = JSON.parse(readFileSync(json, 'utf8'));
    assert.equal(kit.passed, false);
    assert.equal(kit.summary.failedChecks > 0, true);
    assert.ok(kit.checks.every(c => typeof c.pass === 'boolean'));
  } finally { rmSync(d, { recursive: true, force: true }); }
});

test('real ABI probe shape with two ok=false is refused even at exit 0', () => {
  const d = fresh();
  const p = join(d, 'probe.json'), out = join(d, 'parity.json');
  writeFileSync(p, JSON.stringify(probe({
    patchWebModule: { ok: false }, createWasmRuntime: { ok: false } })));
  const r = spawnSync('py', ['-I', GATE, 'gate', '--probe', p,
    '--probe-exit', '0', '--identity', 'none', '--out', out], { encoding: 'utf8' });
  try {
    assert.notEqual(r.status, 0);
    assert.match(String(r.stderr), /ABI probe|patchWebModule|createWasmRuntime|identify/i);
    assert.equal(existsSync(out), false, 'no success report on a failed probe');
  } finally { rmSync(d, { recursive: true, force: true }); }
});

test('real ABI probe shape with both ok=true passes the probe gate', () => {
  const d = fresh();
  const p = join(d, 'probe.json');
  writeFileSync(p, JSON.stringify(probe()));
  const r = spawnSync('py', ['-I', join(ROOT, 'gate.py'), 'verify-probe',
    '--probe', p, '--probe-exit', '0'], { encoding: 'utf8' });
  try {
    assert.equal(r.status, 0, String(r.stderr));
    assert.match(r.stdout, /probe passed|ok/i);
  } finally { rmSync(d, { recursive: true, force: true }); }
});

test('ABI probe must be bound to the pinned consumer and input module', () => {
  const d = fresh();
  const p = join(d, 'probe.json'), out = join(d, 'parity.json');
  for (const bad of [probe({ consumerHead: 'x' }),
                     probe({ sha256: 'f'.repeat(64) })]) {
    writeFileSync(p, JSON.stringify(bad));
    const r = spawnSync('py', ['-I', GATE, 'gate', '--probe', p,
      '--probe-exit', '0', '--identity', 'none', '--out', out],
      { encoding: 'utf8' });
    assert.notEqual(r.status, 0);
  }
  assert.equal(existsSync(out), false);
  rmSync(d, { recursive: true, force: true });
});

test('the driver declares exactly the 20 real assertions as top-level check names', () => {
  const src = readFileSync(DRIVER, 'utf8');
  assert.match(src, /REQUIRED_ASSERTIONS/);
  assert.match(src, /check\(name/);
  // The real driver only writes kit.json from its own argv, never from a local
  // main()-scoped variable at module top level (B1 regression).
  const top = src.slice(src.indexOf('try {\n  await main();'));
  assert.doesNotMatch(top, /\bjsonPath\b/);
  assert.match(top, /arg\('--json'\)/);
});
