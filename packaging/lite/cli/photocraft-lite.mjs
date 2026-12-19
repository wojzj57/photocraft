#!/usr/bin/env node
// PhotoCraft Lite CLI. Offline, no install, no network: loads the Engine v1 ESM glue
// and WASM beside this script. Version comes only from the shipped manifest.json.
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';

const here = path.dirname(fileURLToPath(import.meta.url));
const manifest = JSON.parse(fs.readFileSync(path.join(here, 'manifest.json'), 'utf8'));
const VERSION = manifest.version;
const GLUE = path.join(here, 'ag-psd-photocraft.js');
const WASM = path.join(here, 'ag-psd-photocraft_bg.wasm');
const HELP = `PhotoCraft Lite ${VERSION} — offline PSD to PNG and text-bounds CLI
Usage:
  photocraft-lite render INPUT.psd -o OUTPUT.png [--font PATH]...
  photocraft-lite text-bounds INPUT.psd [--font PATH]...
  photocraft-lite --version
  photocraft-lite --help
  node photocraft-lite.mjs <same arguments>
Requires Node.js >= 22. No install and no network. --font may be repeated;
the engine loads extra fonts only for this invocation. Paths may contain spaces
and non-ASCII characters; a name starting with a dash needs a ./ prefix.
Render writes a new PNG and never replaces an existing name; text-bounds writes
one JSON object to stdout.`;

function fail(category, detail) {
  process.stderr.write(`photocraft-lite: ${category}: ${detail}\n`);
  process.exit(1);
}

function parse(argv) {
  if (argv.length === 0) fail('usage', 'missing command (try --help)');
  const first = argv[0];
  if (first === '--help' || first === '-h') {
    if (argv.length !== 1) fail('usage', '--help takes no arguments');
    return { command: 'help' };
  }
  if (first === '--version') {
    if (argv.length !== 1) fail('usage', '--version takes no arguments');
    return { command: 'version' };
  }
  if (first !== 'render' && first !== 'text-bounds') fail('usage', `unknown command ${JSON.stringify(first)} (try --help)`);
  const command = first;
  let input = null;
  let output = null;
  const fonts = [];
  for (let i = 1; i < argv.length; i++) {
    const a = argv[i];
    if (a === '--font' || a === '-o') {
      const v = argv[++i];
      // A dash-leading option-looking token is not a path. Use ./ for such a filename.
      if (v === undefined || v === '' || v.startsWith('-')) fail('usage', `${a} needs a path`);
      if (a === '--font') fonts.push(v);
      else if (output !== null) fail('usage', '-o may appear only once');
      else output = v;
    } else if (a === '--help' || a === '--version' || a.startsWith('-')) {
      fail('usage', `unknown option ${JSON.stringify(a)}`);
    } else if (input === null) {
      input = a;
    } else {
      fail('usage', `unexpected extra argument ${JSON.stringify(a)}`);
    }
  }
  if (input === null) fail('usage', `${command} needs INPUT.psd`);
  if (command === 'render' && output === null) fail('usage', 'render needs -o OUTPUT.png');
  if (command === 'text-bounds' && output !== null) fail('usage', 'text-bounds has no -o output');
  return { command, input, output, fonts };
}

function readFile(file, category) {
  let st;
  try { st = fs.statSync(file); } catch { fail(category, `cannot read ${JSON.stringify(file)}`); }
  if (!st.isFile()) fail(category, `not a regular file: ${JSON.stringify(file)}`);
  try { return fs.readFileSync(file); } catch { fail(category, `cannot read ${JSON.stringify(file)}`); }
}

function sameLocation(a, b) {
  const x = path.resolve(a);
  const y = path.resolve(b);
  if (x === y) return true;
  // A case-only or hard-link alias must not let an output destroy its input.
  try {
    const s = fs.statSync(x), d = fs.existsSync(y) ? fs.statSync(y) : null;
    return d !== null && s.dev === d.dev && s.ino === d.ino;
  } catch { return false; }
}

async function run() {
  const args = parse(process.argv.slice(2));
  if (args.command === 'help') { process.stdout.write(`${HELP}\n`); return; }
  if (args.command === 'version') { process.stdout.write(`${VERSION}\n`); return; }
  const input = path.resolve(args.input);
  const psd = readFile(input, 'input');
  if (psd.length === 0 || psd.subarray(0, 4).toString('latin1') !== '8BPS') fail('input', 'not PSD bytes (expected the 8BPS signature)');
  const fonts = args.fonts.map(f => [f, readFile(path.resolve(f), 'font')]);
  let output = null;
  if (args.command === 'render') {
    output = path.resolve(args.output);
    if (sameLocation(input, output)) fail('output', 'input and output are the same file');
    // lstat sees a dangling symlink too; existsSync alone would miss one.
    try {
      fs.lstatSync(output);
      fail('output', 'output name already exists');
    } catch (e) {
      if (e.code !== 'ENOENT') fail('output', 'output name cannot be inspected');
    }
    try {
      if (!fs.statSync(path.dirname(output)).isDirectory()) fail('output', 'output parent is not a directory');
    } catch {
      fail('output', 'output parent is not a directory');
    }
  }
  let glue, engine;
  try {
    glue = await import(pathToFileURL(GLUE).href);
    glue.initSync({ module: readFile(WASM, 'runtime') });
    engine = new glue.Engine();
  } catch (e) {
    fail('runtime', 'the bundled Engine v1 module could not be initialized');
  }
  for (const [file, bytes] of fonts) {
    try {
      const names = JSON.parse(engine.register_font(bytes));
      if (!Array.isArray(names) || names.length === 0) fail('font', `no font family in ${JSON.stringify(file)}`);
    } catch {
      fail('font', `bad font bytes in ${JSON.stringify(file)}`);
    }
  }
  let result;
  try {
    result = args.command === 'render' ? Buffer.from(engine.render_png(psd)) : engine.text_bounds(psd);
  } catch {
    fail(args.command, 'the Engine rejected this PSD');
  } finally {
    try { engine.free(); } catch { /* a trap already invalidated the instance */ }
  }
  if (args.command === 'text-bounds') {
    try { JSON.parse(result); } catch { fail('text-bounds', 'the Engine returned invalid JSON'); }
    process.stdout.write(`${result}\n`);
    return;
  }
  if (!result.subarray(0, 8).equals(Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]))) fail('render', 'the Engine did not produce PNG bytes');
  // Exclusive temporary creation, then an atomic no-replace publication. Only a
  // temporary file this process actually created is ever removed on failure.
  let temp = null;
  let fd = null;
  let failed = false;
  try {
    for (let n = 0; n < 100 && fd === null; n++) {
      const candidate = `${output}.photocraft-lite-${process.pid}-${n}.tmp`;
      try {
        fd = fs.openSync(candidate, 'wx', 0o600);
        temp = candidate;
      } catch (e) {
        if (e.code !== 'EEXIST') throw e;
      }
    }
    if (fd === null) {
      failed = true;
    } else {
      fs.writeFileSync(fd, result);
      fs.fsyncSync(fd);
      fs.closeSync(fd);
      fd = null;
      fs.linkSync(temp, output);
    }
  } catch {
    if (fd !== null) {
      try { fs.closeSync(fd); } catch { /* already closed */ }
    }
    failed = true;
  } finally {
    if (temp !== null) {
      try { fs.unlinkSync(temp); } catch { /* only this process's own temp */ }
    }
  }
  if (failed) fail('output', `cannot write ${JSON.stringify(args.output)}`);
}

run().catch(() => fail('internal', 'unexpected failure'));
