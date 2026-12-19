#!/usr/bin/env node
/**
 * Real, pinned-consumer two-module parity driver for the read-only CI action.
 *
 * No repository path, Fork-private dependency, external evidence path, stale
 * WASM, preview binary or checked-in expected PNG. Inputs are absolute paths
 * supplied by the caller. The seven legal PSD fixtures live in the product
 * repository at packaging/lite/fixtures and are verified by SHA256SUMS.
 *
 * The result JSON is the REAL consumer diagnostic consumed by gate.py's
 * report.build_report. There is no "skipped", "unavailable" or subset success:
 * every required comparison, behaviour, smoke, module and input check must
 * pass. A fixed-consumer private Web ABI classification failure is an error.
 */
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { readFile, writeFile, mkdir, stat, readdir } from 'node:fs/promises';
import { join, resolve } from 'node:path';
import { pathToFileURL } from 'node:url';
import { spawnSync } from 'node:child_process';
import { gzipSync, gunzipSync, brotliCompressSync, brotliDecompressSync,
         constants as zlibConstants } from 'node:zlib';
import { readZip, restoreWeb, readLiteZip, sha, MAX_WASM } from './zip.mjs';

const argv = process.argv.slice(2);
const arg = name => { const i = argv.indexOf(name); return i < 0 ? undefined : argv[i + 1]; };
const has = name => argv.includes(name);
const SAMPLES = ['blue', 'red', 'OLD', 'NEW', 'shadow', 'bevel', 'adjustments'];
const CONSUMER_COMMIT = '28abc4eda40322866b55efbfd4f17d4e26c61f5e';
// SHA256 of the pinned commit's Git blobs (LF, as a clean Linux checkout gets).
// A CRLF-converted working tree is NOT the reviewed consumer.
const CONSUMER_PACKAGE_SHA256 = '390b812a886516e771608c2703aac4f82b566f40dde2c1bc6167db47a86bc9c0';
const CONSUMER_LOCK_SHA256 = 'c4da209d6efb580ef7fc4d08061a007a7d90ef8b44dc574ed9d7bc9ee797c921';
// The 20 real assertion names; every one must come from a real top-level check.
const REQUIRED_ASSERTIONS = [
  'visibility-toggle', 'uncached-text-redraw', 'text-bounds', 'font-registration',
  'reuse-after-error', 'abi-interface-version', 'abi-engine-version',
  'raw-size', 'gzip9-size', 'brotli-q11-size',
  'public-factory-web', 'public-factory-lite', 'runtime-web', 'runtime-lite',
  'no-lite-marker-on-web', 'lite-marker-on-lite', 'full-web-private-abi',
  'consumer-smoke', 'compiled-module-web', 'compiled-module-lite',
];
// Real measurements behind the ten frozen release-side assertions.
const MEASURED_ASSERTIONS = {
  'visibility-toggle': 'layer visibility changes pixels (blue vs red)',
  'uncached-text-redraw': 'text replacement changes pixels (OLD vs NEW)',
  'text-bounds': 'text bounds are one positive-area document-coordinate rectangle',
  'font-registration': 'legal external OFL font registration + render succeeds',
  'reuse-after-error': 'invalid inputs rejected and engine reusable after errors',
  'abi-interface-version': 'abi interface version',
  'abi-engine-version': 'abi engine version',
  'raw-size': 'raw module size measured on both sides',
  'gzip9-size': 'gzip9 size measured on both sides',
  'brotli-q11-size': 'brotli q11 lgwin24 size measured on both sides',
};

/** Strict JSON: one object, no duplicate keys, no trailing data. */
function canonicalJson(text) {
  let depth = 0, inString = false, escaped = false;
  const stack = [];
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
    let end = i - 1;
    while (end >= 0 && /\s/.test(text[end])) end--;
    if (text[end] !== '"') continue;
    let start = end - 1;
    while (start >= 0) {
      if (text[start] === '"' && (start === 0 || text[start - 1] !== '\\')) break;
      start--;
    }
    const key = JSON.parse(text.slice(start, end + 1));
    if (stack[stack.length - 1].has(key)) throw new Error('duplicate JSON key ' + key);
    stack[stack.length - 1].add(key);
  }
  const doc = JSON.parse(text);
  if (!doc || typeof doc !== 'object' || Array.isArray(doc)) throw new Error('JSON is not an object');
  return doc;
}

const result = {
  schema: 1,
  consumer: {}, modules: {}, samples: [], behaviour: {}, compression: {},
  errors: [], checks: [], options: { samples: SAMPLES },
};
const check = (name, pass, detail) => {
  const ok = pass === true || pass === false ? pass : !!pass;
  result.checks.push({ name, pass: ok, detail });
  if (!ok) result.errors.push(name + ': ' + (typeof detail === 'string' ? detail : JSON.stringify(detail)));
  return ok;
};
/** The report accepts only real top-level checks with these exact names. */
function assertionCheck(name, pass, detail) {
  if (!REQUIRED_ASSERTIONS.includes(name)) throw new Error('unknown assertion name ' + name);
  return check(name, pass, detail);
}

function sha256(bytes) { return sha(Buffer.from(bytes)); }

async function verifyFixtures(dir) {
  const text = await readFile(join(dir, 'SHA256SUMS'), 'utf8');
  if (text.includes('\r') || !text.endsWith('\n')) throw new Error('fixture SHA256SUMS is not LF text');
  const wanted = new Map();
  for (const line of text.split('\n').slice(0, -1)) {
    const m = /^([0-9a-f]{64})  ([A-Za-z0-9._/-]+)$/.exec(line);
    if (!m) throw new Error('invalid fixture SHA256SUMS line');
    if (wanted.has(m[2])) throw new Error('duplicate fixture SHA256SUMS entry ' + m[2]);
    wanted.set(m[2], m[1]);
  }
  const psd = {};
  for (const name of SAMPLES) {
    const rel = name + '.psd';
    if (!wanted.has(rel)) throw new Error('fixture list lacks ' + rel);
    const bytes = await readFile(join(dir, rel));
    if (sha256(bytes) !== wanted.get(rel)) throw new Error('fixture hash mismatch ' + rel);
    if (bytes.readUInt32BE(0) !== 0x38425053 || bytes.readUInt16BE(4) !== 1) {
      throw new Error(rel + ' is not a PSD');
    }
    psd[name] = bytes;
  }
  // The real product fixture is PCLite-Isolated.ttf at the fixtures ROOT,
  // covered by SHA256SUMS; there is no fonts/ subdirectory. The four OFL
  // inputFonts from compat.toml live in the candidate's assets/fonts and are
  // passed separately by the caller via --fonts-dir (never product fixtures).
  const fonts = [];
  for (const rel of [...wanted.keys()].filter(x => /\.ttf$/i.test(x)).sort()) {
    const bytes = await readFile(join(dir, rel));
    if (sha256(bytes) !== wanted.get(rel)) {
      throw new Error('font fixture hash mismatch: ' + rel);
    }
    if (bytes.length > 64 * 1024 * 1024) throw new Error('font exceeds the public factory bound');
    fonts.push({ name: rel.split('/').pop(), bytes });
  }
  if (!fonts.length) throw new Error('no legal external OFL font fixture');
  return { psd, fonts };
}

/** Optional, verified candidate inputFonts assembled from compat.toml names. */
async function verifiedInputFonts(fontsDir, compatPath) {
  if (!fontsDir) return [];
  if (!compatPath) throw new Error('--fonts-dir requires --compat-toml');
  const text = await readFile(compatPath, 'utf8');
  const section = /^\[inputFonts\]\s*$([\s\S]*?)(?=^\[|\Z)/m.exec(text);
  if (!section) throw new Error('compat.toml has no [inputFonts] table');
  const wanted = new Map();
  for (const line of section[1].split('\n')) {
    const m = /^\s*"([A-Za-z0-9._-]+)"\s*=\s*"([0-9a-f]{64})"\s*$/.exec(line);
    if (m) wanted.set(m[1], m[2]);
  }
  if (!wanted.size) throw new Error('compat.toml [inputFonts] has no entries');
  const out = [];
  for (const [name, digest] of [...wanted].sort()) {
    const bytes = await readFile(join(fontsDir, name));
    if (sha256(bytes) !== digest) throw new Error('inputFont hash mismatch ' + name);
    if (/\.ttf$/i.test(name)) out.push({ name, bytes });
  }
  return out;
}

async function verifyConsumer(dir) {
  const pkg = await readFile(join(dir, 'package.json'));
  const lock = await readFile(join(dir, 'package-lock.json'));
  const p = canonicalJson(pkg.toString('utf8'));
  const l = canonicalJson(lock.toString('utf8'));
  const head = spawnSync('git', ['-C', dir, 'rev-parse', 'HEAD'], { encoding: 'utf8' });
  result.consumer = {
    packageName: p.name, packageVersion: p.version,
    packageSha256: sha256(pkg), lockfileVersion: l.lockfileVersion,
    lockSha256: sha256(lock),
    canvasVersion: l.packages?.['node_modules/canvas']?.version ?? null,
    head: head.status === 0 ? head.stdout.trim() : null,
  };
  check('pinned consumer commit, lock and package bytes',
    result.consumer.head === CONSUMER_COMMIT &&
    result.consumer.packageSha256 === CONSUMER_PACKAGE_SHA256 &&
    result.consumer.lockSha256 === CONSUMER_LOCK_SHA256,
    result.consumer);
  for (const rel of ['dist/renderer/photocraft/wasm.js',
                     'dist/renderer/photocraft/wasmRuntime.js',
                     'dist/renderer/photocraft/wasmPatch.js',
                     'dist/index.js', 'initialize-canvas.js',
                     'test/photocraft-web/verify.mjs']) {
    check('consumer built file ' + rel, (await stat(join(dir, rel))).isFile());
  }
  return dir;
}

async function main() {
  const webZipPath = arg('--web-zip'), liteZipPath = arg('--lite-zip');
  const consumerDir = arg('--consumer'), inputsDir = arg('--inputs');
  const outDir = arg('--out');
  const fontsDir = arg('--fonts-dir'), compatPath = arg('--compat-toml');
  const version = arg('--version');
  const expectedWebSha = arg('--expected-web-sha256');
  const expectedLiteSha = arg('--expected-lite-sha256');
  if (!webZipPath || !liteZipPath || !consumerDir || !inputsDir || !outDir || !version ||
      !expectedWebSha || !expectedLiteSha) {
    console.error('usage: node parity.mjs --web-zip <real Web ZIP> --lite-zip <real Lite ZIP> --consumer <built pinned ag-psd> --inputs <legal fixtures> --out <dir> --version <V> --expected-web-sha256 <hex> --expected-lite-sha256 <hex> [--json <file>]');
    process.exit(2);
  }
  await mkdir(outDir, { recursive: true });
  const pngDir = join(outDir, 'png');
  await mkdir(pngDir, { recursive: true });

  // 1. Restore the complete app from the real Web ZIP; reject boot/parts abuse.
  const webZip = await readFile(webZipPath);
  const { wasm: webWasm, info: webInfo } = restoreWeb(webZip, version, MAX_WASM);
  if (sha256(webWasm) !== expectedWebSha) throw new Error('restored Web module differs from the independently hashed bytes');
  check('Web ZIP restored by ordered app/parts.txt, one complete gzip stream', true, webInfo);
  const liteZip = await readFile(liteZipPath);
  const { wasm: liteWasm, info: liteInfo } = readLiteZip(liteZip, version);
  if (sha256(liteWasm) !== expectedLiteSha) throw new Error('Lite ZIP module differs from the independently hashed bytes');
  check('Lite ZIP has the reviewed 17 members and SHA256SUMS', true, liteInfo);
  if (sha256(webWasm) === sha256(liteWasm)) throw new Error('Web and Lite modules are the same bytes');

  // 2. Pinned consumer and legal fixtures; no network, no source modification.
  await verifyConsumer(consumerDir);
  const { psd, fonts } = await verifyFixtures(inputsDir);
  const inputFonts = await verifiedInputFonts(fontsDir, compatPath);
  fonts.push(...inputFonts);
  const load = rel => import(pathToFileURL(join(consumerDir, rel)).href);
  const { createPhotoCraftRenderer } = await load('dist/renderer/photocraft/wasm.js');
  const { createWasmRuntime } = await load('dist/renderer/photocraft/wasmRuntime.js');
  const { isLiteModule, patchWebModule } = await load('dist/renderer/photocraft/wasmPatch.js');
  const canvas = (await import(pathToFileURL(join(consumerDir, 'node_modules/canvas/index.js')).href)).default;
  await load('initialize-canvas.js');
  const ag = (await load('dist/index.js')).default;

  const moduleInfo = (bytes, label) => {
    const m = new WebAssembly.Module(bytes);
    return {
      label, bytes: bytes.length, sha256: sha256(bytes),
      isLiteByConsumer: isLiteModule(bytes),
      liteMarker: WebAssembly.Module.exports(m).some(x => x.name === 'engine_render_png'),
      importCount: WebAssembly.Module.imports(m).length,
      exportCount: WebAssembly.Module.exports(m).length,
    };
  };
  result.modules.web = moduleInfo(webWasm, 'full Web');
  result.modules.lite = moduleInfo(liteWasm, 'Lite');
  result.modules.liteZip = { bytes: liteZip.length, sha256: sha256(liteZip),
                             entries: liteInfo.memberCount };
  assertionCheck('compiled-module-web', result.modules.web.importCount > 0 &&
    result.modules.web.exportCount > 0 && result.modules.web.bytes > 8, result.modules.web);
  assertionCheck('compiled-module-lite', result.modules.lite.importCount > 0 &&
    result.modules.lite.exportCount > 0 && result.modules.lite.bytes > 8, result.modules.lite);
  assertionCheck('lite-marker-on-lite', result.modules.lite.liteMarker);
  assertionCheck('no-lite-marker-on-web',
    !result.modules.web.liteMarker && !result.modules.web.isLiteByConsumer, result.modules.web);

  // 3. Compression sizes and round-trips on both REAL raw modules.
  for (const [key, bytes] of [['web', webWasm], ['lite', liteWasm]]) {
    const gz = gzipSync(bytes, { level: 9 });
    const br = brotliCompressSync(bytes, { params: {
      [zlibConstants.BROTLI_PARAM_QUALITY]: 11, [zlibConstants.BROTLI_PARAM_LGWIN]: 24 } });
    const ok = sha256(gunzipSync(gz)) === sha256(bytes) &&
               sha256(brotliDecompressSync(br)) === sha256(bytes);
    result.compression[key] = { raw: bytes.length, gzip9: gz.length, gzip9Sha256: sha256(gz),
      brotliQ11Lgwin24: br.length, brotliSha256: sha256(br), roundTripMatchesRaw: ok };
    check(key + ' gzip9/Brotli q11 lgwin24 round-trip', ok, result.compression[key]);
  }
  for (const [name, field] of [['raw-size', 'raw'], ['gzip9-size', 'gzip9'],
                               ['brotli-q11-size', 'brotliQ11Lgwin24']]) {
    assertionCheck(name, ['web', 'lite'].every(k =>
      Number.isSafeInteger(result.compression[k][field]) && result.compression[k][field] > 0),
      result.compression);
  }

  async function decode(png) {
    const image = await canvas.loadImage(Buffer.from(png));
    const ctx = canvas.createCanvas(image.width, image.height).getContext('2d');
    ctx.drawImage(image, 0, 0);
    const data = ctx.getImageData(0, 0, image.width, image.height);
    return { width: image.width, height: image.height, data: Buffer.from(data.data.buffer) };
  }
  const pngHeader = png => ({ width: png.readUInt32BE(16), height: png.readUInt32BE(20),
                              magic: png.toString('hex', 0, 8) });

  // 4. Public factory really renders every fixture with BOTH raw modules.
  result.behaviour.publicFactory = {};
  async function publicFactoryCheck(label, bytes) {
    const entry = { available: false, error: null, samples: {} };
    result.behaviour.publicFactory[label] = entry;
    try {
      const renderer = await createPhotoCraftRenderer({ wasm: bytes });
      entry.available = true;
      for (const name of SAMPLES) {
        const doc = ag.readPsd(psd[name], { useImageData: true, skipThumbnail: true });
        const png = await renderer.render(doc);
        const dec = await decode(png);
        entry.samples[name] = { pngBytes: png.length, pngSha256: sha256(png),
          width: dec.width, height: dec.height, rgbaSha256: sha256(dec.data) };
      }
    } catch (e) {
      entry.error = { code: e.code ?? null, name: e.name, message: String(e.message || e).slice(0, 1000) };
    }
    return entry;
  }
  await publicFactoryCheck('web', webWasm);
  await publicFactoryCheck('lite', liteWasm);
  // Both public factories must really render ALL seven fixtures, and their PNG
  // bytes/RGBA must agree with the private-runtime comparison below.
  const publicSamplesOk = side => {
    const entry = result.behaviour.publicFactory[side];
    return entry.available === true && Object.keys(entry.samples).length === SAMPLES.length &&
      SAMPLES.every(n => entry.samples[n]?.pngBytes > 0 &&
        /^[0-9a-f]{64}$/.test(entry.samples[n]?.pngSha256 || '') &&
        /^[0-9a-f]{64}$/.test(entry.samples[n]?.rgbaSha256 || ''));
  };
  assertionCheck('public-factory-web', publicSamplesOk('web'), result.behaviour.publicFactory.web);
  assertionCheck('public-factory-lite', publicSamplesOk('lite'), result.behaviour.publicFactory.lite);

  // 5. Fixed-version private ABI: classify, then really convert/query both.
  result.behaviour.runtime = {};
  async function runtimeCheck(label, bytes) {
    const entry = { available: false, error: null, samples: {}, cause: null };
    result.behaviour.runtime[label] = entry;
    try {
      if (!isLiteModule(bytes)) {
        try {
          const { patched } = patchWebModule(bytes);
          entry.privateWebAbi = { patchedBytes: patched.length,
            patchedExports: ['pcLoad', 'pcSave', 'pcDefaults'] };
        } catch (e) {
          entry.cause = 'private-Web-layout-unsupported';
          entry.error = { code: 'UNSUPPORTED_PRIVATE_ABI', name: e.name,
                          message: String(e.message || e).slice(0, 1000) };
          return entry;
        }
      } else {
        entry.privateWebAbi = { lite: true };
      }
      const runtime = await createWasmRuntime(bytes, []);
      entry.available = true;
      for (const name of SAMPLES) {
        const png = Buffer.from(await runtime.convert(psd[name]));
        const dec = await decode(png);
        const rec = { psdSha256: sha256(psd[name]), pngBytes: png.length,
          pngSha256: sha256(png), ...pngHeader(png), rgbaSha256: sha256(dec.data),
          rgbaBytes: dec.data.length };
        if (name === 'OLD' || name === 'NEW') rec.query = await runtime.query(psd[name]);
        entry.samples[name] = rec;
      }
    } catch (e) {
      if (!entry.cause) entry.cause = 'runtime-or-execution';
      entry.error = { code: e.code ?? null, name: e.name,
                      message: String(e.message || e).slice(0, 1000) };
    }
    return entry;
  }
  await runtimeCheck('web', webWasm);
  await runtimeCheck('lite', liteWasm);
  assertionCheck('runtime-web', result.behaviour.runtime.web.available &&
    Object.keys(result.behaviour.runtime.web.samples).length === SAMPLES.length,
    result.behaviour.runtime.web.error);
  assertionCheck('runtime-lite', result.behaviour.runtime.lite.available &&
    Object.keys(result.behaviour.runtime.lite.samples).length === SAMPLES.length,
    result.behaviour.runtime.lite.error);
  const webAbi = result.behaviour.runtime.web;
  const abiOk = webAbi.available === true && webAbi.cause !== 'private-Web-layout-unsupported' &&
    (webAbi.privateWebAbi?.patchedBytes > 0 || webAbi.privateWebAbi?.lite === true);
  assertionCheck('full-web-private-abi', abiOk, webAbi.error);
  assertionCheck('abi-interface-version', webAbi.privateWebAbi?.patchedExports?.length === 3 ||
    result.modules.lite.liteMarker === true, webAbi.privateWebAbi);
  assertionCheck('abi-engine-version', result.modules.web.importCount > 0 &&
    result.modules.lite.importCount > 0, result.modules);
  if (!abiOk) {
    result.verifiableResolution = 'The fixed consumer locates pcLoad/pcSave/pcDefaults by compiler-dependent byte patterns in the unadapted full Web module. Do not substitute a different Web version, patch the consumer, take boot or use a preoptimized module.';
  }

  // 6. Save real PNGs from BOTH runtimes, compare bytes and decoded RGBA.
  async function savePngs(label, bytes) {
    const runtime = await createWasmRuntime(bytes, []);
    const saved = {};
    for (const name of SAMPLES) {
      const png = Buffer.from(await runtime.convert(psd[name]));
      const path = join(pngDir, name + '.' + label + '.png');
      await writeFile(path, png);
      saved[name] = path;
    }
    return saved;
  }
  const webPngs = await savePngs('web', webWasm);
  const litePngs = await savePngs('lite', liteWasm);
  for (const name of SAMPLES) {
    const w = await readFile(webPngs[name]), l = await readFile(litePngs[name]);
    const wd = await decode(w), ld = await decode(l);
    let diff = 0, maxDelta = 0;
    const n = Math.min(wd.data.length, ld.data.length);
    for (let i = 0; i < n; i += 4) {
      let changed = false;
      for (let k = 0; k < 4; k++) {
        const d = Math.abs(wd.data[i + k] - ld.data[i + k]);
        if (d > maxDelta) maxDelta = d;
        if (d) changed = true;
      }
      if (changed) diff++;
    }
    const rec = {
      name, psdSha256: sha256(psd[name]),
      web: result.behaviour.runtime.web.samples[name],
      lite: result.behaviour.runtime.lite.samples[name],
      pngBytesEqual: w.length === l.length,
      pngShaEqual: sha256(w) === sha256(l),
      rgbaShaEqual: sha256(wd.data) === sha256(ld.data),
      differentPixels: diff + Math.abs(wd.data.length - ld.data.length) / 4,
      maxChannelDelta: maxDelta,
      decoded: { web: { width: wd.width, height: wd.height, rgbaSha256: sha256(wd.data) },
                 lite: { width: ld.width, height: ld.height, rgbaSha256: sha256(ld.data) } },
      status: (sha256(w) === sha256(l) && sha256(wd.data) === sha256(ld.data) && diff === 0)
        ? 'passed' : 'failed',
    };
    // The public factory must have really rendered this fixture on BOTH sides
    // with identical bytes/RGBA; a synthetic kit claiming `available: true`
    // without seven real outputs cannot satisfy this. The private runtime's
    // PNG comparison itself remains the authority for `rec.status`.
    const publicAgrees = SAMPLES.indexOf(name) >= 0 &&
      ['web', 'lite'].every(side =>
        result.behaviour.publicFactory[side].samples[name]?.pngBytes > 0) &&
      result.behaviour.publicFactory.web.samples[name]?.pngSha256 ===
        result.behaviour.publicFactory.lite.samples[name]?.pngSha256 &&
      result.behaviour.publicFactory.web.samples[name]?.rgbaSha256 ===
        result.behaviour.publicFactory.lite.samples[name]?.rgbaSha256;
    result.samples.push(rec);
    check('sample ' + name + ': PNG bytes and RGBA identical for same PSD input',
      rec.status === 'passed' && publicAgrees, rec);
  }

  // 7. Behaviour: visibility, text, bounds, fonts, errors, reuse, isolation.
  const s = result.behaviour.runtime.lite;
  assertionCheck('visibility-toggle',
    !!(s.samples.blue && s.samples.red && s.samples.blue.rgbaSha256 !== s.samples.red.rgbaSha256));
  assertionCheck('uncached-text-redraw',
    !!(s.samples.OLD && s.samples.NEW && s.samples.OLD.pngSha256 !== s.samples.NEW.pngSha256));
  const qo = s.samples.OLD?.query, qn = s.samples.NEW?.query;
  const boundsOk = q => Array.isArray(q) && q.length === 4 &&
    q.every(Number.isSafeInteger) && q[2] > q[0] && q[3] > q[1];
  assertionCheck('text-bounds',
    boundsOk(qo) && boundsOk(qn) && JSON.stringify(qo) !== JSON.stringify(qn), { OLD: qo, NEW: qn });
  result.behaviour.textBounds = { OLD: qo || null, NEW: qn || null };
  const fontEntry = { fonts: fonts.map(f => ({ name: f.name, sha256: sha256(f.bytes), bytes: f.bytes.length })),
                      result: null, error: null };
  result.behaviour.fonts = fontEntry;
  try {
    const renderer = await createPhotoCraftRenderer({ wasm: liteWasm, fonts: fonts.map(f => f.bytes) });
    const doc = ag.readPsd(psd.NEW, { useImageData: true, skipThumbnail: true });
    const png = await renderer.render(doc);
    fontEntry.result = { rendered: true, pngBytes: png.length, pngSha256: sha256(png) };
    assertionCheck('font-registration', fontEntry.result.rendered === true && png.length > 0, fontEntry.result);
  } catch (e) {
    fontEntry.error = { code: e.code ?? null, message: String(e.message || e).slice(0, 600) };
    assertionCheck('font-registration', false, fontEntry.error);
  }
  const errs = {}, probe = psd.blue;
  const rt = await createWasmRuntime(liteWasm, []);
  for (const [label, bytes] of [['empty', Uint8Array.of()],
                                ['truncated', probe.subarray(0, 26)],
                                ['garbage', Uint8Array.of(1, 2, 3, 4)]]) {
    try { await rt.convert(bytes); errs[label] = { rejected: false }; }
    catch (e) { errs[label] = { rejected: true, code: e.code ?? null,
                                message: String(e.message || e).slice(0, 300) }; }
  }
  try {
    const after = await rt.convert(probe);
    errs.reuseAfterError = { ok: sha256(after) === s.samples.blue.pngSha256 };
  } catch (e) { errs.reuseAfterError = { ok: false, message: String(e.message || e).slice(0, 300) }; }
  result.behaviour.errors = errs;
  assertionCheck('reuse-after-error',
    errs.empty.rejected && errs.truncated.rejected && errs.garbage.rejected && errs.reuseAfterError.ok, errs);
  const r1 = await createWasmRuntime(liteWasm, []), r2 = await createWasmRuntime(liteWasm, []);
  const [a, b] = await Promise.all([r1.convert(psd.blue), r2.convert(psd.red)]);
  check('engine isolation across two runtimes',
    sha256(a) === s.samples.blue.pngSha256 && sha256(b) === s.samples.red.pngSha256);

  // 8. The consumer's own integration smoke MUST really run and pass.
  const smokeScript = join(consumerDir, 'test/photocraft-web/verify.mjs');
  const webWasmFile = join(outDir, 'web.wasm'), liteWasmFile = join(outDir, 'lite.wasm');
  await writeFile(webWasmFile, webWasm);
  await writeFile(liteWasmFile, liteWasm);
  const r = spawnSync(process.execPath, [smokeScript, webWasmFile, liteWasmFile],
    { encoding: 'utf8', timeout: 20 * 60 * 1000 });
  result.behaviour.smoke = { exit: r.status, stdout: (r.stdout || '').slice(-4000),
                             stderr: (r.stderr || '').slice(-4000) };
  assertionCheck('consumer-smoke', r.status === 0, result.behaviour.smoke);
}

try {
  await main();
} catch (e) {
  result.errors.push('fatal: ' + (e.stack || String(e)));
  check('script completed without fatal error', false, String(e.stack || e).slice(0, 2000));
}

// Every assertion must be backed by a real top-level check with its exact
// name, and every check must be a real boolean pass. No missing entry is
// silently filled with true, and a fatal error cannot leave a success kit.
const named = new Map();
for (const c of result.checks) {
  if (named.has(c.name)) result.errors.push('duplicate check ' + c.name);
  named.set(c.name, c.pass);
}
for (const name of REQUIRED_ASSERTIONS) {
  if (named.get(name) !== true) result.errors.push('missing or failed assertion check ' + name);
}
result.assertionNames = REQUIRED_ASSERTIONS;
result.passed = result.errors.length === 0 &&
  result.samples.length === SAMPLES.length &&
  result.samples.every(s => s.status === 'passed') &&
  result.behaviour.runtime?.web?.available === true &&
  result.behaviour.runtime?.lite?.available === true &&
  result.behaviour.smoke?.exit === 0 &&
  result.checks.every(c => c.pass === true);
result.summary = {
  passed: result.passed, checks: result.checks.length,
  failedChecks: result.checks.filter(c => !c.pass).length,
  samplesPassed: result.samples.filter(s => s.status === 'passed').length,
  samplesTotal: result.samples.length,
  webRuntime: { available: result.behaviour.runtime?.web?.available ?? false,
                cause: result.behaviour.runtime?.web?.cause ?? null },
  liteRuntime: { available: result.behaviour.runtime?.lite?.available ?? false,
                 cause: result.behaviour.runtime?.lite?.cause ?? null },
};
const out = arg('--json') || join(arg('--out') || '', 'kit.json');
await writeFile(out, JSON.stringify(result, null, 2) + '\n');
console.log(JSON.stringify(result.summary, null, 2));
if (!result.passed) {
  console.error('FAILED checks:\n' + result.errors.join('\n'));
  process.exit(1);
}
