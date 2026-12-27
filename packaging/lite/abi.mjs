// ABI check for the final Lite module, with no installed dependencies or network.
// Usage: node packaging/lite/abi.mjs --stdin < final.wasm
// Prints one JSON line with imports, exports, externref table length and version checks.
import fs from 'node:fs';
let bytes;
if (process.argv[2] === '--stdin') bytes = fs.readFileSync(0);
else bytes = fs.readFileSync(process.argv[2]);
const module = new WebAssembly.Module(bytes);
const imports = WebAssembly.Module.imports(module).map(i => `${i.module}.${i.name}`);
const exports = WebAssembly.Module.exports(module).map(e => e.name);
const namespace = './ag-psd-photocraft_bg.js';
const allowed = [
  `${namespace}.__wbindgen_generic_0000000000000001`,
  `${namespace}.__wbg___wbindgen_throw_4c88d8bf264fd984`,
  `${namespace}.__wbindgen_init_externref_table`,
];
if (imports.some(i => !allowed.includes(i))) throw new Error(`Unsupported Lite import: ${imports.filter(i => !allowed.includes(i)).join(', ')}`);
for (const need of ['memory', '__wbindgen_externrefs', '__wbindgen_start', '__wbindgen_malloc', 'interface_version', 'engine_new', 'engine_version', 'engine_register_font', 'engine_render_png', 'engine_text_bounds']) {
  if (!exports.includes(need)) throw new Error(`Missing Lite export: ${need}`);
}
const host = {
  __wbindgen_generic_0000000000000001: (ptr, len) => new TextDecoder().decode(new Uint8Array(wasm.memory.buffer, ptr >>> 0, len >>> 0)),
  __wbg___wbindgen_throw_4c88d8bf264fd984(ptr, len) { throw new Error(host.__wbindgen_generic_0000000000000001(ptr, len)); },
  __wbindgen_init_externref_table() {
    const t = wasm.__wbindgen_externrefs;
    if (t.length !== 1028) throw new Error('Unsupported Lite externref table: ' + t.length);
    t.set(0, undefined);
    [undefined, null, true, false].forEach((v, i) => t.set(1024 + i, v));
  },
};
const wasm = (await WebAssembly.instantiate(module, { [namespace]: host })).exports;
wasm.__wbindgen_start();
if (wasm.interface_version() !== 1) throw new Error('Expected interface v1');
const engine = wasm.engine_new();
if (!engine || wasm.engine_version(engine) !== 1) throw new Error('Expected Engine v1');
for (const [fn, arity] of [['engine_render_png', 3], ['engine_text_bounds', 3], ['engine_register_font', 3], ['__wbindgen_malloc', 2]]) {
  if (wasm[fn].length !== arity) throw new Error(`Wrong ${fn} arity: ${wasm[fn].length}`);
}
console.log(JSON.stringify({
  interfaceVersion: wasm.interface_version(),
  engineVersion: wasm.engine_version(engine),
  imports,
  exportCount: exports.length,
  hasLiteMarker: exports.includes('engine_render_png'),
  externrefTableLength: wasm.__wbindgen_externrefs.length,
  arities: { engine_render_png: wasm.engine_render_png.length, engine_text_bounds: wasm.engine_text_bounds.length, engine_register_font: wasm.engine_register_font.length, __wbindgen_malloc: wasm.__wbindgen_malloc.length },
}));
