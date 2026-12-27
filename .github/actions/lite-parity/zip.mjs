/** Bounded, read-only ZIP readers and full-Web restoration for the parity kit.
 *
 * No repository path, no Fork-private dependency, no network and no execution
 * of downloaded content. Node's standard library only. This module is imported
 * by parity.mjs; it is not a product/packaging tool and does not depend on
 * ag-psd.
 */
import { createHash } from 'node:crypto';
import { inflateRawSync, gunzipSync } from 'node:zlib';

export const MAX_WASM = 256 * 1024 * 1024;
export const MAX_FONT = 64 * 1024 * 1024;
export const MAX_GZIP = 256 * 1024 * 1024;
export const MAX_PARTS = 64;
const SAFE = /^[A-Za-z0-9._/-]+$/;
const PART = /^([A-Za-z0-9._-]+)\.part-([a-z]{2})$/;
const MAGIC = '0061736d01000000';

export const sha = b => createHash('sha256').update(b).digest('hex');

function crc32(bytes) {
  let c = 0xffffffff;
  for (const b of bytes) {
    c ^= b;
    for (let k = 0; k < 8; k++) c = c & 1 ? (c >>> 1) ^ 0xedb88320 : c >>> 1;
  }
  return (c ^ 0xffffffff) >>> 0;
}

function safeName(name, { allowDirectory = false, allowSlashes = true } = {}) {
  let checked = name;
  if (allowDirectory && typeof checked === 'string' && checked.endsWith('/')) {
    checked = checked.slice(0, -1);
  }
  if (typeof checked !== 'string' || !checked || !SAFE.test(checked) ||
      checked.startsWith('/') || checked.includes('\\') || checked.includes('..') ||
      checked.includes('//') || checked.startsWith('./') || checked.endsWith('/') ||
      (!allowSlashes && checked.includes('/')) ||
      checked.split('/').some(x => !x || x === '.')) {
    throw new Error('unsafe ZIP member name ' + JSON.stringify(name));
  }
}

/** Verify local and central headers, CRC and bounded expansion; return a Map.
 *
 * `allowDescriptor` accepts exactly the Actions outer-archive shape: local
 * CRC/size fields are zero and flag 0x08 is set, with a trailing 16-byte (or
 * 12-byte, no signature) data descriptor carrying the real values. The central
 * directory remains authoritative. `allowDirectories` accepts only zero-length
 * Info-ZIP `zip -r` directory rows. Inner product ZIPs pass neither option.
 */
export function readZip(buf, { maxTotal, maxMember = maxTotal,
                              allowDirectories = false, allowDescriptor = false } = {}) {
  if (!Buffer.isBuffer(buf) || !buf.length) throw new Error('empty ZIP input');
  if (!(maxTotal > 0) || buf.length > maxTotal + (1 << 20)) {
    throw new Error('ZIP input exceeds the bounded read budget');
  }
  const eocd = buf.lastIndexOf(Buffer.from([0x50, 0x4b, 0x05, 0x06]));
  if (eocd < 0 || eocd + 22 !== buf.length) throw new Error('ZIP has no canonical EOCD');
  const count = buf.readUInt16LE(eocd + 10), cdSize = buf.readUInt32LE(eocd + 12);
  const cdOffset = buf.readUInt32LE(eocd + 16);
  if (!count || count === 0xffff || cdOffset + cdSize !== eocd) {
    throw new Error('ZIP central directory is truncated or ZIP64');
  }
  const rows = [];
  let p = cdOffset;
  for (let i = 0; i < count; i++) {
    if (p + 46 > buf.length || buf.readUInt32LE(p) !== 0x02014b50) {
      throw new Error('truncated central directory header');
    }
    const flags = buf.readUInt16LE(p + 8), method = buf.readUInt16LE(p + 10);
    const crc = buf.readUInt32LE(p + 16), csize = buf.readUInt32LE(p + 20);
    const size = buf.readUInt32LE(p + 24), nlen = buf.readUInt16LE(p + 28);
    const elen = buf.readUInt16LE(p + 30), clen = buf.readUInt16LE(p + 32);
    const eattr = buf.readUInt32LE(p + 38), loff = buf.readUInt32LE(p + 42);
    const name = buf.toString('utf8', p + 46, p + 46 + nlen);
    const madeBy = buf.readUInt16LE(p + 4);
    p += 46 + nlen + elen + clen;
    const mode = (eattr >>> 16) & 0o170000;
    const isDir = name.endsWith('/') && size === 0 && csize === 0 && mode === 0o40000;
    if (isDir && !allowDirectories) throw new Error('ZIP member is a directory: ' + name);
    safeName(name, { allowDirectory: isDir });
    if (mode && mode !== 0o100000 && !isDir) {
      throw new Error('ZIP member is not a regular file: ' + name);
    }
    // Info-ZIP `zip -r` sets 0x2 for deflate's compression-level option.
    const allowedFlags = 0x02 | (allowDescriptor ? 0x08 : 0);
    if ((flags & ~allowedFlags) || ![0, 8].includes(method)) {
      throw new Error('unsupported ZIP flags or method ' + name);
    }
    if (isDir && (flags || method !== 0)) {
      throw new Error('ZIP directory entry has unsupported flags or method: ' + name);
    }
    rows.push({ name, flags, method, crc, csize, size, loff,
                descriptor: !!(flags & 0x08), directory: isDir,
                creator: madeBy >>> 8,
                mode: (eattr >>> 16) & 0o7777, fileType: mode });
  }
  if (p !== cdOffset + cdSize) throw new Error('central directory has trailing rows');
  const out = new Map(), seen = new Set(), folded = new Set();
  let total = 0;
  for (const row of rows) {
    if (seen.has(row.name) || folded.has(row.name.toLowerCase())) {
      throw new Error('duplicate or case-colliding ZIP member ' + row.name);
    }
    seen.add(row.name);
    folded.add(row.name.toLowerCase());
    const off = row.loff;
    if (off + 30 > buf.length || buf.readUInt32LE(off) !== 0x04034b50) {
      throw new Error('local header missing for ' + row.name);
    }
    const lflags = buf.readUInt16LE(off + 6), lmethod = buf.readUInt16LE(off + 8);
    const lcrc = buf.readUInt32LE(off + 14);
    let lcsize = buf.readUInt32LE(off + 18);
    const lsize = buf.readUInt32LE(off + 22), nlen = buf.readUInt16LE(off + 26);
    const elen = buf.readUInt16LE(off + 28);
    const lname = buf.toString('utf8', off + 30, off + 30 + nlen);
    const start = off + 30 + nlen + elen;
    if (lname !== row.name || lmethod !== row.method) {
      throw new Error('local/central mismatch for ' + row.name);
    }
    const allowedLocalFlags = 0x02 | (row.descriptor ? 0x08 : 0);
    if (lflags & ~allowedLocalFlags) {
      throw new Error('unsupported local flags for ' + row.name);
    }
    if (row.descriptor) {
      // The local header declares nothing; the central directory does.
      if (lcrc !== 0 || lcsize !== 0 || lsize !== 0 || (lflags & 0x08) !== 0x08) {
        throw new Error('descriptor entry declares real local sizes: ' + row.name);
      }
      lcsize = row.csize;
      let dpos = start + lcsize;
      if (dpos + 12 > buf.length) throw new Error('truncated data descriptor: ' + row.name);
      if (buf.readUInt32LE(dpos) === 0x08074b50) dpos += 4;
      if (dpos + 12 > buf.length ||
          buf.readUInt32LE(dpos) !== row.crc ||
          buf.readUInt32LE(dpos + 4) !== row.csize ||
          buf.readUInt32LE(dpos + 8) !== row.size) {
        throw new Error('data descriptor disagrees with central directory: ' + row.name);
      }
    } else if (lcrc !== row.crc || lcsize !== row.csize || lsize !== row.size) {
      throw new Error('local/central mismatch for ' + row.name);
    }
    if (start + lcsize > buf.length) throw new Error('truncated ZIP entry ' + row.name);
    if (row.directory) {
      if (lcsize || row.crc) throw new Error('ZIP directory entry is not empty: ' + row.name);
      out.set(row.name, Buffer.alloc(0));
      continue;
    }
    if (!row.size || total + row.size > maxTotal || row.size > maxMember) {
      throw new Error('ZIP expansion exceeds the bounded read budget');
    }
    total += row.size;
    const comp = buf.subarray(start, start + lcsize);
    let data;
    if (row.method === 0) {
      if (lcsize !== row.size) throw new Error('ZIP stored size mismatch ' + row.name);
      data = Buffer.from(comp);
    } else {
      data = inflateRawSync(comp, { maxOutputLength: row.size + 1 });
    }
    if (data.length !== row.size || crc32(data) !== row.crc) {
      throw new Error('ZIP CRC or size mismatch ' + row.name);
    }
    out.set(row.name, data);
  }
  return out;
}

/** The bounded central-directory rows of an already verified ZIP.

 * `readZip` always parses these rows before returning; this helper exposes
 * the same metadata (creator system, POSIX mode and file type) to callers
 * that must check a member's mode without executing or extracting it.
 */
export function readZipRows(buf) {
  if (!Buffer.isBuffer(buf) || !buf.length) throw new Error('empty ZIP input');
  const eocd = buf.lastIndexOf(Buffer.from([0x50, 0x4b, 0x05, 0x06]));
  if (eocd < 0 || eocd + 22 !== buf.length) throw new Error('ZIP has no canonical EOCD');
  const count = buf.readUInt16LE(eocd + 10), cdSize = buf.readUInt32LE(eocd + 12);
  const cdOffset = buf.readUInt32LE(eocd + 16);
  if (!count || count === 0xffff || cdOffset + cdSize !== eocd) {
    throw new Error('ZIP central directory is truncated or ZIP64');
  }
  const rows = [];
  let p = cdOffset;
  for (let i = 0; i < count; i++) {
    if (p + 46 > buf.length || buf.readUInt32LE(p) !== 0x02014b50) {
      throw new Error('truncated central directory header');
    }
    const eattr = buf.readUInt32LE(p + 38), nlen = buf.readUInt16LE(p + 28);
    const elen = buf.readUInt16LE(p + 30), clen = buf.readUInt16LE(p + 32);
    const name = buf.toString('utf8', p + 46, p + 46 + nlen);
    const mode = (eattr >>> 16) & 0o170000;
    rows.push({ name, creator: buf.readUInt16LE(p + 4) >>> 8,
                mode: (eattr >>> 16) & 0o7777, fileType: mode });
    p += 46 + nlen + elen + clen;
  }
  if (p !== cdOffset + cdSize) throw new Error('central directory has trailing rows');
  return rows;
}

/** Decode WASM export names without compiling or instantiating the module. */
export function wasmExports(bytes) {
  if (bytes.subarray(0, 8).toString('hex') !== MAGIC) throw new Error('bad WASM magic');
  let pos = 8;
  const names = new Set(), seen = new Set();
  const num = () => {
    let n = 0, shift = 0;
    for (;;) {
      if (pos >= bytes.length || shift > 28) throw new Error('invalid WASM LEB128');
      const b = bytes[pos++];
      n |= (b & 0x7f) << shift;
      shift += 7;
      if (!(b & 0x80)) return n >>> 0;
    }
  };
  while (pos < bytes.length) {
    const id = bytes[pos++], len = num(), end = pos + len;
    if (end > bytes.length) throw new Error('truncated WASM section');
    if (id !== 0) {
      if (seen.has(id)) throw new Error('duplicate WASM section');
      seen.add(id);
    }
    if (id === 7) {
      const count = num();
      for (let i = 0; i < count; i++) {
        const n = num();
        if (pos + n + 1 >= end) throw new Error('truncated WASM export');
        names.add(bytes.toString('utf8', pos, pos + n));
        pos += n;
        if (bytes[pos++] > 4) throw new Error('invalid WASM export kind');
        num();  // export index is an unsigned LEB128, often multi-byte
      }
    }
    pos = end;
  }
  if (pos !== bytes.length) throw new Error('WASM has trailing data');
  return names;
}

/** Restore the complete app WASM from a photocraft-web-<V>.zip. */
export function restoreWeb(zipBytes, version, maxWasm = MAX_WASM) {
  const root = `photocraft-web-${version}/`;
  // `packaging/web/package.sh` uses `zip -r`, which emits zero-length
  // directory entries and legal dotfiles (.htaccess, _headers), the root boot
  // module, app glue and snippets. Those are allowed to EXIST; only the ordered
  // `app/parts.txt` stream can become the compared app. Boot is never selected.
  const entries = readZip(zipBytes, { maxTotal: MAX_GZIP + 64 * 1024 * 1024,
                                      maxMember: MAX_GZIP, allowDirectories: true });
  const partsKey = root + 'app/parts.txt';
  if (!entries.has(partsKey)) throw new Error('Web ZIP has no app/parts.txt at the reviewed root');
  const boot = [];
  for (const name of entries.keys()) {
    if (!name.startsWith(root)) {
      throw new Error('Web ZIP has a member outside the reviewed root: ' + name);
    }
    if (!name.slice(root.length).includes('/') && name.endsWith('_bg.wasm')) boot.push(name);
  }
  if (boot.length > 1) throw new Error('Web ZIP has more than one root boot module');
  const text = entries.get(partsKey).toString('utf8');
  if (text.includes('\r') || !text.endsWith('\n') || text.includes('\0')) {
    throw new Error('Web parts manifest has an invalid text format');
  }
  const lines = text.split('\n').slice(0, -1);
  if (lines[0] !== 'photocraft-parts 1') throw new Error('unsupported parts format');
  const names = lines.slice(1);
  if (!names.length || names.length > MAX_PARTS) throw new Error('unexpected part count');
  const prefixes = new Set(), suffixes = [];
  for (const name of names) {
    if (!SAFE.test(name) || name.includes('/') || name.includes('\\') ||
        name.includes('..')) throw new Error('unsafe part name ' + name);
    const m = PART.exec(name);
    if (!m) throw new Error('unexpected part name ' + name);
    prefixes.add(m[1]);
    suffixes.push(m[2]);
    if (!entries.has(root + 'app/' + name)) throw new Error('missing part ' + name);
  }
  if (prefixes.size !== 1) throw new Error('parts do not share one project filename prefix');
  const expected = Array.from({ length: names.length },
    (_, i) => String.fromCharCode(97 + Math.floor(i / 26)) + String.fromCharCode(97 + i % 26));
  if (JSON.stringify(suffixes) !== JSON.stringify(expected) ||
      new Set(names).size !== names.length) {
    throw new Error('part order is not sequential, missing or duplicated');
  }
  const parts = names.map(name => ({ name, bytes: entries.get(root + 'app/' + name).length,
                                     sha256: sha(entries.get(root + 'app/' + name)) }));
  const gz = Buffer.concat(names.map(n => entries.get(root + 'app/' + n)));
  if (gz.length > MAX_GZIP) throw new Error('concatenated gzip stream exceeds the bound');
  // Exactly ONE bounded gunzip; gunzipSync rejects multi-member/trailing data.
  const wasm = gunzipSync(gz, { maxOutputLength: maxWasm });
  if (wasm.length > maxWasm) throw new Error('restored WASM exceeds the bound');
  const exports = wasmExports(wasm);
  const liteMarker = exports.has('engine_render_png');
  if (liteMarker) throw new Error('restored Web module unexpectedly carries the Lite marker');
  return {
    wasm,
    info: {
      schema: 1, root, partsFile: partsKey, format: lines[0], parts,
      gzipBytes: gz.length, gzipSha256: sha(gz),
      wasmBytes: wasm.length, wasmSha256: sha(wasm),
      wasmMagic: wasm.subarray(0, 8).toString('hex'),
      wasmExportCount: exports.size, liteMarker,
      bootPresent: boot.length > 0, htaccessPresent: entries.has(root + '.htaccess'),
      directoryCount: [...entries.keys()].filter(n => n.endsWith('/')).length,
      wasm: { bytes: wasm.length, sha256: sha(wasm),
              magic: wasm.subarray(0, 8).toString('hex'), liteMarker },
      zip: { bytes: zipBytes.length, sha256: sha(zipBytes) },
    },
  };
}

export const LITE_CARRIER_NAMES = ['photocraft-lite-{V}.zip',
  'photocraft-lite-{V}.zip.sha256', 'ci-provenance.json', 'verification.json'];

export function liteCarrierNames(version) {
  return LITE_CARRIER_NAMES.map(n => n.replace('{V}', version));
}

/** Actions outer ZIP with an exact set of flat, descriptor-safe members. */
export function readNamedCarrier(buf, names, maxTotal, maxMember = maxTotal) {
  const wanted = new Set(names);
  for (const name of wanted) safeName(name, { allowSlashes: false });
  const got = readZip(buf, { maxTotal, maxMember, allowDescriptor: true });
  if (got.size !== wanted.size || [...got.keys()].some(n => !wanted.has(n))) {
    throw new Error('outer artifact does not carry exactly the reviewed members');
  }
  return got;
}

/** An Actions outer artifact carries exactly one flat named member. */
export function readFlatCarrier(buf, expectedName, maxTotal, maxMember = maxTotal) {
  return readNamedCarrier(buf, [expectedName], maxTotal, maxMember).get(expectedName);
}

export const LITE_CLI_NAMES = ['photocraft-lite.mjs', 'photocraft-lite.cmd',
  'photocraft-lite', 'package.json'];
export const LITE_EXECUTABLE = 'photocraft-lite';
const LITE_MEMBERS = [
  'ag-psd-photocraft_bg.wasm', 'ag-psd-photocraft.js', 'ag-psd-photocraft.d.ts',
  'ag-psd-photocraft_bg.wasm.d.ts', 'README.md', 'manifest.json', 'SHA256SUMS',
  'LICENSE-MIT', 'LICENSE-APACHE', 'NOTICE', 'ATTRIBUTION.md',
  'licenses/OFL-Inter.txt', 'licenses/OFL-JetBrainsMono.txt',
  ...LITE_CLI_NAMES,
];

/** Return the final Lite WASM and the exact 17-member ZIP identity.
 *
 * The four added CLI files are ordinary files under the same single root;
 * only the root POSIX launcher is executable, with Unix (3) creator-system
 * metadata. No ZIP member is ever executed or written to disk here.
 */
export function readLiteZip(zipBytes, version) {
  const root = `photocraft-lite-${version}/`;
  const entries = readZip(zipBytes, { maxTotal: 64 * 1024 * 1024 });
  const wanted = new Set(LITE_MEMBERS.map(n => root + n));
  if (entries.size !== wanted.size || [...entries.keys()].some(n => !wanted.has(n))) {
    throw new Error('Lite ZIP does not have exactly the reviewed 17 members');
  }
  const rows = [...readZipRows(zipBytes)];
  for (const name of LITE_MEMBERS) {
    const row = rows.find(r => r.name === root + name);
    if (row.fileType !== 0o100000) {
      throw new Error('Lite ZIP member is not a regular POSIX file: ' + name);
    }
    if (name === LITE_EXECUTABLE) {
      if (row.creator !== 3 || row.mode !== 0o755) {
        throw new Error('POSIX CLI launcher is not Unix 0100755');
      }
    } else if (row.mode !== 0o644) {
      throw new Error('Lite ZIP member is not a regular 0100644 file: ' + name);
    }
  }
  const text = entries.get(root + 'SHA256SUMS').toString('utf8');
  if (text.includes('\r') || !text.endsWith('\n') || text.includes('\0')) {
    throw new Error('Lite SHA256SUMS has an invalid text format');
  }
  const covered = new Set();
  for (const line of text.split('\n').slice(0, -1)) {
    const m = /^([0-9a-f]{64})  ([A-Za-z0-9._/-]+)$/.exec(line);
    if (!m || m[2] === 'SHA256SUMS') throw new Error('invalid Lite SHA256SUMS line');
    safeName(m[2]);
    const key = root + m[2];
    if (!entries.has(key) || sha(entries.get(key)) !== m[1] || covered.has(m[2])) {
      throw new Error('Lite SHA256SUMS mismatch or duplicate ' + m[2]);
    }
    covered.add(m[2]);
  }
  if (covered.size !== wanted.size - 1) {
    throw new Error('Lite SHA256SUMS does not cover exactly the other 16 files');
  }
  const wasm = entries.get(root + 'ag-psd-photocraft_bg.wasm');
  if (!wasmExports(wasm).has('engine_render_png')) {
    throw new Error('Lite final module has no consumer-visible Lite marker');
  }
  return { wasm, info: { zipBytes: zipBytes.length, zipSha256: sha(zipBytes),
                         memberCount: entries.size, root, wasmBytes: wasm.length,
                         wasmSha256: sha(wasm), liteMarker: true,
                         cliMembers: [...LITE_CLI_NAMES].sort(),
                         cliLauncherMode: '0100755' } };
}

/** Strict JSON: one object, no duplicate keys, no trailing data. */
export function canonicalJson(text) {
  // JSON.parse accepts no trailing content; the reviver sees duplicate keys
  // as an object with the same name assigned twice only after the fact, so
  // walk the original object tokens with a strict duplicate-key hook first.
  // A bounded strict scanner: track curly-brace depth and reject repeated keys
  // within the same object. Strings/escapes are skipped so braces inside
  // string values do not count.
  let depth = 0, inString = false, escaped = false;
  const stack = [];
  let m;
  const keys = [];
  for (let i = 0; i < text.length; i++) {
    const c = text[i];
    if (inString) {
      if (escaped) escaped = false;
      else if (c === '\\') escaped = true;
      else if (c === '"') inString = false;
      continue;
    }
    if (c === '"') { inString = true; continue; }
    if (c === '{') { depth++; stack.push(new Set()); continue; }
    if (c === '}') { depth--; stack.pop(); continue; }
    if (c !== ':' || !stack.length) continue;
    // Find the key that ends at the quote just before this colon.
    let end = i - 1;
    while (end >= 0 && /\s/.test(text[end])) end--;
    if (text[end] !== '"') continue;
    let start = end - 1;
    while (start >= 0) {
      if (text[start] === '"' && (start === 0 || text[start - 1] !== '\\')) break;
      start--;
    }
    const raw = text.slice(start, end + 1);
    let key;
    try { key = JSON.parse(raw); } catch { throw new Error('invalid JSON key'); }
    if (stack[stack.length - 1].has(key)) throw new Error('duplicate JSON key ' + key);
    stack[stack.length - 1].add(key);
  }
  const doc = JSON.parse(text);
  if (!doc || typeof doc !== 'object' || Array.isArray(doc)) {
    throw new Error('JSON document is not an object');
  }
  return doc;
}
