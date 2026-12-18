// Offline CLI smoke host for the kit's own build stage. Never runs a script from an
// external package: the CLI is assembled here from audited kit resources plus the
// freshly generated glue/WASM, then exercised with real Node processes.
// Usage: node cli-smoke.mjs --stage <stage> --kit <kit dir> --version <V>
// Prints one JSON object (machine-readable acceptance record) to stdout.
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import crypto from 'node:crypto';
import { spawnSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';

const args = process.argv.slice(2);
const opt = name => { const i = args.indexOf(name); return i < 0 ? null : args[i + 1]; };
const stage = path.resolve(opt('--stage') ?? '.');
const kit = path.resolve(opt('--kit') ?? path.dirname(fileURLToPath(import.meta.url)));
const version = opt('--version');
if (!version) throw new Error('cli-smoke.mjs requires --version');
const contract = JSON.parse(fs.readFileSync(path.join(kit, 'cli', 'contract.json'), 'utf8'));
if (contract.schema !== 1) throw new Error('unexpected CLI contract schema');
const sha = b => crypto.createHash('sha256').update(b).digest('hex');
const out = { schema: 1, version, checks: [], errors: [], cases: [] };
// Checks carry only their stable name and boolean result. No path, stdout, stderr,
// status or other diagnostic detail can leak into the external acceptance record.
const ok = (name, pass) => {
  out.checks.push({ name, pass });
  if (!pass) out.errors.push(name);
};

const root = fs.mkdtempSync(path.join(os.tmpdir(), 'photocraft-lite-cli-smoke-'));
const cleanup = () => {
  try { fs.rmSync(root, { recursive: true, force: true }); } catch { /* best effort */ }
  try { fs.rmSync(path.join(os.tmpdir(), 'pclite-smoke'), { recursive: true, force: true }); } catch { /* best effort */ }
};
process.on('exit', cleanup);
const dir = path.join(root, '中文 目录', `photocraft-lite-${version}`);
fs.mkdirSync(dir, { recursive: true });
const cli = path.join(kit, 'cli');
const files = {
  'photocraft-lite.mjs': fs.readFileSync(path.join(cli, 'photocraft-lite.mjs')),
  'photocraft-lite.cmd': fs.readFileSync(path.join(cli, 'photocraft-lite.cmd')),
  'photocraft-lite': fs.readFileSync(path.join(cli, 'photocraft-lite')),
  'package.json': fs.readFileSync(path.join(cli, 'package.tpl.json'), 'utf8').replace('{{VERSION}}', version),
};
for (const [name, data] of Object.entries(files)) fs.writeFileSync(path.join(dir, name), data);
for (const name of ['ag-psd-photocraft.js', 'ag-psd-photocraft.d.ts', 'ag-psd-photocraft_bg.wasm', 'ag-psd-photocraft_bg.wasm.d.ts']) {
  fs.copyFileSync(path.join(stage, name), path.join(dir, name));
}
fs.writeFileSync(path.join(dir, 'manifest.json'), JSON.stringify({ schema: 1, product: 'photocraft-lite', version, interface: 1 }) + '\n');
// A CommonJS parent must not change the package's ESM interpretation.
fs.writeFileSync(path.join(root, 'package.json'), '{"type":"commonjs"}\n');
fs.chmodSync(path.join(dir, 'photocraft-lite'), 0o755);
const wasmBytes = fs.readFileSync(path.join(stage, 'ag-psd-photocraft_bg.wasm'));

out.wasmSha256 = sha(wasmBytes);
for (const [key, name] of [['entrySha256', 'photocraft-lite.mjs'], ['cmdSha256', 'photocraft-lite.cmd'], ['launcherSha256', 'photocraft-lite'], ['packageJsonSha256', 'package.json']]) {
  out[key] = sha(files[name]);
}

const sample = path.join(kit, 'fixtures', 'blue.psd');
const reference = path.join(kit, 'fixtures', 'blue.png');
const font = path.join(kit, 'fixtures', 'PCLite-Isolated.ttf');
const spaces = path.join(root, '输入 文档.psd');
fs.copyFileSync(sample, spaces);
const run = (argv, opts = {}) => spawnSync(process.execPath, [path.join(dir, 'photocraft-lite.mjs'), ...argv], {
  cwd: opts.cwd ?? root, encoding: 'utf8',
});

// --version and --help: exact public surface.
const ver = run(['--version']);
ok('--version prints the product version', ver.status === 0 && ver.stdout.trim() === version && ver.stderr === '');
const help = run(['--help']);
ok('--help documents all public commands', help.status === 0 && ['render', 'text-bounds', '--version', '--font'].every(s => help.stdout.includes(s)) && help.stderr === '');

// text-bounds with spaces, non-ASCII and a parent CommonJS package.
const bounds = run(['text-bounds', spaces]);
let boundsJson = null;
try { boundsJson = JSON.parse(bounds.stdout); } catch { /* reported below */ }
ok('text-bounds prints Engine JSON from any cwd', bounds.status === 0 && boundsJson !== null && boundsJson.version === 1 && Array.isArray(boundsJson.text));
const boundsFont = run(['text-bounds', spaces, '--font', font]);
ok('text-bounds accepts a repeatable --font', boundsFont.status === 0 && boundsFont.stdout.includes('"version"'));
const twoFonts = run(['text-bounds', spaces, '--font', font, '--font', font]);
ok('text-bounds accepts repeated --font', twoFonts.status === 0);

// render: writes the byte-identical reference PNG, never overwrites, never leaves junk.
const png = path.join(root, '输出 图片.png');
const render = run(['render', spaces, '-o', png]);
ok('render writes the PNG from any cwd', render.status === 0 && fs.existsSync(png) && fs.readFileSync(png).equals(fs.readFileSync(reference)));
const inputBefore = sha(fs.readFileSync(spaces));
const overwrite = run(['render', spaces, '-o', png]);
ok('render refuses an existing output', overwrite.status !== 0 && /output:/.test(overwrite.stderr) && fs.readFileSync(png).equals(fs.readFileSync(reference)));
const same = run(['render', spaces, '-o', spaces]);
ok('render refuses input == output', same.status !== 0 && /output:/.test(same.stderr) && sha(fs.readFileSync(spaces)) === inputBefore);
const renderFonts = run(['render', spaces, '--font', font, '--font', font, '-o', path.join(root, 'font.png')]);
ok('render accepts repeated --font', renderFonts.status === 0 && fs.readFileSync(path.join(root, 'font.png')).equals(fs.readFileSync(reference)));

// Platform launcher: the POSIX or .cmd wrapper that this host can actually execute, from
// another cwd; only the launcher's own bytes (never an external package) are involved.
const launcher = process.platform === 'win32' ? path.join(dir, 'photocraft-lite.cmd') : path.join(dir, 'photocraft-lite');
// cmd.exe's /s /c command string needs an unquoted, space-free path. A separate
// short-name copy of the same audited resources keeps the real wrapper's %~dp0
// and exit-code behaviour measurable without changing the shipped package.
const windowsDir = process.platform === 'win32' ? path.join(os.tmpdir(), 'pclite-smoke') : null;
let winLauncher = launcher;
if (windowsDir) {
  fs.mkdirSync(windowsDir, { recursive: true });
  for (const name of ['photocraft-lite.cmd', 'photocraft-lite.mjs', 'package.json', 'ag-psd-photocraft.js', 'ag-psd-photocraft_bg.wasm']) {
    fs.copyFileSync(path.join(dir, name), path.join(windowsDir, name));
  }
  fs.copyFileSync(path.join(dir, 'manifest.json'), path.join(windowsDir, 'manifest.json'));
  const short = spawnSync('cmd.exe', ['/d', '/c', `for %I in (${windowsDir}) do @echo %~sI`], { encoding: 'utf8' });
  const shortDir = short.status === 0 ? short.stdout.trim() : null;
  if (shortDir && !shortDir.includes(' ')) winLauncher = path.join(shortDir, 'photocraft-lite.cmd');
}
const launch = (argv) => process.platform === 'win32'
  ? spawnSync('cmd.exe', ['/d', '/s', '/c', winLauncher, ...argv], { cwd: root, encoding: 'utf8' })
  : spawnSync(launcher, argv, { cwd: root, encoding: 'utf8' });
const launched = launch(['--version']);
ok('platform launcher runs the CLI from another cwd', launched.status === 0 && launched.stdout.trim() === version);
const launchedBad = launch(['text-bounds', path.join(root, 'absent.psd')]);
ok('platform launcher forwards a nonzero exit', launchedBad.status !== 0 && launchedBad.stderr.includes('photocraft-lite: input:'));

// Negative categories: usage, input, font and output. Originals stay intact.
const bad = path.join(root, 'bad.psd');
fs.writeFileSync(bad, Buffer.from('not a psd'));
const badFont = path.join(root, 'bad.ttf');
fs.writeFileSync(badFont, Buffer.from('not a font'));
const argvByLabel = {
  'no arguments': [],
  'unknown command': ['convert', sample],
  'unknown option': ['render', sample, '-o', png, '--wat'],
  'missing -o': ['render', sample],
  'trailing -o': ['render', '-o'],
  'missing -o value': ['render', sample, '-o'],
  'missing --font value': ['text-bounds', sample, '--font'],
  'single-dash option value': ['render', sample, '-o', '-o'],
  'unknown single-dash option': ['text-bounds', sample, '-x'],
  'extra argument': ['text-bounds', sample, 'extra'],
  'missing input': ['text-bounds', path.join(root, 'absent.psd')],
  'bad PSD': ['render', bad, '-o', path.join(root, 'never.png')],
  'bad font': ['text-bounds', sample, '--font', badFont],
  'missing font': ['text-bounds', sample, '--font', path.join(root, 'absent.ttf')],
  'output in a missing directory': ['render', sample, '-o', path.join(root, 'absent', 'x.png')],
};
for (const { label, category } of contract.negatives) {
  const argv = argvByLabel[label];
  const r = argv ? run(argv) : { status: null, stderr: '' };
  out.cases.push({ label, exit: r.status, category: r.stderr.trim().startsWith('photocraft-lite: ') ? r.stderr.trim().split(':')[1].trim() : null });
  ok(`negative ${label} reports ${category}`, r.status !== 0 && r.stderr.trim().startsWith(`photocraft-lite: ${category}:`));
}
ok('no half-written output was left behind', !fs.existsSync(path.join(root, 'never.png')) && !fs.readdirSync(root).some(n => n.endsWith('.tmp')));
ok('original inputs survived negative cases', sha(fs.readFileSync(spaces)) === inputBefore && fs.readFileSync(spaces).equals(fs.readFileSync(sample)));

// Node fallback and the POSIX/Windows wrappers' own byte-level boundaries.
const nodeFallback = run(['--version'], { cwd: dir });
ok('node photocraft-lite.mjs works from the package directory', nodeFallback.status === 0 && nodeFallback.stdout.trim() === version);
ok('POSIX launcher uses its script directory', fs.readFileSync(path.join(dir, 'photocraft-lite'), 'utf8').includes('dirname -- "$0"'));
ok('Windows wrapper forwards its exit code', fs.readFileSync(path.join(dir, 'photocraft-lite.cmd'), 'utf8').includes('exit /b %ERRORLEVEL%'));
ok('package.json is private, ESM and version-bound', JSON.parse(files['package.json']).private === true && JSON.parse(files['package.json']).type === 'module' && JSON.parse(files['package.json']).version === version);

out.summary = { total: out.checks.length, passed: out.checks.filter(c => c.pass).length, failed: out.errors.length };
cleanup();
console.log(JSON.stringify(out));
if (out.errors.length) process.exitCode = 1;
