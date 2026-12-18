// Offline behaviour verification host for the PhotoCraft Lite build stage.
// Usage: node packaging/lite/verify.mjs --stage <stage> [--samples <dir>] [--fonts <dir>]
// Prints one JSON object (machine-readable acceptance record) to stdout.
// Only reads the freshly generated glue/WASM and local legal fixtures; no network, no install.
import fs from 'node:fs';
import path from 'node:path';
import crypto from 'node:crypto';
import zlib from 'node:zlib';
import { fileURLToPath, pathToFileURL } from 'node:url';

const args = process.argv.slice(2);
const opt = (name, fallback) => { const i = args.indexOf(name); return i < 0 ? fallback : args[i + 1]; };
const stage = path.resolve(opt('--stage', '.'));
const scriptDir = path.dirname(fileURLToPath(import.meta.url));
// --samples and --fonts are mandatory explicit paths: the kit never guesses a parent project.
const samples = opt('--samples');
const fontDir = opt('--fonts');
if (!samples || !fontDir) throw new Error('verify.mjs requires --stage, --samples and --fonts');
const samplesDir = path.resolve(samples);
const fontsDir = path.resolve(fontDir);
const sha = b => crypto.createHash('sha256').update(b).digest('hex');
const out = { checks: [], errors: [] };
const ok = (name, pass, detail) => {
  out.checks.push({ name, pass, ...(detail === undefined ? {} : { detail }) });
  if (!pass) out.errors.push(name);
};

const NAME = 'ag-psd-photocraft';
const names = ['blue', 'red', 'OLD', 'NEW', 'shadow', 'bevel', 'adjustments'];
const fonts = ['Inter-Regular.ttf', 'Inter-Medium.ttf', 'Inter-SemiBold.ttf', 'JetBrainsMono-Regular.ttf'];

// --- generated glue and final module ---------------------------------------
const wasmBytes = fs.readFileSync(path.join(stage, `${NAME}_bg.wasm`));
const js = path.join(stage, `${NAME}.js`);
const dts = path.join(stage, `${NAME}.d.ts`);
const bgDts = path.join(stage, `${NAME}_bg.wasm.d.ts`);
out.artifacts = {};
for (const [k, p] of [['wasm', path.join(stage, `${NAME}_bg.wasm`)], ['js', js], ['dts', dts], ['bgDts', bgDts]]) {
  const b = fs.readFileSync(p);
  out.artifacts[k] = { bytes: b.length, sha256: sha(b) };
}
ok('generated glue and both type files exist', [js, dts, bgDts].every(p => fs.statSync(p).size > 0));
ok('glue imports the expected _bg.wasm namespace', fs.readFileSync(js, 'utf8').includes(`"./${NAME}_bg.js"`));
const module = new WebAssembly.Module(wasmBytes);
const imports = WebAssembly.Module.imports(module).map(i => `${i.module}.${i.name}`);
const exports = WebAssembly.Module.exports(module).map(i => i.name);
out.abi = { imports, exports, hasLiteMarker: exports.includes('engine_render_png') };
ok('final module has the Lite marker export', out.abi.hasLiteMarker);
ok('final module has only the three allowed imports', imports.length === 3 && imports.every(i => i.startsWith(`./${NAME}_bg.js.`)), imports);

const glue = await import(pathToFileURL(js).href);
const t0 = performance.now();
const initSyncResult = glue.initSync({ module: wasmBytes });
out.initSyncMs = +(performance.now() - t0).toFixed(3);
ok('generated glue initSync succeeds', typeof initSyncResult.engine_new === 'function');
ok('interface_version() === 1', glue.interface_version() === 1);
// Async default init with raw bytes (independent of the URL-based fetch path).
const asyncGlue = await import(`${pathToFileURL(js).href}?async=1`);
await asyncGlue.default({ module_or_path: wasmBytes });
ok('generated glue async default init succeeds', typeof asyncGlue.Engine === 'function');

function decodePng(buf) {
  let i = 8, w = 0, h = 0, bitDepth = 0, colorType = 0, idat = [], palette = null, trns = null;
  while (i < buf.length) {
    const len = buf.readUInt32BE(i); const type = buf.toString('ascii', i + 4, i + 8);
    const data = buf.subarray(i + 8, i + 8 + len); i += 12 + len;
    if (type === 'IHDR') { w = data.readUInt32BE(0); h = data.readUInt32BE(4); bitDepth = data[8]; colorType = data[9]; }
    else if (type === 'IDAT') idat.push(data);
    else if (type === 'PLTE') palette = data;
    else if (type === 'tRNS') trns = data;
    else if (type === 'IEND') break;
  }
  if (bitDepth !== 8) throw new Error(`unsupported bit depth ${bitDepth}`);
  const ch = { 0: 1, 2: 3, 3: 1, 4: 2, 6: 4 }[colorType];
  const stride = w * ch;
  const raw = zlib.inflateSync(Buffer.concat(idat));
  const rgba = Buffer.alloc(w * h * 4);
  const prev = Buffer.alloc(stride);
  let pos = 0;
  for (let y = 0; y < h; y++) {
    const ft = raw[pos++]; const cur = Buffer.from(raw.subarray(pos, pos + stride)); pos += stride;
    for (let x = 0; x < stride; x++) {
      const a = x >= ch ? cur[x - ch] : 0, b = prev[x], c = x >= ch ? prev[x - ch] : 0;
      let v = cur[x];
      if (ft === 1) v += a; else if (ft === 2) v += b; else if (ft === 3) v += (a + b) >> 1;
      else if (ft === 4) { const pp = a + b - c, pa = Math.abs(pp - a), pb = Math.abs(pp - b), pc = Math.abs(pp - c); v += (pa <= pb && pa <= pc) ? a : (pb <= pc ? b : c); }
      cur[x] = v & 0xff;
    }
    cur.copy(prev);
    for (let x = 0; x < w; x++) {
      const s = x * ch, d = (y * w + x) * 4;
      if (colorType === 6) cur.copy(rgba, d, s, s + 4);
      else if (colorType === 2) { rgba[d] = cur[s]; rgba[d + 1] = cur[s + 1]; rgba[d + 2] = cur[s + 2]; rgba[d + 3] = 255; }
      else if (colorType === 0) { rgba[d] = rgba[d + 1] = rgba[d + 2] = cur[s]; rgba[d + 3] = 255; }
      else if (colorType === 3) { const k = cur[s]; rgba[d] = palette[k * 3]; rgba[d + 1] = palette[k * 3 + 1]; rgba[d + 2] = palette[k * 3 + 2]; rgba[d + 3] = trns && k < trns.length ? trns[k] : 255; }
      else if (colorType === 4) { rgba[d] = rgba[d + 1] = rgba[d + 2] = cur[s]; rgba[d + 3] = cur[s + 1]; }
    }
  }
  return { w, h, rgba };
}

// --- Engine v1 behaviour ---------------------------------------------------
const engine = new glue.Engine();
ok('Engine.version() === 1', engine.version() === 1);
out.fonts = { builtin: {} };
for (const f of ['Inter', 'inter', 'Arial', 'ZZZ-nonexistent']) out.fonts.builtin[f] = engine.has_font(f);
ok('built-in font set (Inter, unknown families)', out.fonts.builtin.Inter === true && out.fonts.builtin.inter === true && out.fonts.builtin.Arial === false && out.fonts.builtin['ZZZ-nonexistent'] === false, out.fonts.builtin);
out.fonts.registration = {};
for (const f of fonts) {
  const bytes = fs.readFileSync(path.join(fontsDir, f));
  const families = JSON.parse(engine.register_font(bytes));
  out.fonts.registration[f] = { sha256: sha(bytes), bytes: bytes.length, families, allPresent: families.length > 0 && families.every(x => engine.has_font(x)) };
  ok(`register_font(${f}) returns non-empty families`, out.fonts.registration[f].allPresent, out.fonts.registration[f]);
}
const other = new glue.Engine();
out.fonts.secondEngine = { Inter: other.has_font('Inter'), Arial: other.has_font('Arial') };
ok('a second Engine has its own built-in set', out.fonts.secondEngine.Inter === true);

// --- F-03: real isolation with a non-built-in family -----------------------
// The four input TTFs all name built-in families, so `other.has_font('Inter')` above cannot
// distinguish isolation from global state. This OFL-derived TTF has a unique family name.
const probeBytes = fs.readFileSync(path.join(samplesDir, 'PCLite-Isolated.ttf'));
const probeFamilies = JSON.parse(engine.register_font(probeBytes));
const probe = probeFamilies[0];
out.fonts.isolation = {
  sha256: sha(probeBytes), bytes: probeBytes.length, families: probeFamilies,
  firstHas: typeof probe === 'string' && engine.has_font(probe),
  secondHas: typeof probe === 'string' && other.has_font(probe),
};
ok('non-built-in font probe registered on one Engine only',
  typeof probe === 'string' && out.fonts.isolation.firstHas === true && out.fonts.isolation.secondHas === false,
  out.fonts.isolation);
let probeError = null;
try { engine.render_png(Buffer.from([1, 2, 3, 4, 5, 6, 7, 8])); } catch (e) { probeError = typeof e === 'string' ? e : e.message; }
out.fonts.isolation.ordinaryError = probeError;
ok('ordinary import error on the registered Engine is reported', probeError !== null, { message: probeError });
ok('font isolation survives an ordinary error',
  engine.has_font(probe) === true && other.has_font(probe) === false, out.fonts.isolation);

// --- seven samples: PNG bytes + RGBA + text -------------------------------
out.samples = {};
out.renders = {};
const haveSamples = names.every(n => fs.existsSync(path.join(samplesDir, `${n}.psd`)) && fs.existsSync(path.join(samplesDir, `${n}.png`)));
if (!haveSamples) {
  ok('local legal sample fixtures available', false, { samples, hint: 'run with --samples <dir containing *.psd and reference *.png>' });
} else {
  ok('local legal sample fixtures available', true, { samples: 'kit/fixtures' });
  for (const n of names) {
    const psd = fs.readFileSync(path.join(samplesDir, `${n}.psd`));
    const ref = fs.readFileSync(path.join(samplesDir, `${n}.png`));
    let png;
    try { png = Buffer.from(engine.render_png(psd)); }
    catch (e) { ok(`render_png(${n})`, false, String(e)); continue; }
    const dec = decodePng(png);
    const decRef = decodePng(ref);
    out.samples[n] = { psdBytes: psd.length, psdSha256: sha(psd), refPngBytes: ref.length, refPngSha256: sha(ref) };
    out.renders[n] = { pngBytes: png.length, pngSha256: sha(png), byteIdentical: png.equals(ref), size: [dec.w, dec.h], refSize: [decRef.w, decRef.h], rgbaSha256: sha(dec.rgba), refRgbaSha256: sha(decRef.rgba), samePixels: dec.rgba.equals(decRef.rgba) };
    ok(`render_png(${n}) PNG bytes identical to reference`, png.equals(ref), out.renders[n]);
    ok(`render_png(${n}) decoded RGBA identical to reference`, dec.rgba.equals(decRef.rgba), out.renders[n]);
    try {
      const b = JSON.parse(engine.text_bounds(psd));
      out.renders[n].textBounds = b;
      ok(`text_bounds(${n}) JSON version 1`, b.version === 1);
    } catch (e) { ok(`text_bounds(${n})`, false, String(e)); }
  }
  // blue/red visibility, OLD/NEW redraw
  for (const n of ['blue', 'red']) {
    const d = decodePng(Buffer.from(engine.render_png(fs.readFileSync(path.join(samplesDir, `${n}.psd`)))));
    let opaque = 0, sum = [0, 0, 0];
    for (let i = 0; i < d.rgba.length; i += 4) if (d.rgba[i + 3] > 0) { opaque++; sum[0] += d.rgba[i]; sum[1] += d.rgba[i + 1]; sum[2] += d.rgba[i + 2]; }
    out.renders[n].opaquePixels = opaque;
    out.renders[n].meanRgb = sum.map(v => +(v / opaque).toFixed(2));
  }
  ok('blue is blue-dominant and red is red-dominant, RGBA differ',
    out.renders.blue.meanRgb[2] > out.renders.blue.meanRgb[0] && out.renders.red.meanRgb[0] > out.renders.red.meanRgb[1]
    && out.renders.blue.rgbaSha256 !== out.renders.red.rgbaSha256,
    { blue: out.renders.blue.meanRgb, red: out.renders.red.meanRgb });
  const a = decodePng(Buffer.from(engine.render_png(fs.readFileSync(path.join(samplesDir, 'OLD.psd')))));
  const b = decodePng(Buffer.from(engine.render_png(fs.readFileSync(path.join(samplesDir, 'NEW.psd')))));
  let changed = 0;
  for (let i = 0; i < a.rgba.length; i += 4) if (a.rgba[i] !== b.rgba[i] || a.rgba[i+1] !== b.rgba[i+1] || a.rgba[i+2] !== b.rgba[i+2] || a.rgba[i+3] !== b.rgba[i+3]) changed++;
  out.changedTextPixels = changed;
  ok('OLD vs NEW text redraw changes pixels', changed > 0, { changedTextPixels: changed });
}

// --- error / damaged input behaviour --------------------------------------
out.damagedInputs = [];
const realPsd = haveSamples ? fs.readFileSync(path.join(samplesDir, 'blue.psd')) : Buffer.from([0x38, 0x42, 0x50, 0x53]);
for (const [label, bad] of [
  ['truncated 11 bytes', realPsd.subarray(0, 11)],
  ['truncated 7 bytes', realPsd.subarray(0, 7)],
  ['truncated 6 bytes', realPsd.subarray(0, 6)],
  ['PNG magic', Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a])],
  ['garbage 8 bytes', Buffer.from([1, 2, 3, 4, 5, 6, 7, 8])],
  ['empty input', Buffer.alloc(0)],
]) {
  const rec = { label, bytes: bad.length, sha256: sha(bad) };
  for (const fn of ['render_png', 'text_bounds']) {
    let err = null;
    try { engine[fn](bad); } catch (e) { err = e; }
    rec[fn] = { thrown: err === null ? null : err.constructor.name, message: err === null ? null : (typeof err === 'string' ? err : err.message) };
  }
  out.damagedInputs.push(rec);
  ok(`damaged input rejected by both entry points: ${label}`, rec.render_png.thrown !== null && rec.text_bounds.thrown !== null, rec);
}
if (haveSamples) {
  try {
    const png = Buffer.from(engine.render_png(realPsd));
    ok('Engine reusable after ordinary errors', png.equals(fs.readFileSync(path.join(samplesDir, 'blue.png'))));
  } catch (e) { ok('Engine reusable after ordinary errors', false, String(e)); }
}
const disabled = new glue.Engine();
disabled.disable();
let disabledErr = null;
try { disabled.render_png(realPsd); } catch (e) { disabledErr = typeof e === 'string' ? e : e.message; }
out.disabledError = disabledErr;
ok('disable() rejects further work', disabledErr !== null, { message: disabledErr });
engine.free(); other.free();
out.summary = { total: out.checks.length, passed: out.checks.filter(c => c.pass).length, failed: out.errors.length };
console.log(JSON.stringify(out));
if (out.errors.length) process.exitCode = 1;
