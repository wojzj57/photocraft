// Offline, synthetic ZIP/restore tests for the Node parity kit. No real
// artifact, consumer checkout, network or repository path is used.
import test from 'node:test';
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { gzipSync } from 'node:zlib';
import { mkdtempSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { pathToFileURL } from 'node:url';

import * as kit from '../../zip.mjs';

const sha = b => createHash('sha256').update(b).digest('hex');
const MAGIC = Buffer.from('0061736d01000000', 'hex');

function wasm(marker) {
  const name = marker ? Buffer.from(marker) : Buffer.alloc(0);
  const entry = Buffer.concat([Buffer.from([name.length]), name, Buffer.from([0, 0])]);
  const sec = Buffer.concat([Buffer.from([7, entry.length + 1, 1]), entry]);
  return Buffer.concat([MAGIC, sec]);
}

function zipBuf(entries, method = 0, meta = {}) {
  // Tiny store/deflate ZIP writer with matching local and central headers.
  // `meta` is {name: [creatorSystem, unixMode, fileType]}; the default is a
  // DOS-created regular 0100644 file with POSIX file type 0100000.
  const locals = [], centrals = [];
  let offset = 0;
  const crc = b => {
    let c = 0xffffffff;
    for (const x of b) { c ^= x; for (let k = 0; k < 8; k++) c = c & 1 ? (c >>> 1) ^ 0xedb88320 : c >>> 1; }
    return (c ^ 0xffffffff) >>> 0;
  };
  for (const [name, data] of Object.entries(entries)) {
    const raw = Buffer.from(name, 'utf8');
    const comp = method === 8 ? deflateRaw(data) : data;
    const local = Buffer.alloc(30);
    local.writeUInt32LE(0x04034b50, 0);
    local.writeUInt16LE(20, 4);
    local.writeUInt16LE(method, 8);
    local.writeUInt32LE(crc(data), 14);
    local.writeUInt32LE(comp.length, 18);
    local.writeUInt32LE(data.length, 22);
    local.writeUInt16LE(raw.length, 26);
    locals.push(local, raw, comp);
    const central = Buffer.alloc(46);
    central.writeUInt32LE(0x02014b50, 0);
    const [creator = 0, mode = 0o644, fileType = 0o100000] = meta[name] || [];
    central.writeUInt16LE(20 | (creator << 8), 4);
    central.writeUInt16LE(20, 6);
    central.writeUInt32LE((fileType | mode) * 65536 >>> 0, 38);
    central.writeUInt16LE(method, 10);
    central.writeUInt32LE(crc(data), 16);
    central.writeUInt32LE(comp.length, 20);
    central.writeUInt32LE(data.length, 24);
    central.writeUInt16LE(raw.length, 28);
    central.writeUInt32LE(offset, 42);
    centrals.push(central, raw);
    offset += 30 + raw.length + comp.length;
  }
  const cd = Buffer.concat(centrals);
  const eocd = Buffer.alloc(22);
  eocd.writeUInt32LE(0x06054b50, 0);
  eocd.writeUInt16LE(Object.keys(entries).length, 8);
  eocd.writeUInt16LE(Object.keys(entries).length, 10);
  eocd.writeUInt32LE(cd.length, 12);
  eocd.writeUInt32LE(offset, 16);
  return Buffer.concat([...locals, cd, eocd]);
}

let deflateRaw;
// node:zlib has no sync raw deflate helper here; use the sync deflate with a
// gzip-free path through the built-in zlib via a temporary file only in tests.
import { execFileSync } from 'node:child_process';
function makeDeflate(data) {
  const d = mkdtempSync(join(tmpdir(), 'pc-zip-test-'));
  const p = join(d, 'raw');
  writeFileSync(p, data);
  try {
    // Python's zlib produces a raw deflate stream, used only to BUILD a test ZIP.
    return execFileSync('py', ['-c',
      'import sys,zlib;c=zlib.compressobj(9,zlib.DEFLATED,-15);sys.stdout.buffer.write(c.compress(open(sys.argv[1],"rb").read())+c.flush())',
      p], { maxBuffer: 32 * 1024 * 1024 });
  } finally { rmSync(d, { recursive: true, force: true }); }
}
deflateRaw = makeDeflate;

function webZip(opts = {}) {
  const gz = opts.gz ?? gzipSync(wasm(), { mtime: 0 });
  const names = opts.names ?? ['photocraft-web-x.part-aa', 'photocraft-web-x.part-ab'];
  const half = Math.ceil(gz.length / 2);
  const blobs = [gz.subarray(0, half), gz.subarray(half)];
  const root = 'photocraft-web-0.24.6/';
  const entries = { [root + 'app/parts.txt']:
    Buffer.from('photocraft-parts 1\n' + names.map(n => n + '\n').join('')) };
  names.forEach((n, i) => { entries[root + 'app/' + n] = blobs[i] ?? Buffer.alloc(1); });
  return zipBuf(entries, opts.method ?? 0);
}

test('reads stored and deflated members with verified CRC', () => {
  for (const method of [0, 8]) {
    const buf = zipBuf({ 'a.txt': Buffer.from('abc'), 'dir/b.bin': Buffer.from([0, 1]) }, method);
    const got = kit.readZip(buf, { maxTotal: 1024 });
    assert.equal(got.get('a.txt').toString(), 'abc');
    assert.equal(got.get('dir/b.bin')[1], 1);
  }
});

test('rejects unsafe paths, duplicates, traversal and CRC mismatch', () => {
  for (const entries of [
    { '../evil': Buffer.from('x') }, { '/abs': Buffer.from('x') },
    { 'a\\b': Buffer.from('x') }, { 'a/../../b': Buffer.from('x') },
    { './a': Buffer.from('x') },
  ]) {
    assert.throws(() => kit.readZip(zipBuf(entries), { maxTotal: 1024 }));
  }
  const bad = zipBuf({ a: Buffer.from('abc') });
  bad.writeUInt32LE(1, 14);
  assert.throws(() => kit.readZip(bad, { maxTotal: 1024 }));
});

test('restoreWeb accepts ordered parts and one complete gzip stream', () => {
  const buf = webZip();
  const { wasm: out, info } = kit.restoreWeb(buf, '0.24.6', 1024);
  assert.deepEqual(out, wasm());
  assert.equal(info.wasm.sha256, sha(wasm()));
  assert.equal(info.format, 'photocraft-parts 1');
  assert.equal(info.liteMarker, false);
});

test('restoreWeb refuses boot, misorder, missing part or incomplete stream', () => {
  const boot = zipBuf({ 'app/parts.txt': Buffer.from('photocraft-parts 1\n'),
                        'photocraft-web_bg.wasm': wasm() });
  assert.throws(() => kit.restoreWeb(boot, '0.24.6', 1024));
  const gz = gzipSync(wasm(), { mtime: 0 });
  const cases = [
    webZip({ names: ['photocraft-web-x.part-ab', 'photocraft-web-x.part-aa'] }),
    webZip({ names: ['photocraft-web-x.part-aa'] }),
    webZip({ names: ['photocraft-web-x.part-aa', 'photocraft-web-x.part-aa'] }),
    webZip({ names: ['other.part-aa', 'photocraft-web-x.part-ab'] }),
    webZip({ gz: gz.subarray(0, gz.length - 1) }),
    webZip({ gz: Buffer.from('not a gzip stream') }),
    webZip({ gz: gzipSync(Buffer.from('12345678'), { mtime: 0 }) }),
  ];
  for (const buf of cases) assert.throws(() => kit.restoreWeb(buf, '0.24.6', 1024));
});

test('restored Web module must not carry the Lite marker', () => {
  const buf = webZip({ gz: gzipSync(wasm('engine_render_png'), { mtime: 0 }) });
  assert.throws(() => kit.restoreWeb(buf, '0.24.6', 1024));
});

const CLI = ['photocraft-lite.mjs', 'photocraft-lite.cmd',
  'photocraft-lite', 'package.json'];

function liteBlobs() {
  const root = 'photocraft-lite-0.24.6/';
  const names = ['ag-psd-photocraft_bg.wasm', 'ag-psd-photocraft.js',
    'ag-psd-photocraft.d.ts', 'ag-psd-photocraft_bg.wasm.d.ts', 'README.md',
    'manifest.json', 'LICENSE-MIT', 'LICENSE-APACHE', 'NOTICE',
    'ATTRIBUTION.md', 'licenses/OFL-Inter.txt', 'licenses/OFL-JetBrainsMono.txt',
    ...CLI];
  const blobs = { [root + names[0]]: wasm('engine_render_png') };
  for (const n of names.slice(1)) blobs[root + n] = Buffer.from('data:' + n);
  const sums = Object.entries(blobs).map(([k, v]) => `${sha(v)}  ${k.slice(root.length)}\n`).sort().join('');
  blobs[root + 'SHA256SUMS'] = Buffer.from(sums);
  return blobs;
}

function liteMeta(overrides = {}) {
  return { 'photocraft-lite-0.24.6/photocraft-lite': [3, 0o755], ...overrides };
}

test('readLiteZip verifies the exact 17 members, SHA256SUMS and launcher mode', () => {
  const blobs = liteBlobs();
  const { wasm: out, info } = kit.readLiteZip(zipBuf(blobs, 0, liteMeta()), '0.24.6');
  assert.deepEqual(out, wasm('engine_render_png'));
  assert.equal(info.memberCount, 17);
  assert.equal(info.wasmSha256, sha(out));
  assert.deepEqual(info.cliMembers, [...CLI].sort());
  assert.equal(info.cliLauncherMode, '0100755');
  const root = 'photocraft-lite-0.24.6/';
  const bad = { ...blobs, [root + 'SHA256SUMS']: Buffer.from('0'.repeat(64) + '  ag-psd-photocraft_bg.wasm\n') };
  assert.throws(() => kit.readLiteZip(zipBuf(bad, 0, liteMeta()), '0.24.6'));
});

test('readLiteZip refuses the old layout, missing CLI files, extras and sums abuse', () => {
  const root = 'photocraft-lite-0.24.6/';
  const blobs = liteBlobs();
  for (const n of CLI) {
    const missing = { ...blobs }; delete missing[root + n];
    assert.throws(() => kit.readLiteZip(zipBuf(missing, 0, liteMeta()), '0.24.6'));
  }
  const old = { ...blobs }; for (const n of CLI) delete old[root + n];
  assert.throws(() => kit.readLiteZip(zipBuf(old, 0, liteMeta()), '0.24.6'));
  assert.throws(() => kit.readLiteZip(zipBuf({ ...blobs, [root + 'extra']: Buffer.from('x') },
    0, liteMeta()), '0.24.6'));
  for (const [name, data] of Object.entries(blobs)) {
    if (name.endsWith('SHA256SUMS')) continue;
    const bad = { ...blobs, [name]: Buffer.concat([data, Buffer.from('x')]) };
    assert.throws(() => kit.readLiteZip(zipBuf(bad, 0, liteMeta()), '0.24.6'));
  }
  const sums = blobs[root + 'SHA256SUMS'].toString();
  const dup = { ...blobs, [root + 'SHA256SUMS']: Buffer.from(sums + sums.split('\n')[0] + '\n') };
  assert.throws(() => kit.readLiteZip(zipBuf(dup, 0, liteMeta()), '0.24.6'));
});

test('readLiteZip refuses a bad launcher mode, DOS creator, link and extra exec', () => {
  const root = 'photocraft-lite-0.24.6/';
  const blobs = liteBlobs();
  const cases = [
    liteMeta({ [root + 'photocraft-lite']: [3, 0o644] }),
    liteMeta({ [root + 'photocraft-lite']: [0, 0o755] }),
    liteMeta({ [root + 'photocraft-lite']: [3, 0o755, 0o120000] }),
    liteMeta({ [root + 'photocraft-lite.mjs']: [3, 0o755] }),
    // DOS creator=0 with mode=0 or with no POSIX file type.
    liteMeta({ [root + 'photocraft-lite.mjs']: [0, 0] }),
    liteMeta({ [root + 'photocraft-lite.mjs']: [0, 0o644, 0] }),
  ];
  for (const meta of cases) {
    assert.throws(() => kit.readLiteZip(zipBuf(blobs, 0, meta), '0.24.6'));
  }
});

test('canonicalJson rejects duplicate keys and trailing data', () => {
  assert.deepEqual(kit.canonicalJson('{"a":1}'), { a: 1 });
  assert.throws(() => kit.canonicalJson('{"a":1,"a":2}'));
  assert.throws(() => kit.canonicalJson('{} {}'));
});
