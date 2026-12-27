// Real-format positive/negative tests for the Node bounded ZIP readers.
// Small synthetic in-memory archives only; no external evidence path.
import test from 'node:test';
import assert from 'node:assert/strict';
import { gzipSync } from 'node:zlib';
import { readFileSync } from 'node:fs';
import { execFileSync } from 'node:child_process';
import { mkdtempSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import * as kit from '../../zip.mjs';

const MAGIC = Buffer.from('0061736d01000000', 'hex');
const tinyWasm = marker => {
  const n = Buffer.from(marker || '');
  const e = Buffer.concat([Buffer.from([n.length]), n, Buffer.from([0, 0])]);
  return Buffer.concat([MAGIC, Buffer.from([7, e.length + 1, 1]), e]);
};
const crc = b => { let c = 0xffffffff; for (const x of b) { c ^= x; for (let k = 0; k < 8; k++) c = c & 1 ? (c >>> 1) ^ 0xedb88320 : c >>> 1; } return (c ^ 0xffffffff) >>> 0; };
const deflateRaw = data => {
  const d = mkdtempSync(join(tmpdir(), 'pc-fmt-'));
  const p = join(d, 'r'); writeFileSync(p, data);
  try { return execFileSync('py', ['-c', 'import sys,zlib;c=zlib.compressobj(9,zlib.DEFLATED,-15);sys.stdout.buffer.write(c.compress(open(sys.argv[1],"rb").read())+c.flush())', p]); }
  finally { rmSync(d, { recursive: true, force: true }); }
};

/** Info-ZIP site ZIP with directory rows, dotfiles, boot and ordered parts. */
function infoZip(opts = {}) {
  const root = 'photocraft-web-0.24.6/';
  const stem = 'photocraft-web-testsynth';
  const gz = gzipSync(opts.wasm || tinyWasm(), { mtime: 0 });
  const parts = opts.parts || ['aa'];
  const n = parts.length, chunk = Math.ceil(gz.length / n) || 1;
  const names = parts.map(s => stem + '.part-' + s);
  const blobs = {};
  for (const d of [root, root + 'app/', root + 'snippets/', root + 'snippets/eframe-d31a8450ea12dfc1/']) blobs[d] = { data: Buffer.alloc(0), dir: true };
  blobs[root + 'index.html'] = { data: Buffer.from('boot') };
  blobs[root + '.htaccess'] = { data: Buffer.from('# sample') };
  blobs[root + 'photocraft-web-boot-a84ceaca6ab37a7e_bg.wasm'] = { data: tinyWasm('boot_export') };
  blobs[root + 'snippets/eframe-d31a8450ea12dfc1/inline0.js'] = { data: Buffer.from('// snippet') };
  blobs[root + 'app/parts.txt'] = { data: Buffer.from('photocraft-parts 1\n' + names.map(x => x + '\n').join('')) };
  parts.forEach((_, i) => { blobs[root + 'app/' + names[i]] = { data: gz.subarray(i * chunk, (i + 1) * chunk), store: true }; });
  return zipBuf(blobs);
}

function zipBuf(entries, opts = {}) {
  const locals = [], centrals = [];
  let offset = 0;
  const order = Object.entries(entries);
  for (const [name, rec] of order) {
    const data = rec.data;
    const method = rec.dir ? 0 : (rec.store ? 0 : 8);
    const comp = method === 8 ? deflateRaw(data) : data;
    const raw = Buffer.from(name, 'utf8');
    const local = Buffer.alloc(30);
    local.writeUInt32LE(0x04034b50, 0); local.writeUInt16LE(20, 4);
    local.writeUInt16LE(method, 8); local.writeUInt32LE(crc(data), 14);
    local.writeUInt32LE(comp.length, 18); local.writeUInt32LE(data.length, 22);
    local.writeUInt16LE(raw.length, 26);
    locals.push(local, raw, comp);
    const central = Buffer.alloc(46);
    central.writeUInt32LE(0x02014b50, 0); central.writeUInt16LE(20, 4);
    central.writeUInt16LE(20, 6); central.writeUInt16LE(method, 10);
    central.writeUInt32LE(crc(data), 16); central.writeUInt32LE(comp.length, 20);
    central.writeUInt32LE(data.length, 24); central.writeUInt16LE(raw.length, 28);
    central.writeUInt32LE(((rec.dir ? 0o40755 : 0o100644) << 16) >>> 0, 38);
    central.writeUInt32LE(offset, 42);
    centrals.push(central, raw);
    offset += 30 + raw.length + comp.length;
  }
  const cd = Buffer.concat(centrals), eocd = Buffer.alloc(22);
  eocd.writeUInt32LE(0x06054b50, 0);
  eocd.writeUInt16LE(order.length, 8); eocd.writeUInt16LE(order.length, 10);
  eocd.writeUInt32LE(cd.length, 12); eocd.writeUInt32LE(offset, 16);
  return Buffer.concat([...locals, cd, eocd]);
}

/** Actions-style outer ZIP with flag 0x08, zero local sizes and a descriptor. */
function descriptorOuter(entries) {
  const locals = [], centrals = [];
  let offset = 0;
  for (const [name, data] of Object.entries(entries)) {
    const comp = deflateRaw(data), raw = Buffer.from(name, 'utf8');
    const local = Buffer.alloc(30);
    local.writeUInt32LE(0x04034b50, 0); local.writeUInt16LE(20, 4);
    local.writeUInt16LE(0x08, 6); local.writeUInt16LE(8, 8);
    local.writeUInt16LE(raw.length, 26);
    locals.push(local, raw, comp);
    const desc = Buffer.alloc(16);
    desc.writeUInt32LE(0x08074b50, 0); desc.writeUInt32LE(crc(data), 4);
    desc.writeUInt32LE(comp.length, 8); desc.writeUInt32LE(data.length, 12);
    locals.push(desc);
    const central = Buffer.alloc(46);
    central.writeUInt32LE(0x02014b50, 0); central.writeUInt16LE(20, 4);
    central.writeUInt16LE(20, 6); central.writeUInt16LE(0x08, 8);
    central.writeUInt16LE(8, 10); central.writeUInt32LE(crc(data), 16);
    central.writeUInt32LE(comp.length, 20); central.writeUInt32LE(data.length, 24);
    central.writeUInt16LE(raw.length, 28); central.writeUInt32LE((0o100644 << 16) >>> 0, 38);
    central.writeUInt32LE(offset, 42);
    centrals.push(central, raw);
    offset += 30 + raw.length + comp.length + 16;
  }
  const cd = Buffer.concat(centrals), eocd = Buffer.alloc(22);
  eocd.writeUInt32LE(0x06054b50, 0);
  const n = Object.keys(entries).length;
  eocd.writeUInt16LE(n, 8); eocd.writeUInt16LE(n, 10);
  eocd.writeUInt32LE(cd.length, 12); eocd.writeUInt32LE(offset, 16);
  return Buffer.concat([...locals, cd, eocd]);
}

test('Info-ZIP Web site with directories, .htaccess and boot restores app only', () => {
  const z = infoZip();
  const { wasm, info } = kit.restoreWeb(z, '0.24.6', 1 << 20);
  assert.deepEqual(wasm, tinyWasm());
  assert.equal(info.bootPresent, true);
  assert.equal(info.htaccessPresent, true);
  assert.ok(info.directoryCount >= 2);
  assert.equal(info.liteMarker, false);
});

test('descriptor outer reads the exact flat named member', () => {
  const z = descriptorOuter({ 'photocraft-web-0.24.6.zip': Buffer.from('ZIP') });
  assert.equal(kit.readFlatCarrier(z, 'photocraft-web-0.24.6.zip', 1 << 20).toString(), 'ZIP');
  assert.throws(() => kit.readFlatCarrier(z, 'other.zip', 1 << 20));
});

test('Lite four-file descriptor carrier is exact', () => {
  const names = kit.liteCarrierNames('0.24.6');
  const z = descriptorOuter(Object.fromEntries(names.map(n => [n, Buffer.from('data:' + n)])));
  const got = kit.readNamedCarrier(z, names, 1 << 20);
  assert.equal(got.size, 4);
  const bad = descriptorOuter({ a: Buffer.from('x'), b: Buffer.from('y') });
  assert.throws(() => kit.readNamedCarrier(bad, names, 1 << 20));
});

test('boot is legal but never used as the compared module', () => {
  const app = tinyWasm('app_export');
  const z = infoZip({ wasm: app });
  const { wasm } = kit.restoreWeb(z, '0.24.6', 1 << 20);
  assert.deepEqual(wasm, app);
  assert.notDeepEqual(wasm, tinyWasm('boot_export'));
});

test('missing/reordered/duplicated parts or 8-byte placeholder are refused', () => {
  for (const o of [{ parts: ['ab'] }, { parts: ['aa', 'aa'] }, { parts: ['aa', 'ac'] }]) {
    assert.throws(() => kit.restoreWeb(infoZip(o), '0.24.6', 1 << 20));
  }
  const bad = infoZip();
  // Corrupt the parts manifest to name a nonexistent part.
  const i = bad.indexOf(Buffer.from('photocraft-web-testsynth.part-aa'));
  const b = Buffer.from(bad); b.write('photocraft-web-testsynth.part-az', i, 'ascii');
  assert.throws(() => kit.restoreWeb(b, '0.24.6', 1 << 20));
});
