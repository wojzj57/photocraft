#!/usr/bin/env node
/**
 * Fixed-consumer ABI recognition probe for ONE restored raw Web module.
 *
 * Standard-library Node only. This is the action's own small probe, called by
 * entrypoint.py with a fixed argv; it never writes outside --json, never
 * executes a product WASM and never reads a candidate script. Its JSON shape
 * is the one gate.py::_check_probe consumes: two explicit `ok` booleans,
 * the pinned consumer HEAD, the real module SHA and the non-Lite class.
 */
import { readFile, writeFile } from 'node:fs/promises';
import { createHash } from 'node:crypto';
import { join, resolve } from 'node:path';
import { pathToFileURL } from 'node:url';
import { spawnSync } from 'node:child_process';

const argv = process.argv.slice(2);
const arg = name => { const i = argv.indexOf(name); return i < 0 ? undefined : argv[i + 1]; };
const sha = b => createHash('sha256').update(b).digest('hex');
const consumerDir = arg('--consumer'), webWasmPath = arg('--web-wasm'), jsonPath = arg('--json');
const usage = 'usage: node abi-probe.mjs --consumer <pinned ag-psd> --web-wasm <restored app> --json <file>';
if (!consumerDir || !webWasmPath || !jsonPath) { console.error(usage); process.exit(2); }

const result = {
  schema: 1, consumerHead: null, webWasm: resolve(webWasmPath),
  bytes: 0, sha256: '', liteMarker: null, isLiteByConsumer: null,
  importCount: 0, exportCount: 0, patchWebModule: null, createWasmRuntime: null,
};
try {
  const load = rel => import(pathToFileURL(join(consumerDir, rel)).href);
  const { isLiteModule, patchWebModule } = await load('dist/renderer/photocraft/wasmPatch.js');
  const { createWasmRuntime } = await load('dist/renderer/photocraft/wasmRuntime.js');
  const r = spawnSync('git', ['-C', consumerDir, 'rev-parse', 'HEAD'], { encoding: 'utf8' });
  result.consumerHead = r.status === 0 ? r.stdout.trim() : null;
  const bytes = await readFile(webWasmPath);
  const m = new WebAssembly.Module(bytes);
  result.bytes = bytes.length;
  result.sha256 = sha(bytes);
  result.liteMarker = WebAssembly.Module.exports(m).some(x => x.name === 'engine_render_png');
  result.isLiteByConsumer = isLiteModule(bytes);
  result.importCount = WebAssembly.Module.imports(m).length;
  result.exportCount = WebAssembly.Module.exports(m).length;
  try {
    const { patched } = patchWebModule(bytes);
    result.patchWebModule = { ok: true, patchedBytes: patched.length,
      exports: ['pcLoad', 'pcSave', 'pcDefaults'] };
  } catch (e) {
    result.patchWebModule = { ok: false, code: e.code ?? null,
      message: String(e.message || e).slice(0, 1000) };
  }
  try {
    const runtime = await createWasmRuntime(bytes, []);
    result.createWasmRuntime = { ok: true, convert: typeof runtime.convert,
      query: typeof runtime.query };
  } catch (e) {
    result.createWasmRuntime = { ok: false, code: e.code ?? null,
      message: String(e.message || e).slice(0, 1000) };
  }
} catch (e) {
  result.error = { name: e.name, message: String(e.message || e).slice(0, 1000) };
}
await writeFile(jsonPath, JSON.stringify(result, null, 2) + '\n');
console.log(JSON.stringify(result, null, 2));
