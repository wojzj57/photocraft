// Offline compression data for the Lite product's final WASM. Usage:
//   node packaging/lite/compress.mjs <final.wasm> <out-dir>
// Writes out-dir/final.wasm.gz (gzip 9, no timestamp/name) and final.wasm.br (Brotli q11/lgwin24),
// verifies both decompress byte-for-byte, prints the machine-readable sizes/hashes JSON.
import fs from 'node:fs';
import path from 'node:path';
import crypto from 'node:crypto';
import zlib from 'node:zlib';
const [wasmPath, outDir] = process.argv.slice(2);
const raw = fs.readFileSync(wasmPath);
fs.mkdirSync(outDir, { recursive: true });
const gz = zlib.gzipSync(raw, { level: 9, mtime: 0 });
// gzipSync with mtime 0 still writes the header's MTIME as zero; no file name is included.
const br = zlib.brotliCompressSync(raw, { params: { [zlib.constants.BROTLI_PARAM_QUALITY]: 11, [zlib.constants.BROTLI_PARAM_LGWIN]: 24 } });
fs.writeFileSync(path.join(outDir, 'final.wasm.gz'), gz);
fs.writeFileSync(path.join(outDir, 'final.wasm.br'), br);
if (!zlib.gunzipSync(gz).equals(raw) || !zlib.brotliDecompressSync(br).equals(raw)) throw new Error('compression round-trip failed');
const sha = b => crypto.createHash('sha256').update(b).digest('hex');
console.log(JSON.stringify({
  raw: { bytes: raw.length, sha256: sha(raw) },
  final: { bytes: raw.length, sha256: sha(raw) },
  gzip: { bytes: gz.length, sha256: sha(gz), level: 9, percentOfRaw: +(100 * gz.length / raw.length).toFixed(2) },
  brotli: { bytes: br.length, sha256: sha(br), quality: 11, lgwin: 24, percentOfRaw: +(100 * br.length / raw.length).toFixed(2) },
  gunzipMatchesRaw: true,
  brotliDecompressMatchesRaw: true,
}));
